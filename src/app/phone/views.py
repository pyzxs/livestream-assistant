# -*- coding: UTF-8 -*-
"""手机摄像头域 HTTP 接口（薄接口层：校验 → 调 runtime.phone → 统一返回）。

只有四条 + 一条流：
    GET  /phone/info    扫码弹窗要的地址 / 二维码 / 状态（?start=1 顺手把服务拉起来）
    GET  /phone/state   轻量状态（画布轮询它判断「手机在线没」）
    POST /phone/start   起手机连接服务（幂等）
    POST /phone/stop    停手机连接服务（手机那头会断，要重新扫码）
    GET  /phone/stream  MJPEG（画布预览与绿幕窗口各自 <img> 拉它）
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from src.core.runtime import runtime

router = APIRouter(tags=["app"])

# MJPEG 的每条连接都是长连接，一定不能进浏览器缓存
STREAM_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
    # 反向代理（如果哪天前面挂一个）不要攒包，否则会变成一张一张地蹦
    "X-Accel-Buffering": "no",
}


@router.get("/phone/info")
async def phone_info(start: bool = Query(False)) -> dict[str, Any]:
    """扫码弹窗打开时调用；start=1 表示「顺手把连接服务拉起来」。"""
    if start:
        await runtime.phone.start()
    return runtime.phone.info()


@router.get("/phone/state")
async def phone_state() -> dict[str, Any]:
    return runtime.phone.state()


@router.post("/phone/start")
async def phone_start() -> dict[str, Any]:
    return await runtime.phone.start()


@router.post("/phone/stop")
async def phone_stop() -> dict[str, Any]:
    return await runtime.phone.stop()


@router.get("/phone/stream")
async def phone_stream() -> StreamingResponse:
    """手机画面（MJPEG）。

    没有手机连着时这里**不返回错误**：连接会一直挂着等第一帧。这样界面上的 <img>
    不会变成一张碎图，手机一连上画面就自己出来（不用刷新页面）。
    """
    return StreamingResponse(
        runtime.phone.frames(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers=STREAM_HEADERS,
    )


routers = [router]