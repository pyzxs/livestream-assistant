# -*- coding: UTF-8 -*-
"""数字人会话池：把「现在还能用的 WebRTC 会话 id」集中管起来。

为什么要有它
------------
LiveTalking 的 `POST /offer` **没有 sessionid 参数**（官方 API 文档里只有 sdp / type /
avatar / refaudio / reftext / custom_config）：一条 WebRTC 连接等于一个会话，最多同时 5 个。
绿幕窗口、数字人页的预览 iframe、直播间画布上的「数字人」素材各连各的，页面刷新一次或
重连一次就**新建**一个会话——这就是日志里一遍遍「数字人会话已就绪」的来源，也是
「LiveTalking 会话已满（最多 5 个）」的来源（2026-12 用户：「要把这些会话放到一个会话池中，
如果没过期就一直使用这个会话，尽量不要多次创建会话」）。

能复用的是什么
--------------
会话 id 本身粘不回新的 WebRTC 连接（LiveTalking 不认），但它在**过期前可以一直用来
投音频 / 查说话状态 / 拉录像**。所以这里的「池」管的是「谁在用哪个会话」：

- `main`：播报用的会话（绿幕窗口连上后回报的那条）。只要 LiveTalking 没有明确回
  「没有这个会话」，就一直用它；窗口重连报来新 id 才换。
- `preview:<provider>`：预览 iframe 的会话（每家服务商一个槽，「试一句」投这里）。
  预览 iframe 关掉后那条会话就没了，所以给它一个 TTL（默认 30 分钟），过期就不再往
  死会话上投音频，等下一次预览连上再记新的。

淘汰只有三种：LiveTalking 明确说会话不存在、被新会话顶掉、预览槽超过 TTL。
第三步新增：**会话租约**——每个槽带 owner 与 lease_until，窗口定期上报（claim 同 sid /
renew）就续约；过期后由回收方通知 LiveTalking 真正释放，避免关页面后模型槽位一直被占。
记账可选落盘（lease_file）：客户端重启后租约仍在，过期项会被自动回收。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from loguru import logger

# 主会话：窗口开着就靠租约续；迟不续约才过期（不再无限期占着）。
MAIN = "main"
PREVIEW_PREFIX = "preview:"
# 多通道（2026-12 用户：「能通过多个数字人通道播放」）：勾了「启用服务商」的每一家
# 各占一个槽（channel:<provider>）。当前这家仍然用 main，其余各家一路一个。
CHANNEL_PREFIX = "channel:"
# 预览 iframe 的会话：关掉页面后 LiveTalking 那边就没了，30 分钟没人用就别再投它。
PREVIEW_TTL = 1800.0


def preview_slot(provider: str, role: str = "") -> str:
    """预览槽的键：每家服务商一个（`preview:musetalk`）。

    2026-12-12 方案 C：再按**角色**细分（`preview:musetalk:canvas`）——
    「数字人管理预览」「画布取景框」各占一个槽，互不顶替，也就不会互相把对方的会话关掉。
    role 为空时仍是老键（兼容老前端）。
    """
    base = PREVIEW_PREFIX + (str(provider or "").strip().lower() or "live_talking")
    r = str(role or "").strip().lower()
    return base + ":" + r if r else base


def channel_slot(provider: str) -> str:
    """多通道槽的键：每一路一家（`channel:hallo_live`）；当前那家用 main。"""
    return CHANNEL_PREFIX + (str(provider or "").strip().lower() or "live_talking")


# 窗口关闭时上报的「这是哪一路会话」：main=播报窗口、preview=预览 iframe、
# channel=上播窗口（格子 / 取景框）那一路。空字符串按 main 处理（老前端的默认）。
def slot_for(kind: str, provider: str = "", role: str = "") -> str:
    """按用法取槽键，入参不认识就抛 ValueError（宁可在接口里报错，也别乱清别人的槽）。

    role 只对 preview 有意义（canvas / preview / wall …），见 preview_slot()。
    """
    name = str(provider or "").strip()
    key = str(kind or "").strip().lower()
    if key in ("", "main", "wall"):
        return MAIN
    if key == "preview":
        return preview_slot(name, role)
    if key == "channel":
        return channel_slot(name)
    raise ValueError("未知的会话槽：%s" % kind)


class _Entry:
    """一条会话的记账（可落盘：见 SessionPool(lease_file=...)）。"""

    __slots__ = ("sid", "kind", "provider", "created", "used", "alive", "ttl", "source",
                 "owner", "lease", "lease_until")

    def __init__(self, sid: str, kind: str, provider: str = "", ttl: float = 0.0, source: str = "",
                 now: float | None = None, owner: str = "", lease: float = 0.0) -> None:
        stamp = time.time() if now is None else float(now)
        self.sid = sid
        self.kind = kind
        self.provider = provider
        self.created = stamp
        self.used = stamp
        self.alive: bool | None = None
        self.ttl = float(ttl or 0.0)
        self.source = source
        self.owner = str(owner or "")
        self.lease = float(lease or 0.0)
        self.lease_until = stamp + self.lease if self.lease > 0 else 0.0

    def expired(self, now: float) -> bool:
        if self.ttl > 0 and (now - self.used) > self.ttl:
            return True
        if self.lease_until > 0 and now > self.lease_until:
            return True
        return False

    def view(self, now: float) -> dict[str, Any]:
        return {
            "sid": self.sid,
            "kind": self.kind,
            "provider": self.provider,
            "source": self.source,
            "age": round(max(0.0, now - self.created), 1),
            "idle": round(max(0.0, now - self.used), 1),
            "alive": self.alive,
            "ttl": self.ttl,
            "owner": self.owner,
            "lease": self.lease,
            "leaseLeft": round(max(0.0, self.lease_until - now), 1) if self.lease_until > 0 else None,
        }

    def dump(self) -> dict[str, Any]:
        return {
            "sid": self.sid, "kind": self.kind, "provider": self.provider,
            "created": self.created, "used": self.used, "alive": self.alive,
            "ttl": self.ttl, "source": self.source, "owner": self.owner,
            "lease": self.lease, "lease_until": self.lease_until,
        }

    @classmethod
    def load(cls, row: dict[str, Any], slot: str) -> "_Entry | None":
        try:
            sid = str(row.get("sid") or "").strip()
            if not sid:
                return None
            entry = cls(sid, str(row.get("kind") or slot), str(row.get("provider") or ""),
                        float(row.get("ttl") or 0.0), str(row.get("source") or ""),
                        now=float(row.get("created") or time.time()),
                        owner=str(row.get("owner") or ""),
                        lease=float(row.get("lease") or 0.0))
            entry.used = float(row.get("used") or entry.created)
            alive = row.get("alive")
            entry.alive = alive if isinstance(alive, bool) else None
            until = float(row.get("lease_until") or 0.0)
            entry.lease_until = until if until > 0 else (entry.used + entry.lease if entry.lease > 0 else 0.0)
            return entry
        except (TypeError, ValueError):
            return None


class SessionPool:
    """会话表：线程安全（心跳 / 播报 / 视图层都可能同时碰它）。"""

    def __init__(self, preview_ttl: float = PREVIEW_TTL, max_entries: int = 8,
                 lease_file: str | Path | None = None) -> None:
        self.preview_ttl = float(preview_ttl if preview_ttl and preview_ttl > 0 else PREVIEW_TTL)
        self.max_entries = max(2, int(max_entries or 8))
        self._slots: dict[str, _Entry] = {}
        self._lock = threading.RLock()
        self._lease_file = Path(lease_file) if lease_file else None
        self._load()

    # ── 持久化（可选）──
    def _load(self) -> None:
        path = self._lease_file
        if path is None:
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        rows = raw.get("slots") if isinstance(raw, dict) else raw
        if not isinstance(rows, dict):
            return
        now = time.time()
        with self._lock:
            for slot, row in rows.items():
                if not isinstance(row, dict):
                    continue
                entry = _Entry.load(row, str(slot))
                if entry is not None and not entry.expired(now):
                    self._slots[str(slot)] = entry

    def _save(self) -> None:
        path = self._lease_file
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".tmp")
            rows = {slot: entry.dump() for slot, entry in self._slots.items()}
            temp.write_text(json.dumps({"version": 1, "slots": rows}, ensure_ascii=False, indent=2),
                            encoding="utf-8")
            temp.replace(path)
        except OSError as exc:
            logger.debug("保存数字人会话租约失败（忽略）：{}", exc)

    # ── 记账 ──
    def claim(self, kind: str, sid: str, provider: str = "", source: str = "",
              ttl: float | None = None, owner: str = "", lease: float | None = None) -> bool:
        """记下（`kind` 槽）新会话；返回 True 表示「换了一个会话」，False 表示还是同一个。

        同一个 id 反复上报（窗口每 3 秒重连、预览 iframe 重发 offer）只刷新时间，
        不会再被当成新会话——日志里也就不会一遍遍「数字人会话已就绪」。
        owner / lease 是第三步的会话租约：owner 说明谁在用，lease 秒数内没续约就会被回收。
        """
        sid = str(sid or "").strip()
        if not sid:
            return False
        if ttl is None:
            # 主会话不过期（窗口一直开着就一直有效）；预览槽给 TTL，关掉页面后别再投它。
            ttl0 = self.preview_ttl if kind.startswith(PREVIEW_PREFIX) else 0.0
        else:
            ttl0 = float(ttl or 0.0)
        now = time.time()
        with self._lock:
            self._sweep(now)
            cur = self._slots.get(kind)
            if cur and cur.sid == sid:
                cur.used = now
                cur.alive = True
                cur.source = source or cur.source
                if owner:
                    cur.owner = str(owner)
                if lease is not None:
                    cur.lease = float(lease or 0.0)
                    cur.lease_until = now + cur.lease if cur.lease > 0 else 0.0
                elif cur.lease > 0:
                    # 同一个会话再次上报 = 一次心跳续约
                    cur.lease_until = now + cur.lease
                self._save()
                return False
            self._slots[kind] = _Entry(sid, kind, provider, ttl0, source, now,
                                       owner=owner, lease=float(lease or 0.0))
            self._save()
            return True

    def get(self, kind: str, now: float | None = None) -> str:
        """这个槽现在能用的会话 id；过期了当没有（顺手把过期项清掉）。"""
        stamp = time.time() if now is None else float(now)
        with self._lock:
            entry = self._slots.get(kind)
            if not entry:
                return ""
            if entry.expired(stamp):
                self._slots.pop(kind, None)
                self._save()
                return ""
            return entry.sid

    def touch(self, kind: str, now: float | None = None) -> None:
        """刚用过它：把「最后使用时间」推到现在（TTL 从这一刻起算）。"""
        stamp = time.time() if now is None else float(now)
        with self._lock:
            entry = self._slots.get(kind)
            if entry:
                entry.used = stamp

    def renew(self, kind: str = "", owner: str = "", lease: float | None = None, sid: str = "") -> bool:
        """给某个槽 / 会话续约（心跳）：owner 不匹配时拒绝，返回是否续上。"""
        with self._lock:
            entry = self._slots.get(kind) if kind else None
            if entry is None and sid:
                target = str(sid).strip()
                entry = next((e for e in self._slots.values() if e.sid == target), None)
            if entry is None:
                return False
            if owner and entry.owner and str(owner) != entry.owner:
                return False
            now = time.time()
            entry.used = now
            if lease is not None:
                entry.lease = float(lease or 0.0)
                entry.lease_until = now + entry.lease if entry.lease > 0 else 0.0
            elif entry.lease > 0:
                entry.lease_until = now + entry.lease
            self._save()
            return True

    def mark(self, kind: str, alive: bool | None) -> None:
        """给某个槽标一次存活探测结果（True 活着 / False 死了 / None 探不出来）。"""
        with self._lock:
            entry = self._slots.get(kind)
            if entry:
                entry.alive = alive
                if alive:
                    entry.used = time.time()

    def release(self, kind: str) -> None:
        with self._lock:
            if self._slots.pop(kind, None) is not None:
                self._save()

    def has_sid(self, sid: str) -> bool:
        """这条会话是不是还被某个槽引用着（顶槽时判断旧会话要不要立刻通知引擎释放）。"""
        sid = str(sid or "").strip()
        if not sid:
            return False
        with self._lock:
            self._sweep(time.time())
            return any(entry.sid == sid for entry in self._slots.values())

    def release_sid(self, sid: str) -> None:
        """某条会话被 LiveTalking 判死了：所有引用它的槽一起清掉。"""
        sid = str(sid or "").strip()
        if not sid:
            return
        with self._lock:
            changed = False
            for kind in [k for k, e in self._slots.items() if e.sid == sid]:
                self._slots.pop(kind, None)
                changed = True
            if changed:
                self._save()

    # ── 维护 ──
    def _sweep(self, now: float) -> None:
        """丢过期项；槽位超过上限时丢最久没用的（LiveTalking 最多 5 个会话）。"""
        for kind in [k for k, e in self._slots.items() if e.expired(now)]:
            self._slots.pop(kind, None)
        if len(self._slots) <= self.max_entries:
            return
        order = sorted(self._slots.items(), key=lambda kv: kv[1].used)
        for kind, _entry in order[: len(self._slots) - self.max_entries]:
            self._slots.pop(kind, None)

    def sweep(self) -> None:
        with self._lock:
            before = len(self._slots)
            self._sweep(time.time())
            if len(self._slots) != before:
                self._save()

    def reclaim_expired(self, now: float | None = None) -> list[dict[str, Any]]:
        """回收所有过期租约 / 超时槽，返回被回收的条目（供调用方通知引擎释放会话）。"""
        stamp = time.time() if now is None else float(now)
        with self._lock:
            expired: list[dict[str, Any]] = []
            for kind in [k for k, e in self._slots.items() if e.expired(stamp)]:
                entry = self._slots.pop(kind)
                reason = "lease" if (entry.lease_until > 0 and stamp > entry.lease_until) else "ttl"
                expired.append({"slot": kind, "sid": entry.sid, "provider": entry.provider,
                                "owner": entry.owner, "reason": reason})
            if expired:
                self._save()
            return expired

    def clear(self) -> None:
        with self._lock:
            if self._slots:
                self._slots.clear()
                self._save()

    # ── 观察 ──
    def summary(self) -> dict[str, Any]:
        """给界面 / 日志看的一眼账（不含任何秘密，sid 是本地进程内的）。"""
        now = time.time()
        with self._lock:
            self._sweep(now)
            main = self._slots.get(MAIN)
            previews = sorted(
                (e for k, e in self._slots.items() if k.startswith(PREVIEW_PREFIX)),
                key=lambda e: e.created)
            channels = sorted(
                (e for k, e in self._slots.items() if k.startswith(CHANNEL_PREFIX)),
                key=lambda e: e.created)
            return {
                "main": main.view(now) if main else None,
                "previews": [e.view(now) for e in previews],
                "channels": [e.view(now) for e in channels],
                "count": (1 if main else 0) + len(previews) + len(channels),
                "previewTtl": self.preview_ttl,
            }
