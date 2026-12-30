# -*- coding: UTF-8 -*-
"""数字人画面镜像（P1 单会话 + 镜像）：WebRTC 模式下只有上播窗口连引擎。

LiveTalking 一条 /offer = 一个会话 + 一条 PeerConnection，引擎那边的 render thread
也只喂一个观看端（见 live-talking server/webrtc.py HumanPlayer）。以前数字人管理预览、
直播间取景框、多路格子各自 /offer，每次检测/保存/刷新预览都会重建会话，旧会话又要等
引擎 45 秒回收，很快攒满 5 条上限 → 新 offer 被拒 → 界面反复「创建/关闭」。

这里改成：**真正持有 WebRTC 会话的页面（直播窗口主会话 / 多路格子）把画面缩成 JPEG
帧上报到本进程；数字人管理预览、直播间取景框改用镜像流（MJPEG 帧推送）看画面。**
不再建 PeerConnection、不再 /offer，也不再占用引擎会话名额。

MJPEG 模式（集中分发）原本就只开一条会话、各页面共享，仍走原来的 /stream.mjpg +
/stream.pcm，不经过这里（用户 m00422：MJPEG 那条原来就正常要保留）。
"""
from __future__ import annotations

import threading
import time
from typing import Any

# 观看者多久没来续约就算走了（预览页每 4s 续一次）
WATCH_TTL = 12.0
# 超过这么久没有新帧，就算「hub 暂时没画面」（连不上 / 口播间隙 / 页面隐藏）
FRAME_TTL = 6.0
# 单帧上限（缩到宽 480 的 JPEG 一般 20~60KB，这里只防误传）
MAX_FRAME_BYTES = 2 * 1024 * 1024
# 同一家服务商最多记多少个观看者（页面重建/漏了 release 也不会无限涨）
MAX_WATCHERS = 32


def _name(provider: Any) -> str:
    return str(provider or "").strip().lower()


class PreviewMirror:
    """按 provider 存最新一帧 + 记录谁在看（线程安全；接口都在同一事件循环里调用）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frames: dict[str, dict[str, Any]] = {}
        self._watchers: dict[str, dict[str, float]] = {}

    # ── 帧 ──
    def put_frame(self, provider: str, data: bytes, width: int = 0, height: int = 0) -> bool:
        """上播页面 POST 来的一帧 JPEG。校验失败直接丢弃（返回 False）。"""
        name = _name(provider)
        if not name or not data or len(data) > MAX_FRAME_BYTES:
            return False
        if data[:2] != b"\xff\xd8":
            return False
        now = time.time()
        with self._lock:
            self._frames[name] = {
                "data": bytes(data),
                "w": max(0, int(width or 0)),
                "h": max(0, int(height or 0)),
                "ts": now,
            }
        return True

    def frame(self, provider: str) -> dict[str, Any] | None:
        """最新一帧（没有就 None；过期帧仍返回，带 age 供调用方判断是否还新鲜）。"""
        name = _name(provider)
        if not name:
            return None
        with self._lock:
            item = self._frames.get(name)
            if not item:
                return None
            return {
                "data": item["data"],
                "w": item["w"],
                "h": item["h"],
                "ts": item["ts"],
                "age": max(0.0, time.time() - item["ts"]),
            }

    def clear_frame(self, provider: str) -> None:
        name = _name(provider)
        if not name:
            return
        with self._lock:
            self._frames.pop(name, None)

    # ── 观看者 ──
    def watch(self, provider: str, watcher: str, release: bool = False) -> bool:
        """登记/续约/释放一个观看者。返回这一家现在有没有人在看。"""
        name = _name(provider)
        wid = str(watcher or "").strip() or "anonymous"
        if not name:
            return False
        now = time.time()
        with self._lock:
            group = self._watchers.setdefault(name, {})
            # 顺手清理过期和超量的
            for key in [k for k, ts in group.items() if now - ts > WATCH_TTL]:
                group.pop(key, None)
            if release:
                group.pop(wid, None)
            else:
                if wid not in group and len(group) >= MAX_WATCHERS:
                    oldest = min(group, key=lambda k: group[k])
                    group.pop(oldest, None)
                group[wid] = now
            alive = bool(group)
            if not alive:
                self._watchers.pop(name, None)
            return alive

    def watched(self, provider: str = "") -> bool:
        """有没有人在看镜像：不传 provider 表示任意一家。"""
        name = _name(provider)
        now = time.time()
        with self._lock:
            if name:
                group = self._watchers.get(name) or {}
                return any(now - ts <= WATCH_TTL for ts in group.values())
            for group in self._watchers.values():
                if any(now - ts <= WATCH_TTL for ts in group.values()):
                    return True
            return False

    def watchers(self, provider: str = "") -> int:
        name = _name(provider)
        now = time.time()
        with self._lock:
            if name:
                group = self._watchers.get(name) or {}
                return sum(1 for ts in group.values() if now - ts <= WATCH_TTL)
            total = 0
            for group in self._watchers.values():
                total += sum(1 for ts in group.values() if now - ts <= WATCH_TTL)
            return total

    def status(self, provider: str) -> dict[str, Any]:
        name = _name(provider)
        frame = self.frame(name)
        age = float(frame["age"]) if frame else None
        return {
            "ok": True,
            "provider": name,
            "hasFrame": bool(frame and age is not None and age <= FRAME_TTL),
            "age": age,
            "w": int(frame["w"]) if frame else 0,
            "h": int(frame["h"]) if frame else 0,
            "watchers": self.watchers(name),
            "watched": self.watched(name),
        }

    def reset(self) -> None:
        with self._lock:
            self._frames.clear()
            self._watchers.clear()
