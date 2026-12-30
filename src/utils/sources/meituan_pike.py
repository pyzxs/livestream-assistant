# -*- coding: UTF-8 -*-
"""美团直播间 pike IM 协议（直连 / 浏览器抓帧共用）。

2026-12-16 用真实浏览器对着正在直播的美团 H5 房间抓包核对过：

* 连接：`wss://pike-room-webhl.meituan.com/pike/?bizId=dzu_live_pike&EIO=3&transport=websocket`
  （备用 pike-room-websh.meituan.com / wss://pikem1.sankuai.com / wss://pikem0.sankuai.com）。
* 外层是 Engine.IO + Socket.IO：服务端先发 `0{...}`、`40`，之后是
  `42["pike", {v, c, d}]`；`d` 是一段 JSON 字符串，里面是 `{command, data}`。
* 登录用 livegeneralinfo.bin 返回的 `alias` + 当前毫秒时间戳 + MD5 签名；
  签名 = base64(md5(bizId + appName + random + checkType + alias + 固定盐))。
* 登录后 command=17 入房（token 来自登录回执 command=2），再发 command=15 拉消息；
  服务端用 command=16 下发 `data.ms[]`，每项 `{c: "<消息JSON字符串>", m: "<消息id>"}`，
  更新 data.lm / data.lt 后带回去继续拉。
* 房间消息的 `c` 里就是 H5 用的消息对象：实时聊天是 `msgType==10101`（COMMENT_LIST），
  正文在 `imMsgDTO.batchComments[]`，每条评论顶层有 `content` / `commentId` /
  `imUserDTO`（H5 的聊天列表只订阅 10101，不订阅 2）；历史/个别通道也会直接给
  `msgType==2`（正文在 `imMsgDTO.content`）。
* 互动消息：`msgType==1` 点赞（`imMsgDTO.likeCount` 是房间累计值，按差量算本次赞数）、
  `msgType==3/4` 免费/付费礼物（`imMsgDTO.giftName` + `batterTimes`）、
  `msgType==17/18` 分享/关注、`msgType==101`（USER_ACTION，按 `imMsgDTO.subMsgType`
  1 进场 / 2 点赞 / 3 关注 / 4 分享）、`msgType==5` 直接进场。

本模块只做“协议编解码 + 直连客户端”，LiveEvent 的组装交给 pike_message_to_events()；
MeituanSource 负责状态判断、通道回退与事件发出。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import time
from typing import Any, AsyncIterator, Callable

from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent

from src.utils.sources.meituan_pike_proto import *  # noqa: F401,F403
from src.utils.sources.meituan_pike_proto import (_as_int, _base_raw, _chat_event, _clean_text, _comment_list_events, _dict, _gift_event, _json_loads, _like_events, _pack_event, _social_event, _user_action_events)  # noqa: F401



# ── 直连客户端 ──
async def _connect_pike(url: str, headers: dict[str, str] | None = None) -> Any:
    """连接 pike；websockets <15 没有 additional_headers 时退回旧参数。"""
    from websockets.asyncio.client import connect

    kwargs: dict[str, Any] = {
        "max_size": 8 * 1024 * 1024,
        "open_timeout": OPEN_TIMEOUT,
        "ping_interval": None,   # 心跳走 Engine.IO 的 2/3 文本包
        "additional_headers": headers or DEFAULT_HEADERS,
    }
    try:
        return await connect(url, **kwargs)
    except TypeError:
        kwargs.pop("additional_headers", None)
        kwargs["extra_headers"] = headers or DEFAULT_HEADERS
        return await connect(url, **kwargs)


async def _next_pike(ws: Any, timeout: float) -> tuple[int | None, Any] | None:
    """读下一条 pike 事件（同时回 Engine.IO 心跳）；超时返回 None。"""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except asyncio.TimeoutError:
            return None
        if isinstance(raw, bytes):
            continue
        text = raw.strip()
        if text == "2":
            await ws.send("3")
            continue
        parsed = parse_pike_frame(text)
        if parsed is not None:
            return parsed


async def _open_and_join(
    url: str,
    alias: str,
    chat_room_id: Any,
    live_id: str,
) -> tuple[Any, str]:
    """连一个节点并完成登录 + 入房；失败抛异常（调用方可换下一个节点）。"""
    headers = dict(DEFAULT_HEADERS)
    headers["Referer"] = (
        "https://g.meituan.com/app/business-live-broadcast/live-detail-new.html"
        f"?liveid={live_id}&notitlebar=1&page_source=livestream_share"
    )
    ws = await _connect_pike(url, headers)
    try:
        # 等 Socket.IO 的 40（连接就绪）；期间的 Engine.IO 包忽略/回心跳
        deadline = asyncio.get_running_loop().time() + LOGIN_TIMEOUT
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise RuntimeError("pike 等待连接就绪超时")
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            if isinstance(raw, bytes):
                continue
            text = raw.strip()
            if text == "2":
                await ws.send("3")
            if text == "40":
                break
        await ws.send(build_login_frame(alias))
        token = ""
        deadline = asyncio.get_running_loop().time() + LOGIN_TIMEOUT
        while not token:
            parsed = await _next_pike(ws, max(0.1, deadline - asyncio.get_running_loop().time()))
            if parsed is None:
                raise RuntimeError("pike 登录回执超时")
            command, data = parsed
            if command != 2:
                continue
            if not isinstance(data, dict) or data.get("status") not in (0, "0"):
                raise RuntimeError(f"pike 登录被拒绝：{str(data)[:160]}")
            token = str(data.get("token") or data.get("sessionId") or "")
        await ws.send(build_join_frame(chat_room_id, token))
        deadline = asyncio.get_running_loop().time() + JOIN_TIMEOUT
        while True:
            parsed = await _next_pike(ws, max(0.1, deadline - asyncio.get_running_loop().time()))
            if parsed is None:
                raise RuntimeError("pike 入房回执超时")
            command, data = parsed
            if command != 18:
                continue
            if isinstance(data, dict) and data.get("s") not in (0, "0", None):
                raise RuntimeError(f"pike 入房失败：{str(data)[:160]}")
            break
        return ws, token
    except BaseException:
        await ws.close()
        raise


async def stream_pike_events(
    alias: str,
    chat_room_id: Any,
    live_id: str,
    *,
    source: str = "meituan",
    label: str = "美团直播（网页采集）",
    on_ready: Callable[[], Any] | None = None,
    state: dict[str, Any] | None = None,
) -> AsyncIterator[list[LiveEvent]]:
    """直连 pike：登录 → 入房 → 每 0.5 秒拉一次消息，产出 LiveEvent 页。

    先试各个节点，连上并成功入房后才会回调 on_ready；所有节点都失败时抛异常，
    由 MeituanSource 回退到 pullmsg / 浏览器通道。state 用于跨帧保存点赞累计值。
    """
    state = {} if state is None else state
    last_error: Exception | None = None
    for url in PIKE_URLS:
        ws = None
        try:
            ws, token = await _open_and_join(url, alias, chat_room_id, live_id)
            logger.info(f"{label} pike 直连已连上（liveid={live_id}，{url.split('/')[2]}）")
            if on_ready is not None:
                try:
                    result = on_ready()
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 - 回调失败不影响采集
                    logger.exception(f"{label}pike on_ready 回调失败")
            lm: Any = -1
            lt: Any = -1
            await ws.send(build_pull_frame(chat_room_id, token, lm=lm, lt=lt))
            next_pull = asyncio.get_running_loop().time() + PULL_INTERVAL
            while True:
                now = asyncio.get_running_loop().time()
                if now >= next_pull:
                    await ws.send(build_pull_frame(chat_room_id, token, lm=lm, lt=lt))
                    next_pull = now + PULL_INTERVAL
                parsed = await _next_pike(ws, max(0.05, next_pull - asyncio.get_running_loop().time()))
                if parsed is None:
                    continue
                command, data = parsed
                if command != 16:
                    continue
                if isinstance(data, dict):
                    if data.get("lm") is not None:
                        lm = data.get("lm")
                    if data.get("lt") is not None:
                        lt = data.get("lt")
                events: list[LiveEvent] = []
                for message in extract_pike_messages(data):
                    events.extend(
                        pike_message_to_events(
                            message,
                            source=source,
                            channel="pike",
                            state=state,
                        )
                    )
                if events:
                    yield events
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 换下一个节点
            last_error = exc
            logger.debug(f"{label} pike 节点不可用（{url.split('/')[2]}）：{str(exc)[:160]}")
        finally:
            if ws is not None:
                try:
                    await ws.close()
                except Exception:  # noqa: BLE001
                    pass
    raise RuntimeError(f"所有 pike 节点都没连上：{str(last_error or '未知错误')[:200]}")
