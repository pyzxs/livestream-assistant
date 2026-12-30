# -*- coding: UTF-8 -*-
"""京东网页采集源：直播聊天 WebSocket（JSON 信封）+ DOM 兜底。

京东直播（lives.jd.com/#/<liveId>）页面的消息走 JSON 文本帧，外层信封形如：

    {"type": "chat_group_message", "body": {...}, "datetime": ..., "from": {"app": "jd.live"}}

按 type / body.type 区分消息（body 可能是 dict，也可能是 JSON 字符串）：
  - get_statistics_result       body.current_viewer / pv / thumbs_up_num / message_num
  - chat_group_message + thumbs_up           点赞（thumbs_up_num）
  - chat_group_message + join_live_broadcast_summary  进场（nickName，content 常是 "xx来了"）
  - chat_group_message + chat / comment / message ... 弹幕（content + nickName）
  - 带 gift / present 字样的礼物消息（取得到礼物名才播报，取不到跳过）

WS_URL_HINTS 放宽到 jd.com / chat_group / jd.live；DOM 选择器只作兜底。
"""
from __future__ import annotations

import json
from collections import deque
from typing import Any

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import ws_capture
from src.utils.sources.web_base import WebLiveSource

LIVE_HOST = "https://lives.jd.com"
SEEN_IDS = 600
MAX_EVENTS_PER_FRAME = 30

_CHAT_TYPES = ("chat", "comment", "message", "chat_message", "chatmsg", "danmu")
_JOIN_TYPES = ("join", "join_live", "join_live_broadcast", "join_live_broadcast_summary", "enter")
_LIKE_TYPES = ("thumbs_up", "like", "praise", "praise_message")
_GIFT_TYPES = ("gift", "present", "send_gift", "gift_message")
_FOLLOW_TYPES = ("follow", "anchor_follow", "fans", "fansclub")
_SKIP_TYPES = (
    "cart",
    "refresh",
    "popup",
    "anchor_new",
    "product",
    "order",
    "notice",
    "system",
    "control",
    "room_info",
)


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())[:300]


