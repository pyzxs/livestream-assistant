# -*- coding: UTF-8 -*-
"""broadcast 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import random
from typing import Any
from fastapi import APIRouter, Body, Depends, HTTPException
from src.core.runtime import runtime


router = APIRouter(tags=["app"])

# 「测试播报」的内置文本（2026-12-05 用户：「随机的文本内容，不是固定」）。
# 为什么不能只有一句：同一句反复念，命中 TTS 合成缓存时听起来一模一样，主播根本分不出
# 「声音真的通了」还是「又放了一遍缓存」；长度 / 标点 / 数字 / 中英混排各不相同，也顺便
# 测到断句、数字读法、长句口型。要念固定内容就照旧在 body 里传 text（老接口行为不变）。
TEST_LINES = (
    "这是一条测试播报，用于确认声音和音色是否正常。",
    "欢迎来到直播间，我是你的主播，先把声音调到舒服的大小。",
    "今天场里有 3 件新品，第 2 件有优惠，记得看到最后。",
    "测试一下长句子：如果这句话能一口气念完，说明语速、停顿和断句都没有问题。",
    "晚上好呀，喝水提醒：现在离屏幕远一点，眨眨眼，再回来听我说话。",
    "OK，这是中英混排的测试：welcome，欢迎，hi，你好。",
    "一二三四五六七八九十，十九八七六五四三二一。",
)

# 上一次随机到的那一句：连点两次不该听到同一句（随机但不「重复」）
_last_test_text = ""


def pick_test_text() -> str:
    """随机挑一句测试文本，避开上一次念过的那句。"""
    global _last_test_text
    pool = [line for line in TEST_LINES if line != _last_test_text] or list(TEST_LINES)
    _last_test_text = random.choice(pool)
    return _last_test_text


@router.post("/broadcast/start")
async def broadcast_start(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    mode = str(payload.get("mode") or "audio").strip().lower()
    return {"ok": True, "status": await runtime.start_broadcast(mode)}


@router.post("/broadcast/stop")
async def broadcast_stop(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """停止播报。

    body 里 {"keepScript": true} 表示这只是**暂停**（中控台「暂停播放」）：下次
    /broadcast/start（「继续播放」）把暂停前开着的话术轮播接回来。不传（顶栏
    「停止直播」、关窗口、退出登录）就是真停，下次开播不会自动再把轮播念一遍
    （2026-12-04 用户反馈：没启动轮播池，点开播却把实时话术播出去了）。
    """
    body = payload if isinstance(payload, dict) else {}
    keep = bool(body.get("keepScript") or body.get("keep_script"))
    return {"ok": True, "status": await runtime.stop_broadcast(keep_script=keep)}


@router.post("/broadcast/pause")
async def broadcast_pause() -> dict[str, Any]:
    """暂停队列（只挡取新条目，播报器仍是 running，顶部直播开关不受影响）。"""
    runtime.broadcaster.pause_queue()
    return {"ok": True, "status": runtime.broadcaster.status()}


@router.post("/broadcast/resume")
async def broadcast_resume() -> dict[str, Any]:
    """继续队列。"""
    runtime.broadcaster.resume_queue()
    return {"ok": True, "status": runtime.broadcaster.status()}


@router.post("/broadcast/clear")
async def broadcast_clear() -> dict[str, Any]:
    return {"ok": True, "cleared": await runtime.broadcaster.clear("界面手动清空")}


@router.post("/broadcast/queue/remove")
async def broadcast_queue_remove(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    try:
        item_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="缺少要删除的队列条目 id")
    return {"ok": await runtime.broadcaster.remove(item_id, "界面手动删除")}


@router.post("/broadcast/suppress")
async def broadcast_suppress(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """抑制/恢复某几类播报（例：{"kinds": ["script"], "enabled": true}）。

    返回当前完整的抑制列表，界面据此回填开关；不传 kinds 时仅查询。
    """
    kinds = payload.get("kinds")
    if kinds is None:
        return {"ok": True, "suppressed": runtime.broadcaster.suppressed()}
    if isinstance(kinds, str):
        kinds = [kinds]
    if not isinstance(kinds, (list, tuple)):
        raise HTTPException(status_code=400, detail="kinds 必须是字符串数组，例如 [\"script\"]")
    enabled = payload.get("enabled", True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("0", "false", "no", "off", "")
    return {"ok": True, "suppressed": runtime.broadcaster.suppress(list(kinds), bool(enabled))}


@router.post("/broadcast/test")
async def broadcast_test(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """测试播报：不带 text 就随机念一句内置测试文本（2026-12-05 用户要求「不是固定」）。

    传 text 就念 text（冒烟脚本 / 界面里想指定内容时照旧）；回包把「这次念的是哪一句」
    一起带回去，界面 toast 能直接显示，主播才知道刚听到的是哪条。
    """
    body = payload if isinstance(payload, dict) else {}
    text = str(body.get("text") or "").strip() or pick_test_text()
    result = await runtime.test_speak(text)
    out = dict(result) if isinstance(result, dict) else {"ok": bool(result)}
    out["text"] = text
    return out


routers = [router]