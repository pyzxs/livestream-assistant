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

BIZ_ID = "dzu_live_pike"
SIGN_SECRET = "5d6db287-84b8-46a7-9bcf-14242de3c139"  # pike SDK 里写死的盐
CHECK_TYPE = "1"
SDK_VERSION = "2.4.4"
APP_NAME = "browser"
PLATFORM = 3
NETWORK = 4
PULL_COUNT = 400
PULL_INTERVAL = 0.5        # 拉消息间隔（秒）；H5 自己约 0.6 秒一次
OPEN_TIMEOUT = 12.0
LOGIN_TIMEOUT = 12.0
JOIN_TIMEOUT = 12.0

PIKE_URLS: tuple[str, ...] = (
    "wss://pike-room-webhl.meituan.com/pike/?bizId=dzu_live_pike&EIO=3&transport=websocket",
    "wss://pike-room-websh.meituan.com/pike/?bizId=dzu_live_pike&EIO=3&transport=websocket",
    "wss://pikem1.sankuai.com/pike/?bizId=dzu_live_pike&EIO=3&transport=websocket",
    "wss://pikem0.sankuai.com/pike/?bizId=dzu_live_pike&EIO=3&transport=websocket",
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Origin": "https://g.meituan.com",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 消息类型（H5 的 mlive 常量）：实时聊天是 10101（COMMENT_LIST，一批评论在
# imMsgDTO.batchComments 里）；2 是历史/直出消息里的评论；5=进场；101 是
# USER_ACTION，按 imMsgDTO.subMsgType 细分（1 进场 / 2 点赞 / 3 关注 / 4 分享）。
CHAT_MSG_TYPE = 2
COMMENT_LIST_MSG_TYPE = 10101
MEMBER_MSG_TYPE = 5
LIKE_MSG_TYPE = 1
FREE_GIFT_MSG_TYPE = 3
GIFT_MSG_TYPE = 4
GIFT_COMMENT_MSG_TYPE = 7
USER_SHARE_MSG_TYPE = 17
USER_FOLLOW_MSG_TYPE = 18
USER_ACTION_MSG_TYPE = 101
MEMBER_MSG_TYPES = (MEMBER_MSG_TYPE, USER_ACTION_MSG_TYPE)

# USER_ACTION 的 subMsgType（H5 的 Br 表）：1 进场 / 2 点赞 / 3 关注 / 4 分享。
USER_ACTION_MEMBER = 1
USER_ACTION_LIKE = 2
USER_ACTION_FOLLOW = 3
USER_ACTION_SHARE = 4


# ── 编解码 ──
def _json_loads(value: Any) -> Any:
    """字符串才解析；解析失败原样返回（协议里常出现“字符串里套 JSON”）。"""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "["):
            try:
                return json.loads(text)
            except ValueError:
                return value
    return value


def pike_signature(
    random_ms: int | float,
    alias: str,
    *,
    biz_id: str = BIZ_ID,
    app_name: str = APP_NAME,
    check_type: str = CHECK_TYPE,
    device_id: str | None = None,
    session_id: str | None = None,
    stable_token: str | None = None,
    tags: Any = None,
    room: Any = None,
    route: Any = None,
) -> str:
    """复刻 pike SDK 的登录签名（2026-12 用抓到的真实登录帧验过）。"""
    parts = [
        biz_id,
        app_name,
        str(random_ms),
        check_type,
        device_id,
        session_id,
        stable_token,
        tags,
        alias,
        room,
        route,
    ]
    raw = "".join(str(part) for part in parts if part) + SIGN_SECRET
    return base64.b64encode(hashlib.md5(raw.encode("utf-8")).digest()).decode("ascii")


