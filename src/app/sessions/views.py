# -*- coding: UTF-8 -*-
"""直播场次 HTTP 接口（系统设置 › 直播场次）：列表 / 手动结束 / 清理数据 / 删除记录。

场次本身是运行期自动开的（开始监听或开始播报），这里只做「看」和「收尾」——
主播想删掉某一场的内容，必须走这里的清理，不能直接删 events/broadcasts。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from src.core import db
from src.core.errors import fail
from src.core.runtime import runtime

router = APIRouter(tags=["app"])


@router.get("/sessions")
def sessions(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    limit = max(1, min(200, int(limit or 20)))
    offset = max(0, int(offset or 0))
    return {"ok": True, "sessions": db.session_list(limit, offset),
            "total": db.session_count(), "limit": limit, "offset": offset,
            "active": db.session_active()}


@router.post("/sessions/note")
def session_note(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """前端记一条操作（打开 / 停止视频播报之类，后端不知道的动作）。"""
    action = str(payload.get("action") or "").strip()
    if not action:
        raise fail("缺少操作名")
    runtime.sessions.note(action, str(payload.get("detail") or ""))
    return {"ok": True, "active": db.session_active()}


@router.post("/sessions/clear")
def session_clear() -> dict[str, Any]:
    """一键清空：删除所有已结束场次，进行中的那场保留。"""
    return {"ok": True, "cleared": db.session_clear_ended()}


@router.post("/sessions/{sid}/stop")
def session_stop(sid: int) -> dict[str, Any]:
    row = db.session_get(sid)
    if not row:
        raise fail("这场直播不存在")
    if not row["live"]:
        return {"ok": True, "session": row}
    db.session_append_op(sid, "手动结束直播")
    db.session_close(sid, note="手动结束")
    runtime.sessions.forget(sid)
    return {"ok": True, "session": db.session_get(sid)}


@router.post("/sessions/{sid}/purge")
def session_purge(sid: int) -> dict[str, Any]:
    row = db.session_get(sid)
    if not row:
        raise fail("这场直播不存在")
    counts = db.session_purge(sid)
    db.session_append_op(
        sid, "清理本场数据",
        f"弹幕/礼物 {counts.get('events', 0)} 条、播报 {counts.get('broadcasts', 0)} 条",
    )
    return {"ok": True, "cleared": counts, "session": db.session_get(sid)}


@router.delete("/sessions/{sid}")
def session_delete(sid: int) -> dict[str, Any]:
    row = db.session_get(sid)
    if not row:
        raise fail("这场直播不存在")
    if row["live"]:
        raise fail("这场直播还在进行，先「结束本场」再删除")
    counts = db.session_purge(sid)
    db.session_delete(sid, purge=False)
    return {"ok": True, "cleared": counts}


routers = [router]