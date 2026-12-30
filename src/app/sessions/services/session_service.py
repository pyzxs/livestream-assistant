# -*- coding: UTF-8 -*-
"""直播场次：什么时候算「一场直播」、操作记录、以及给界面用的状态。

2026-11-29 用户：系统设置 › 直播场次，记录直播类型、开始 / 停止和操作，
并且能删除记录、清理本场产生的数据（监听弹幕、回复消息、直播话术等）。

一场直播的边界（同时只会有一场）：
  - 开始监听 或 开始音频播报 → 开一场（哪边先动算哪边，type 记平台名 / 本地）；
  - 停止监听 / 停止播报时，另一边也没在跑 → 结束这一场；
  - 退出程序 → 结束；上次没正常退出留下的「进行中」在启动时收尾（见 boot）。
这样主播中途暂停播报、重开播报都不会把一场拆成好几场。
"""
from __future__ import annotations

from typing import Any

from loguru import logger

from src.core import db
from src.core.events import bus


class SessionTracker:
    def __init__(self) -> None:
        self._id = 0

    # ── 状态 ──
    @property
    def id(self) -> int:
        return int(self._id or 0)

    def status(self) -> dict[str, Any]:
        return {"id": self.id, "active": db.session_active()}

    def _publish(self) -> None:
        try:
            bus.publish({"type": "session", **self.status()})
        except Exception as exc:  # pragma: no cover - 推送失败不许影响播报
            logger.debug("推送直播场次状态失败：{}", exc)

    # ── 生命周期 ──
    def boot(self) -> None:
        """启动收尾：上次崩溃 / 强退留下的「进行中」场次补一个结束时间。"""
        closed = db.session_close_open()
        if closed:
            logger.info("上次直播场次没正常结束，启动时收尾 {} 场", closed)
        self._id = 0
        db.set_session_id(0)

    def ensure(self, *, source: str = "", source_name: str = "", trigger: str = "auto") -> int:
        """没有进行中的场次就开一场；已有就复用（同一场里反复开播 / 重连不重复记）。"""
        active = db.session_active()
        if active:
            self._id = int(active["id"])
            db.set_session_id(self._id)
            # 先开播报（类型记「本地」）后接直播源：把类型补成平台名，场次列表才不误导
            if source and source != "local" and str(active.get("source") or "") in ("", "local"):
                if db.session_set_source(self._id, source, source_name):
                    db.session_append_op(self._id, "切换到直播源", source_name or source)
                    self._publish()
            return self._id
        sid = db.session_start(source=source, source_name=source_name, trigger=trigger)
        if sid <= 0:
            return 0
        self._id = sid
        db.set_session_id(sid)
        db.session_append_op(sid, "开始直播", source_name or source or "本地")
        self._publish()
        return sid

    def note(self, action: str, detail: str = "") -> None:
        """记一条操作到当前场次（没有当前场次就顺手接上库里的进行中场次）。"""
        if not self._id:
            active = db.session_active()
            if active:
                self._id = int(active["id"])
                db.set_session_id(self._id)
        if self._id:
            db.session_append_op(self._id, action, detail)

    def end(self, reason: str = "") -> None:
        """结束当前场次（幂等；没有进行中的场次就什么都不做）。"""
        sid = self._id
        if not sid:
            active = db.session_active()
            sid = int(active["id"]) if active else 0
        if not sid:
            self._id = 0
            db.set_session_id(0)
            return
        db.session_append_op(sid, "结束直播", reason)
        db.session_close(sid, note=reason)
        self._id = 0
        db.set_session_id(0)
        self._publish()

    def reset(self) -> None:
        """恢复出厂：场次表整表清空之后，内存里的当前场次也归零（否则会往已删的场次上记账）。"""
        self._id = 0
        db.set_session_id(0)
        self._publish()

    def forget(self, sid: int) -> None:
        """某场被手动结束后，别再往它身上记账。"""
        if int(sid or 0) > 0 and int(sid) == self._id:
            self._id = 0
            db.set_session_id(0)
        self._publish()


tracker = SessionTracker()