def _pack_event(v: int, c: int, command: int, data: Any) -> str:
    inner = json.dumps(
        {"command": command, "data": data},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    body = json.dumps(
        {"v": v, "c": c, "d": inner},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return "42" + json.dumps(["pike", json.loads(body)], separators=(",", ":"), ensure_ascii=False)


def build_login_frame(alias: str, *, random_ms: int | float | None = None) -> str:
    """登录帧（command=1）。random 必须是毫秒时间戳，签名里也会用。"""
    rand = int(random_ms if random_ms is not None else time.time() * 1000)
    payload = {
        "bizId": BIZ_ID,
        "businessId": BIZ_ID,
        "random": rand,
        "appName": APP_NAME,
        "platform": PLATFORM,
        "network": NETWORK,
        "deviceId": None,
        "extra": {},
        "swimlane": "",
        "alias": str(alias or ""),
        "sessionId": None,
        "signature": pike_signature(rand, str(alias or "")),
        "checkType": CHECK_TYPE,
        "rt": None,
        "sdkVersion": SDK_VERSION,
    }
    return _pack_event(1, 1, 1, payload)


def build_join_frame(chat_room_id: Any, token: str) -> str:
    """入房帧（command=17）；r 是数字房间号，t=1。"""
    return _pack_event(1, 1, 17, {"r": int(chat_room_id), "t": 1, "token": token})


def build_pull_frame(
    chat_room_id: Any,
    token: str,
    *,
    lm: Any = -1,
    lt: Any = -1,
    count: int = PULL_COUNT,
) -> str:
    """拉消息帧（command=15）；lm/lt 用服务端回执里的最后游标。"""
    return _pack_event(
        2,
        1,
        15,
        {"r": str(chat_room_id), "lm": lm, "lt": lt, "c": count, "token": token},
    )


def parse_pike_frame(raw: Any) -> tuple[int | None, Any] | None:
    """一帧 WebSocket 文本 → (command, data)；不是 pike 事件返回 None。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text.startswith("42"):
        return None
    try:
        packet = json.loads(text[2:])
    except ValueError:
        return None
    if not isinstance(packet, list) or len(packet) < 2 or packet[0] != "pike":
        return None
    body = packet[1]
    if isinstance(body, str):
        body = _json_loads(body)
    if not isinstance(body, dict):
        return None
    inner = _json_loads(body.get("d"))
    if not isinstance(inner, dict):
        return None
    command = inner.get("command")
    data = _json_loads(inner.get("data"))
    try:
        command = int(command)
    except (TypeError, ValueError):
        command = None
    return command, data


def decode_message(item: Any) -> dict[str, Any] | None:
    """pike 的 `{c: "...", m: "..."}` 或直接消息对象 → 消息 JSON 对象。"""
    if not isinstance(item, dict):
        return None
    for key in ("c", "message", "msg"):
        value = item.get(key)
        if isinstance(value, (str, dict)):
            parsed = _json_loads(value)
            if isinstance(parsed, dict):
                return parsed
    if any(key in item for key in ("msgType", "imMsgDTO", "imUserDTO")):
        return item
    return None


def extract_pike_messages(data: Any) -> list[dict[str, Any]]:
    """command=16 的 data（或 pullmsg 的 msgs 列表）→ 消息对象列表。"""
    if isinstance(data, str):
        data = _json_loads(data)
    items: Any = None
    if isinstance(data, dict):
        for key in ("ms", "messages", "msgs", "messageList"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    elif isinstance(data, list):
        items = data
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        message = decode_message(item)
        if message is not None:
            out.append(message)
    return out


def message_id(message: dict[str, Any]) -> str:
    """尽量找一个稳定的消息 id（优先 imMsgDTO.commentId / snNo）。"""
    msg_box = message.get("imMsgDTO") or {}
    if isinstance(msg_box, dict):
        for key in ("commentId", "snNo", "msgId", "id"):
            value = msg_box.get(key)
            if value not in (None, ""):
                return str(value)
    for key in ("commentId", "msgId", "id"):
        value = message.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _clean_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _chat_event(
    user: str,
    content: str,
    *,
    msg_id: str,
    user_id: str,
    source: str,
    channel: str,
) -> LiveEvent:
    return LiveEvent(
        kind=ev.CHAT,
        user=user or "观众",
        content=content,
        source=source,
        raw={
            "text": f"{user}：{content}" if user else content,
            "platform": source,
            "channel": channel,
            "msgId": str(msg_id or ""),
            "userId": str(user_id or ""),
        },
    )


def _comment_list_events(
    msg_box: dict[str, Any],
    *,
    source: str,
    channel: str,
) -> list[LiveEvent]:
    """msgType=10101：把 imMsgDTO.batchComments 里的评论逐条转成聊天事件。

    H5 的聊天列表只订阅 COMMENT_LIST，每条评论的内容在评论自身的顶层 content、
    用户/commentId 也在顶层（与历史接口的 msgType=2 + imMsgDTO.content 不同）。
    """
    batch = msg_box.get("batchComments")
    if batch is None:
        batch = msg_box.get("batch_comments")
    if isinstance(batch, dict):
        batch = [batch]
    if not isinstance(batch, list):
        return []
    events: list[LiveEvent] = []
    for comment in batch:
        if not isinstance(comment, dict):
            continue
        user_box = _dict(comment.get("imUserDTO"))
        comment_msg_box = _dict(comment.get("imMsgDTO"))
        user = _clean_text(user_box.get("userName"), 80)
        content = _clean_text(comment.get("content"), 300)
        if not content:
            content = _clean_text(comment_msg_box.get("content"), 300)
        if not content:
            continue
        user_id = str(user_box.get("userId") or "")
        events.append(
            _chat_event(
                user,
                content,
                msg_id=message_id(comment),
                user_id=user_id,
                source=source,
                channel=channel,
            )
        )
    return events


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _base_raw(
    message: dict[str, Any],
    user_box: dict[str, Any],
    *,
    source: str,
    channel: str,
    text: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "text": text,
        "platform": source,
        "channel": channel,
        "msgId": message_id(message),
        "userId": str(user_box.get("userId") or ""),
    }
    if extra:
        raw.update(extra)
    return raw


def _gift_event(
    message: dict[str, Any],
    msg_box: dict[str, Any],
    user_box: dict[str, Any],
    *,
    msg_type: int,
    source: str,
    channel: str,
) -> LiveEvent:
    """msgType=3/4：免费礼物 / 付费礼物，数量在 imMsgDTO.batterTimes。"""
    user = _clean_text(user_box.get("userName"), 80) or "观众"
    gift_name = _clean_text(
        msg_box.get("giftName")
        or msg_box.get("gift_name")
        or message.get("giftName"),
        80,
    ) or "礼物"
    count_value = msg_box.get("batterTimes")
    if count_value in (None, ""):
        count_value = (
            msg_box.get("giftCount")
            or msg_box.get("count")
            or message.get("batterTimes")
        )
    count = max(1, _as_int(count_value, 1))
    return LiveEvent(
        kind=ev.GIFT,
        user=user,
        user_id=str(user_box.get("userId") or ""),
        gift_name=gift_name,
        gift_count=count,
        source=source,
        raw=_base_raw(
            message,
            user_box,
            source=source,
            channel=channel,
            text=f"{user}送出{gift_name}×{count}",
            extra={
                "msgType": msg_type,
                "giftName": gift_name,
                "batterTimes": count,
            },
        ),
    )


def _like_events(
    message: dict[str, Any],
    msg_box: dict[str, Any],
    user_box: dict[str, Any],
    *,
    msg_type: int,
    source: str,
    channel: str,
    state: dict[str, Any] | None,
) -> list[LiveEvent]:
    """msgType=1：点赞数在 imMsgDTO.likeCount，是房间累计值。

    H5 用本次 likeCount 减上一次的累计值得到新增赞数（n<=0 忽略）；超过 10 时
    改播放大数字 animationNums。这里复用同一份差量逻辑，state 跨帧保存上一次
    累计值；调用方没给 state 时退化为按 animationNums/1 计，避免把 800 多总赞
    当成一次点赞。
    """
    like_total = msg_box.get("likeCount")
    if like_total is None:
        like_total = message.get("likeCount")
    total = _as_int(like_total, 0)
    animation_value = msg_box.get("animationNums")
    if animation_value is None:
        animation_value = message.get("animationNums")
    animation = _as_int(animation_value, 0)
    if total <= 0 and animation <= 0:
        return []
    user = _clean_text(user_box.get("userName"), 80) or "观众"
    count = 0
    if total > 0:
        if state is None:
            count = max(1, animation or 1)
        else:
            previous = state.get("like_count")
            if previous is None:
                state["like_count"] = total
                count = max(1, animation or 1)
            else:
                delta = total - _as_int(previous, 0)
                if delta <= 0:
                    return []
                state["like_count"] = total
                count = delta if delta <= 10 else max(1, animation or delta)
    else:
        count = max(1, animation or 1)
    return [
        LiveEvent(
            kind=ev.LIKE,
            user=user,
            user_id=str(user_box.get("userId") or ""),
            like_count=count,
            source=source,
            raw=_base_raw(
                message,
                user_box,
                source=source,
                channel=channel,
                text=f"{user}为主播点赞×{count}",
                extra={
                    "msgType": msg_type,
                    "likeCount": total,
                    "animationNums": animation,
                },
            ),
        )
    ]


def _social_event(
    message: dict[str, Any],
    user_box: dict[str, Any],
    content: str,
    *,
    source: str,
    channel: str,
    extra: dict[str, Any] | None = None,
) -> LiveEvent:
    user = _clean_text(user_box.get("userName"), 80) or "观众"
    return LiveEvent(
        kind=ev.SOCIAL,
        user=user,
        user_id=str(user_box.get("userId") or ""),
        content=content,
        source=source,
        raw=_base_raw(
            message,
            user_box,
            source=source,
            channel=channel,
            text=f"{user}{content}",
            extra=extra,
        ),
    )


def _user_action_events(
    message: dict[str, Any],
    msg_box: dict[str, Any],
    user_box: dict[str, Any],
    *,
    source: str,
    channel: str,
) -> list[LiveEvent]:
    """msgType=101：按 imMsgDTO.subMsgType 分发进场 / 点赞 / 关注 / 分享。

    没带 subMsgType 的老消息按进场兜底（历史行为）。1/3/4 必须有昵称，
    否则不生成一条没有人的空事件。
    """
    sub_value = msg_box.get("subMsgType")
    if sub_value in (None, ""):
        sub_value = message.get("subMsgType")
    sub_type = USER_ACTION_MEMBER if sub_value in (None, "") else _as_int(sub_value, -1)
    user = _clean_text(user_box.get("userName"), 80)
    extra = {"msgType": USER_ACTION_MSG_TYPE, "subMsgType": sub_type}
    if sub_type == USER_ACTION_MEMBER:
        if not user:
            return []
        return [
            LiveEvent(
                kind=ev.MEMBER,
                user=user,
                user_id=str(user_box.get("userId") or ""),
                content="进入直播间",
                source=source,
                raw=_base_raw(
                    message,
                    user_box,
                    source=source,
                    channel=channel,
                    text=f"{user}进入直播间",
                    extra=extra,
                ),
            )
        ]
    if sub_type == USER_ACTION_LIKE:
        return [
            LiveEvent(
                kind=ev.LIKE,
                user=user or "观众",
                user_id=str(user_box.get("userId") or ""),
                like_count=1,
                source=source,
                raw=_base_raw(
                    message,
                    user_box,
                    source=source,
                    channel=channel,
                    text=f"{user or '观众'}为主播点赞",
                    extra=extra,
                ),
            )
        ]
    if sub_type == USER_ACTION_FOLLOW:
        if not user:
            return []
        return [
            _social_event(
                message,
                user_box,
                "关注了主播",
                source=source,
                channel=channel,
                extra=extra,
            )
        ]
    if sub_type == USER_ACTION_SHARE:
        if not user:
            return []
        return [
            _social_event(
                message,
                user_box,
                "分享了直播间",
                source=source,
                channel=channel,
                extra=extra,
            )
        ]
    return []


def pike_message_to_events(
    message: dict[str, Any],
    *,
    source: str = "meituan",
    channel: str = "pike",
    state: dict[str, Any] | None = None,
) -> list[LiveEvent]:
    """一条美团消息对象 → 0..N 个 LiveEvent（COMMENT_LIST 一批会有多条评论）。

    state 只用于点赞累计值的差量计算（可选项，跨消息共享同一个 dict）。
    """
    if not isinstance(message, dict):
        return []
    msg_type = message.get("msgType")
    try:
        msg_type = int(msg_type)
    except (TypeError, ValueError):
        msg_type = None
    user_box = _dict(message.get("imUserDTO"))
    msg_box = _dict(message.get("imMsgDTO"))
    if msg_type == COMMENT_LIST_MSG_TYPE:
        return _comment_list_events(msg_box, source=source, channel=channel)
    user = _clean_text(user_box.get("userName"), 80)
    content = _clean_text(msg_box.get("content"), 300)
    if msg_type in (CHAT_MSG_TYPE, GIFT_COMMENT_MSG_TYPE) and content:
        return [
            _chat_event(
                user,
                content,
                msg_id=message_id(message),
                user_id=str(user_box.get("userId") or ""),
                source=source,
                channel=channel,
            )
        ]
    if msg_type == USER_ACTION_MSG_TYPE:
        return _user_action_events(
            message,
            msg_box,
            user_box,
            source=source,
            channel=channel,
        )
    if msg_type in (GIFT_MSG_TYPE, FREE_GIFT_MSG_TYPE):
        return [
            _gift_event(
                message,
                msg_box,
                user_box,
                msg_type=msg_type,
                source=source,
                channel=channel,
            )
        ]
    if msg_type == LIKE_MSG_TYPE:
        return _like_events(
            message,
            msg_box,
            user_box,
            msg_type=msg_type,
            source=source,
            channel=channel,
            state=state,
        )
    if msg_type == USER_FOLLOW_MSG_TYPE:
        return [
            _social_event(
                message,
                user_box,
                "关注了主播",
                source=source,
                channel=channel,
                extra={"msgType": msg_type},
            )
        ]
    if msg_type == USER_SHARE_MSG_TYPE:
        return [
            _social_event(
                message,
                user_box,
                "分享了直播间",
                source=source,
                channel=channel,
                extra={"msgType": msg_type},
            )
        ]
    if msg_type in MEMBER_MSG_TYPES and user:
        return [
            LiveEvent(
                kind=ev.MEMBER,
                user=user,
                user_id=str(user_box.get("userId") or ""),
                content="进入直播间",
                source=source,
                raw={
                    "text": f"{user}进入直播间",
                    "platform": source,
                    "channel": channel,
                    "msgId": message_id(message),
                    "userId": str(user_box.get("userId") or ""),
                },
            )
        ]
    return []


def pike_message_to_event(
    message: dict[str, Any],
    *,
    source: str = "meituan",
    channel: str = "pike",
) -> LiveEvent | None:
    """兼容旧调用：只取第一条事件（新代码用 pike_message_to_events）。"""
    events = pike_message_to_events(message, source=source, channel=channel)
    return events[0] if events else None
