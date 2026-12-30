# -*- coding: UTF-8 -*-
"""跨主机 worker 注册表（第四步：全局调度器的控制面）。

控制面只有一份（跑在主播机的 Runtime 里），数据面（TTS / 数字人 worker）横向扩：
每个 worker 启动后 POST 注册，随后定时心跳续租约；租约过期自动摘除，下次再来要重新注册。
真正的耗时都在 worker 自己那次 HTTP 调用里，注册表只负责「谁在哪、能干什么、现在多忙」。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

# 支持的数据面类型；后续要加别的 worker 时只扩这里
KINDS = ("tts", "digital_human")
DEFAULT_LEASE = 30.0
MAX_LEASE = 3600.0
MIN_LOAD = 0.0

# 能力字段的别名：TTS 通道表里叫 service/voice，数字人那边叫 provider/avatar；
# 注册时写哪套名字都认，匹配时按统一口径比较。
CAP_ALIASES: dict[str, tuple[str, ...]] = {
    "service": ("service", "services", "engine", "engines"),
    "voice": ("voice", "voices"),
    "provider": ("provider", "providers"),
    "avatar": ("avatar", "avatars", "avatar_id", "avatar_ids"),
    "stream": ("stream", "streams", "transport", "transports"),
}

# 与 utils/tts/manager.py 的 _normalize 保持同一套别名（这里不 import 引擎，避免拉起重模块）
_SERVICE_ALIASES = {
    "edge": "edge_tts",
    "indextts": "index_tts",
    "moss": "moss_tts",
    "gpt_sovits_v2": "gpt_sovits",
    "voxcpm": "voxcpm2",
    "kokoro_tts": "kokoro",
    "openai": "openai_tts",
    "siliconflow": "siliconflow_tts",
}


def _service_key(value: Any) -> str:
    raw = str(value or "").strip().lower()
    return _SERVICE_ALIASES.get(raw, raw)


def _cap_values(caps: dict[str, Any], key: str) -> list[str] | None:
    """把某个能力字段归一化成字符串列表；没声明这个字段返回 None（= 不限制）。"""
    names = CAP_ALIASES.get(key, (key,))
    out: list[str] = []
    declared = False
    for name in names:
        if name not in caps:
            continue
        declared = True
        raw = caps[name]
        if raw is None:
            continue
        values = raw if isinstance(raw, (list, tuple, set)) else [raw]
        for item in values:
            text = str(item).strip()
            if not text:
                continue
            if key == "service":
                text = _service_key(text)
            elif key in ("provider", "stream"):
                text = text.lower()
            if text not in out:
                out.append(text)
    if not declared:
        return None
    # 显式声明了空列表 / 空串：按「不限制」处理，不能变成「什么都不匹配」
    return out or None


def _matches(caps: dict[str, Any], requirements: dict[str, Any] | None) -> bool:
    """worker 是否满足需求：未声明的能力字段视为通配，声明了就必须有交集。"""
    for key, want in (requirements or {}).items():
        if want is None:
            continue
        wants_raw = want if isinstance(want, (list, tuple, set)) else [want]
        wants: list[str] = []
        for item in wants_raw:
            if item is None:
                continue
            text = str(item).strip()
            if not text:
                continue
            if key == "service":
                text = _service_key(text)
            elif key in ("provider", "stream"):
                text = text.lower()
            if text not in wants:
                wants.append(text)
        if not wants:
            continue
        have = _cap_values(caps, key)
        if have is None:
            continue
        if not any(item in have for item in wants):
            return False
    return True


@dataclass
class _Worker:
    id: str
    kind: str
    url: str
    capabilities: dict[str, Any] = field(default_factory=dict)
    load: float = 0.0
    concurrency: int = 1
    lease: float = DEFAULT_LEASE
    registered_at: float = 0.0
    last_seen: float = 0.0


class WorkerRegistry:
    """进程内线程安全的 worker 注册表。

    注册 / 心跳 / 摘除都是幂等的；所有读操作返回的是拷贝，调用方改不到内部状态。
    没有后台回收线程：读或选 worker 时顺手清掉租约过期的节点（数据面失联靠租约发现）。
    """

    def __init__(self, default_lease: float = DEFAULT_LEASE) -> None:
        self._lock = threading.RLock()
        self._workers: dict[str, _Worker] = {}
        self._default_lease = max(1.0, min(MAX_LEASE, float(default_lease or DEFAULT_LEASE)))

    # ── 内部 ──
    def _prune(self, now: float) -> None:
        dead = [wid for wid, w in self._workers.items() if now - w.last_seen > w.lease]
        for wid in dead:
            self._workers.pop(wid, None)

    @staticmethod
    def _view(worker: _Worker, now: float) -> dict[str, Any]:
        caps: dict[str, Any] = {}
        for key, value in worker.capabilities.items():
            if isinstance(value, list):
                caps[str(key)] = list(value)
            elif isinstance(value, dict):
                caps[str(key)] = dict(value)
            else:
                caps[str(key)] = value
        return {
            "id": worker.id,
            "kind": worker.kind,
            "url": worker.url,
            "capabilities": caps,
            "load": round(float(worker.load), 3),
            "concurrency": int(worker.concurrency),
            "lease": round(float(worker.lease), 1),
            "leaseLeft": round(max(0.0, worker.last_seen + worker.lease - now), 1),
            "lastSeenAgo": round(max(0.0, now - worker.last_seen), 1),
            "registeredAt": round(worker.registered_at, 1),
        }

    @staticmethod
    def _clean_caps(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            return {}
        out: dict[str, Any] = {}
        for key, value in raw.items():
            name = str(key or "").strip()
            if not name:
                continue
            if isinstance(value, (list, tuple, set)):
                out[name] = [str(item).strip() for item in value if str(item).strip()]
            elif isinstance(value, dict):
                out[name] = {str(k): v for k, v in value.items()}
            elif value is None:
                continue
            elif isinstance(value, (int, float, bool)):
                out[name] = value
            else:
                text = str(value).strip()
                if text:
                    out[name] = text
        return out

    @staticmethod
    def _clean_url(url: Any) -> str:
        text = str(url or "").strip().rstrip("/")
        if not text:
            raise ValueError("worker 地址不能为空")
        low = text.lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            raise ValueError("worker 地址必须以 http:// 或 https:// 开头")
        if len(text) > 300:
            raise ValueError("worker 地址太长（最多 300 字符）")
        return text

    @staticmethod
    def _clean_id(worker_id: Any) -> str:
        text = str(worker_id or "").strip()
        if not text:
            raise ValueError("worker id 不能为空")
        if len(text) > 96:
            raise ValueError("worker id 太长（最多 96 字符）")
        if any(ch.isspace() for ch in text):
            raise ValueError("worker id 不能包含空白字符")
        return text

    def _clean_kind(self, kind: Any) -> str:
        text = str(kind or "").strip().lower()
        if text not in KINDS:
            raise ValueError("未知的 worker 类型：%s（支持 %s）" % (text or "（空）", "、".join(KINDS)))
        return text

    def _clean_lease(self, lease: Any) -> float:
        try:
            value = float(lease) if lease is not None and str(lease).strip() != "" else self._default_lease
        except (TypeError, ValueError):
            value = self._default_lease
        if not (value == value) or value <= 0:  # NaN / 负数 / 0
            value = self._default_lease
        return max(1.0, min(MAX_LEASE, value))

    @staticmethod
    def _clean_load(load: Any, old: float = 0.0) -> float:
        if load is None or str(load).strip() == "":
            return max(MIN_LOAD, float(old or 0.0))
        try:
            value = float(load)
        except (TypeError, ValueError):
            return max(MIN_LOAD, float(old or 0.0))
        if not (value == value):  # NaN
            return max(MIN_LOAD, float(old or 0.0))
        return max(MIN_LOAD, value)

    @staticmethod
    def _clean_concurrency(concurrency: Any, old: int = 1) -> int:
        try:
            value = int(concurrency) if concurrency is not None and str(concurrency).strip() != "" else int(old)
        except (TypeError, ValueError):
            value = int(old)
        return max(1, min(64, value))

    # ── 写 ──
    def register(self, worker_id: Any, kind: Any, url: Any, capabilities: Any = None,
                 load: Any = 0.0, concurrency: Any = 1, lease: Any = None,
                 now: float | None = None) -> dict[str, Any]:
        """注册或整条覆盖一个 worker；返回它的视图。参数不合法抛 ValueError。"""
        wid = self._clean_id(worker_id)
        kd = self._clean_kind(kind)
        clean_url = self._clean_url(url)
        stamp = time.time() if now is None else float(now)
        worker = _Worker(
            id=wid, kind=kd, url=clean_url,
            capabilities=self._clean_caps(capabilities),
            load=self._clean_load(load, 0.0),
            concurrency=self._clean_concurrency(concurrency, 1),
            lease=self._clean_lease(lease),
            registered_at=stamp, last_seen=stamp,
        )
        with self._lock:
            self._workers[wid] = worker
            self._prune(stamp)
            return self._view(worker, stamp)

    def heartbeat(self, worker_id: Any, *, load: Any = None, capabilities: Any = None,
                  url: Any = None, kind: Any = None, concurrency: Any = None,
                  lease: Any = None, now: float | None = None) -> dict[str, Any] | None:
        """续租约并刷新负载；未注册的 worker 若带上 kind + url 则自动注册，否则返回 None。"""
        wid = self._clean_id(worker_id)
        stamp = time.time() if now is None else float(now)
        with self._lock:
            self._prune(stamp)
            worker = self._workers.get(wid)
            if worker is None:
                if kind is not None and url is not None:
                    return self.register(wid, kind, url, capabilities=capabilities, load=load or 0.0,
                                         concurrency=concurrency or 1, lease=lease, now=stamp)
                return None
            if kind is not None and str(kind).strip():
                worker.kind = self._clean_kind(kind)
            if url is not None and str(url).strip():
                worker.url = self._clean_url(url)
            if capabilities is not None:
                worker.capabilities = self._clean_caps(capabilities)
            if concurrency is not None:
                worker.concurrency = self._clean_concurrency(concurrency, worker.concurrency)
            if lease is not None:
                worker.lease = self._clean_lease(lease)
            worker.load = self._clean_load(load, worker.load)
            worker.last_seen = stamp
            return self._view(worker, stamp)

    def deregister(self, worker_id: Any) -> bool:
        wid = self._clean_id(worker_id)
        with self._lock:
            return self._workers.pop(wid, None) is not None

    # ── 读 ──
    def workers(self, kind: str = "") -> list[dict[str, Any]]:
        now = time.time()
        wanted = str(kind or "").strip().lower()
        with self._lock:
            self._prune(now)
            return [self._view(w, now) for w in self._workers.values()
                    if not wanted or w.kind == wanted]

    def get(self, worker_id: Any) -> dict[str, Any] | None:
        wid = self._clean_id(worker_id)
        now = time.time()
        with self._lock:
            self._prune(now)
            worker = self._workers.get(wid)
            return self._view(worker, now) if worker else None

    def _candidates(self, kind: str, requirements: dict[str, Any] | None,
                    exclude: set[str] | None, now: float) -> list[_Worker]:
        wanted = str(kind or "").strip().lower()
        skip = {str(u).rstrip("/") for u in (exclude or set()) if str(u).strip()}
        out: list[_Worker] = []
        for worker in self._workers.values():
            if wanted and worker.kind != wanted:
                continue
            if worker.url in skip:
                continue
            if not _matches(worker.capabilities, requirements):
                continue
            out.append(worker)
        out.sort(key=lambda w: (round(w.load / max(1, w.concurrency), 3), w.id))
        return out

    def pick(self, kind: str, requirements: dict[str, Any] | None = None,
             exclude: Any = None) -> dict[str, Any] | None:
        """按能力过滤后选当前负载最低（load/并发上限）的 worker；没有返回 None。"""
        now = time.time()
        skip = {str(u) for u in (exclude or [])} if exclude else set()
        with self._lock:
            self._prune(now)
            ranked = self._candidates(kind, requirements, skip, now)
            return self._view(ranked[0], now) if ranked else None

    def urls(self, kind: str, requirements: dict[str, Any] | None = None,
             exclude: Any = None) -> list[str]:
        """满足能力的 worker 地址，按负载从低到高排好（同地址只留一次）。"""
        now = time.time()
        skip = {str(u) for u in (exclude or [])} if exclude else set()
        out: list[str] = []
        with self._lock:
            self._prune(now)
            for worker in self._candidates(kind, requirements, skip, now):
                if worker.url not in out:
                    out.append(worker.url)
        return out

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._prune(now)
            all_views = [self._view(w, now) for w in self._workers.values()]
        by_kind: dict[str, list[dict[str, Any]]] = {kind: [] for kind in KINDS}
        for view in all_views:
            by_kind.setdefault(view["kind"], []).append(view)
        return {
            "count": len(all_views),
            "lease": self._default_lease,
            "kinds": list(KINDS),
            "workers": all_views,
            "byKind": by_kind,
        }

    def clear(self) -> None:
        with self._lock:
            self._workers.clear()


# 与 runtime 里的注册表是同一个（测试可自己 new 一个，不互相污染）
registry_global = WorkerRegistry()