def _int(value: Any) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def _first(obj: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = obj.get(key)
        if value not in (None, "", 0, "0"):
            return value
    return None


def _typed(value: Any) -> str:
    return str(value or "").strip().lower()


def _nick_of(body: dict[str, Any]) -> str:
    nick = _first(
        body,
        (
            "nickName",
            "nickname",
            "nick_name",
            "userName",
            "user_name",
            "userNick",
            "pin",
            "userPin",
        ),
    )
    if nick:
        return _clean(nick)
    user = body.get("user")
    if isinstance(user, dict):
        return _clean(
            _first(user, ("nickName", "nickname", "nick_name", "userName", "user_name", "pin"))
        )
    return ""


def _content_of(body: dict[str, Any]) -> str:
    return _clean(
        _first(body, ("content", "text", "msg", "message", "comment", "chatContent", "chat_content"))
    )


def jd_url(link: str = "", room: str = "") -> str:
    """直播间链接优先；只填了数字场次时拼 https://lives.jd.com/#/<liveId>。"""
    link = str(link or "").strip()
    if link:
        return link
    key = str(room or "").strip()
    if not key:
        return ""
    if key.startswith(("http://", "https://")):
        return key
    if key.startswith("//"):
        return "https:" + key
    if "/" in key:
        first = key.split("/", 1)[0]
        if "." in first:
            return "https://" + key.lstrip("/")
    return f"{LIVE_HOST}/#/{key.lstrip('#/')}"


class JdSource(WebLiveSource):
    """京东（网页采集）。"""

    name = "jd"
    label = "京东（网页采集）"
    CONF_KEY = "jd"
    DEFAULT_INTERVAL = 1.0

    WS_CAPTURE = True
    WS_URL_HINTS = ("jd.com", "chat_group", "jd.live", "lives.jd")

    CHAT_SELECTORS = [
        '[class*="chat-item"]',
        '[class*="chatItem"]',
        '[class*="message-item"]',
        '[class*="comment-item"]',
        '[class*="chat-list"] [class*="item"]',
    ]

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._jd_ids: deque[str] = deque(maxlen=SEEN_IDS)
        self._jd_id_set: set[str] = set()

    def room_url(self) -> str:
        conf = self.conf
        return jd_url(
            getattr(conf, "live_url", ""),
            getattr(conf, "live_room_id", ""),
        )

    def cookie_domain(self) -> str:
        return ".jd.com"

    def _remember(self, key: str) -> bool:
        if not key:
            return True
        if key in self._jd_id_set:
            return False
        if len(self._jd_ids) >= self._jd_ids.maxlen:
            self._jd_id_set.discard(self._jd_ids.popleft())
        self._jd_ids.append(key)
        self._jd_id_set.add(key)
        return True

    def parse_ws_frame(self, frame: dict[str, Any]) -> list[LiveEvent]:
        if frame.get("dir") == "out":
            return []
        kind, payload = ws_capture.decode_frame(frame)
        if kind == "bytes":
            try:
                payload = json.loads(bytes(payload).decode("utf-8", "ignore"))
            except (TypeError, ValueError):
                return []
            kind = "json"
        if kind != "json":
            return []
        items = payload if isinstance(payload, list) else [payload]
        events: list[LiveEvent] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            events.extend(self._events_of(item))
            if len(events) >= MAX_EVENTS_PER_FRAME:
                break
        return events[:MAX_EVENTS_PER_FRAME]

    def _body_of(self, item: dict[str, Any]) -> dict[str, Any]:
        body = item.get("body")
        if body is None:
            body = item.get("data")
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except (TypeError, ValueError):
                body = {}
        if isinstance(body, dict):
            return body
        return item if not item.get("type") else {}

    def _events_of(self, item: dict[str, Any]) -> list[LiveEvent]:
        msg_type = _typed(item.get("type"))
        body = self._body_of(item)
        if not body:
            return []
        btype = _typed(body.get("type"))
        base = {"platform": self.name, "channel": "ws"}
        kind = btype or msg_type

        # 统计帧：在线人数
        if msg_type == "get_statistics_result" or "current_viewer" in body or "currentViewer" in body:
            count = _int(
                _first(
                    body,
                    ("current_viewer", "currentViewer", "online", "onlineNum", "total_viwer", "total_viewer"),
                )
            )
            if count > 0:
                return [
                    LiveEvent(
                        kind=ev.ONLINE_STATS,
                        user="",
                        content=str(count),
                        source=self.name,
                        raw={
                            **base,
                            "text": f"{count} 人观看",
                            "online": count,
                        },
                    )
                ]
            return []

        nick = _nick_of(body) or "观众"
        content = _content_of(body)
        mid = str(
            _first(body, ("msgId", "msg_id", "messageId", "message_id", "id", "chatId"))
            or item.get("msgId")
            or ""
        ).strip()
        user_id = _clean(_first(body, ("userId", "user_id", "pin", "uid")))

        if any(token in kind for token in _SKIP_TYPES):
            return []

        # 只认 join 类消息；普通弹幕里的「我来了」不能当进场（会吞掉正常聊天）
        is_join = any(token in kind for token in _JOIN_TYPES) or (
            not btype
            and "chat" not in msg_type
            and (content.endswith("来了") or content.endswith("进入了直播间"))
        )
        if is_join:
            if not self._remember(mid or f"join|{user_id or nick}"):
                return []
            return [
                LiveEvent(
                    kind=ev.MEMBER,
                    user=nick,
                    user_id=user_id,
                    source=self.name,
                    raw={**base, "text": f"{nick} 进入直播间", "msgId": mid},
                )
            ]

        if any(token in kind for token in _LIKE_TYPES) or ("thumbs_up_num" in body and not content):
            count = max(_int(body.get("thumbs_up_num") or body.get("count")) or 1, 1)
            if not self._remember(mid or f"like|{user_id or nick}|{item.get('datetime') or ''}"):
                return []
            return [
                LiveEvent(
                    kind=ev.LIKE,
                    user=nick,
                    user_id=user_id,
                    like_count=1,
                    source=self.name,
                    raw={
                        **base,
                        "text": f"{nick} 为主播点赞",
                        "msgId": mid,
                        "likeTotal": count,
                    },
                )
            ]

        if any(token in kind for token in _GIFT_TYPES) or "gift" in msg_type:
            gift_name = _clean(
                _first(
                    body,
                    ("giftName", "gift_name", "giftTitle", "gift_title", "presentName", "name", "skuName"),
                )
            )
            if not gift_name:
                return []
            count = max(
                _int(_first(body, ("giftCount", "gift_count", "num", "count"))) or 1,
                1,
            )
            if not self._remember(mid or f"gift|{user_id or nick}|{gift_name}|{count}"):
                return []
            return [
                LiveEvent(
                    kind=ev.GIFT,
                    user=nick,
                    user_id=user_id,
                    gift_name=gift_name,
                    gift_count=count,
                    source=self.name,
                    raw={
                        **base,
                        "text": f"{nick} 送出了 {gift_name} ×{count}",
                        "name": gift_name,
                        "count": count,
                        "total": count,
                        "msgId": mid,
                    },
                )
            ]

        if any(token in kind for token in _FOLLOW_TYPES):
            if not self._remember(mid or f"follow|{user_id or nick}"):
                return []
            return [
                LiveEvent(
                    kind=ev.SOCIAL,
                    user=nick,
                    user_id=user_id,
                    content="follow",
                    source=self.name,
                    raw={
                        **base,
                        "text": f"{nick} 关注了主播",
                        "action": "follow",
                        "msgId": mid,
                    },
                )
            ]

        if not content:
            return []
        if not (any(token in kind for token in _CHAT_TYPES) or kind in ("", msg_type) or "chat" in msg_type):
            return []
        if not self._remember(mid or f"{nick}|{content}"):
            return []
        return [
            LiveEvent(
                kind=ev.CHAT,
                user=nick,
                user_id=user_id,
                content=content,
                source=self.name,
                raw={
                    **base,
                    "text": f"{nick}：{content}",
                    "msgId": mid,
                },
            )
        ]
