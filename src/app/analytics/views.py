# -*- coding: UTF-8 -*-
"""直播复盘 HTTP 接口：数据总览、场次复盘、粉丝档案（系统设置 › 直播复盘）。

数据都来自本地库（events / broadcasts / live_sessions / fans / daily_stats），
只读为主；粉丝档案的备注与标签由主播在这里维护，AI 回复时自动带上。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from src.core import db
from src.core.errors import fail

router = APIRouter(tags=["app"])


# ── 数据总览 / 复盘 ──
@router.get("/reports/overview")
def reports_overview(days: int = 7) -> dict[str, Any]:
    """近 N 天总览：每日趋势、累计指标、top 粉丝 / 礼物、场次数量。"""
    return {"ok": True, **db.report_overview(days)}


@router.get("/reports/session/{sid}")
def reports_session(sid: int) -> dict[str, Any]:
    """单场直播复盘：时长、事件构成、5 分钟曲线、top 粉丝 / 礼物。"""
    report = db.session_report(sid)
    if report is None:
        raise fail("这场直播不存在")
    return {"ok": True, **report}


# ── 粉丝档案（观众 CRM） ──
@router.get("/fans")
def fans(q: str = "", sort: str = "last", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    limit = max(1, min(200, int(limit or 50)))
    offset = max(0, int(offset or 0))
    items, total = db.fan_list(query=q, sort=sort, limit=limit, offset=offset)
    return {"ok": True, "fans": items, "total": total, "limit": limit, "offset": offset}


@router.get("/fans/detail")
def fan_detail(key: str = "", name: str = "", limit: int = 30) -> dict[str, Any]:
    fan = db.fan_get(key) if key else (db.fan_find(name) if name else None)
    if not fan:
        raise fail("这位观众还没有档案")
    return {"ok": True, "fan": fan, "events": db.fan_recent_events(fan, limit)}


@router.post("/fans/update")
def fan_update(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """更新主播维护的备注 / 标签（不传的字段保持原样）。"""
    key = str(payload.get("key") or "").strip()
    if not key:
        raise fail("缺少观众标识")
    if not db.fan_get(key):
        raise fail("这位观众还没有档案")
    note = payload.get("note") if "note" in payload else None
    tags = payload.get("tags") if "tags" in payload else None
    fan = db.fan_update(key, note=note, tags=tags)
    if not fan:
        raise fail("更新粉丝档案失败")
    return {"ok": True, "fan": fan}


@router.post("/fans/delete")
def fan_delete(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    key = str(payload.get("key") or "").strip()
    if not key:
        raise fail("缺少观众标识")
    if not db.fan_delete(key):
        raise fail("这位观众还没有档案")
    return {"ok": True}


routers = [router]