# -*- coding: UTF-8 -*-
"""gift 域 HTTP 接口（薄接口层）。"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query

from src.app.gift.services import gift_service
from src.core.errors import fail

router = APIRouter(tags=["app"])

GIFT_WALLS: dict[str, tuple[tuple[str, int], ...]] = {}
GIFT_ICONS: dict[str, dict[str, str]] = {}
try:  # 各直播源的礼物墙（客户端礼物管理默认表格用它预填；没图标时前端按名字首字画色块）
    from src.config.gift_catalog import (
        BILIBILI_GIFTS,
        BILIBILI_GIFT_ICONS,
        DOUYIN_GIFTS,
        DOUYIN_GIFT_ICONS,
        KUAISHOU_GIFTS,
        KUAISHOU_GIFT_ICONS,
    )

    GIFT_WALLS["douyin"] = DOUYIN_GIFTS
    GIFT_ICONS["douyin"] = DOUYIN_GIFT_ICONS
    GIFT_WALLS["bilibili"] = BILIBILI_GIFTS
    GIFT_ICONS["bilibili"] = BILIBILI_GIFT_ICONS
    GIFT_WALLS["kuaishou"] = KUAISHOU_GIFTS
    GIFT_ICONS["kuaishou"] = KUAISHOU_GIFT_ICONS
except Exception:  # pragma: no cover - 目录缺失时礼物管理退回「只显示已配映射」
    GIFT_WALLS = {}

try:  # B站礼物墙（2026-12 用户要求「默认数据要插入，像抖音一样」）
    from src.config.gift_catalog import BILIBILI_GIFTS, BILIBILI_GIFT_ICONS

    GIFT_WALLS["bilibili"] = BILIBILI_GIFTS
    GIFT_ICONS["bilibili"] = BILIBILI_GIFT_ICONS
except Exception:  # pragma: no cover
    pass


@router.get("/gift/walls")
async def gift_wall_counts() -> dict[str, Any]:
    """各直播源礼物墙条数：左栏「抖音 116 / B站 65 / 快手 99」直接读它。"""
    return {"ok": True, "counts": {key: len(items) for key, items in GIFT_WALLS.items()}}


@router.get("/gift/wall")
async def gift_wall(source: str = Query("douyin")) -> dict[str, Any]:
    """某个直播源的礼物墙：名称 + 钻值（礼物管理默认把整张表填好，开关逐条打开）。"""
    key = str(source or "").strip().lower()
    key = {"douyin_web": "douyin"}.get(key, key)
    icons = GIFT_ICONS.get(key, {})
    items = [
        {"name": name, "value": int(value),
         "icon": (f"/gift-icons/{key}/" + icons[name]) if name in icons else ""}
        for name, value in GIFT_WALLS.get(key, ())
    ]
    return {"ok": True, "source": key, "items": items}



def _canon_source(value: Any) -> str:
    key = str(value or "").strip().lower()
    return {"douyin_web": "douyin", "kspdd": "kuaishou"}.get(key, key)


@router.post("/gift/prepare")
async def gift_prepare(payload: dict[str, Any]) -> dict[str, Any]:
    """礼物管理操作列的「合成」按钮：预先把「动作 + 后续动作」合成好。

    第一次收到这个礼物时不用再等转码（合成缓存命中是 0 毫秒）。同步的 ffmpeg 调用
    丢到线程里跑，别把事件循环卡住（连击多、素材大时要一两秒）。
    """
    from src.core.runtime import runtime

    body = payload or {}
    name = str(body.get("name") or "").strip()
    if not name:
        raise fail("缺少礼物名")
    source = _canon_source(body.get("source"))
    match = str(body.get("match") or "exact").strip().lower() or "exact"
    rules = list(getattr(getattr(runtime, "cfg", None), "gift_rules", None) or [])
    rule = next((r for r in rules
                 if str(getattr(r, "name", "") or "").strip() == name
                 and _canon_source(getattr(r, "source", "")) in ("", source)
                 and str(getattr(r, "match", "exact") or "exact").strip().lower() == match), None)
    if rule is None:
        raise fail("没有找到这条礼物映射（可能已经删掉了）", 404)
    try:
        items, message = await asyncio.to_thread(gift_service.prepare, rule)
    except ValueError as exc:
        raise fail(str(exc)) from exc
    return {"ok": True, "items": items, "message": message}


@router.get("/gifts")
async def list_gifts(days: int = Query(7, ge=1, le=365),
                     limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    """礼物清单：最近 N 天收到的礼物 + 礼物字典。"""
    return {
        "ok": True,
        "days": days,
        "items": gift_service.stats(days, limit),
        "catalog": gift_service.catalog(),
    }


routers = [router]