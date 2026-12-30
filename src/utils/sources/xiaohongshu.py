# -*- coding: UTF-8 -*-
"""小红书网页采集源：中控台/直播页弹幕 WebSocket（JSON 内嵌 base64）+ DOM 兜底。

小红书直播的弹幕推送（直播间页面和中控台共用）是文本 JSON 帧，弹幕正文被藏在
多层结构里的 base64 字段 d 中，解开后才是真正的 JSON，例如：

    {"b": {"d": {"b": [{"d": "<base64>"}]}}}

    base64 -> {"customData": "{\"type\":\"text\",\"desc\":\"内容\",\"profile\":
                {\"nickname\":\"昵称\",\"user_id\":\"xxx\"},\"commentId\":\"...\"}",
               "msgId": "...", "ts": ...}

目前能验证的只有 type=="text" 的弹幕；点赞/关注/进场/礼物按 type 里的关键字
宽松识别（取不到礼物名就不发 GIFT，避免念数字 ID）。直播间地址必须是完整链接
（蒲公英 pgy.xiaohongshu.com 或方舟 ark.xiaohongshu.com 的中控台地址，或直播页
地址），只填房间号拿不到推送通道，所以直接报错让主播补链接。

2026-12 现场：用全新临时 profile + 登录 Cookie 打开直播页会被风控跳到「安全验证」
（error_code=300015，浏览器运行环境异常），WebSocket 连上但一帧都不推。所以这里
复用「自动获取 Cookie」的登录浏览器配置目录（设备指纹 / RWP token 都在里面），
并且不再把配置里可能过期的 Cookie 注入覆盖浏览器里已刷新的登录态。
"""
from __future__ import annotations

import base64
import binascii
import json
import time
from collections import deque
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import BROWSER_PROFILE_DIR
from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import ws_capture
from src.utils.sources.web_base import WebLiveSource

SEEN_IDS = 600
# 页面打开多久还没收到任何 WebSocket 下行帧就给出结论（正常进房几秒内就会有进场/弹幕帧）
NO_FRAME_AFTER = 25.0
MAX_EVENTS_PER_FRAME = 30
MAX_FRAME_RECORDS = 40
MAX_DECODE_DEPTH = 8


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())[:300]


def _int(value: Any) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def _b64_json(value: str) -> Any:
    text = value.strip()
    if not text:
        return None
    padding = (-len(text)) % 4
    try:
        raw = base64.b64decode(text + "=" * padding, validate=False)
        return json.loads(raw.decode("utf-8", "ignore"))
    except (binascii.Error, ValueError, TypeError):
        return None


def decode_xhs_records(payload: Any) -> list[dict[str, Any]]:
    """从一帧 JSON 里把内嵌 base64 的弹幕记录解出来。"""
    records: list[dict[str, Any]] = []
    seen_b64: set[str] = set()

    def walk(node: Any, depth: int) -> None:
        if depth > MAX_DECODE_DEPTH or len(records) >= MAX_FRAME_RECORDS:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
                if len(records) >= MAX_FRAME_RECORDS:
                    return
            return
        if not isinstance(node, dict):
            return
        custom = node.get("customData")
        if isinstance(custom, str):
            try:
                parsed_custom = json.loads(custom)
            except (TypeError, ValueError):
                parsed_custom = None
            if isinstance(parsed_custom, dict):
                node = {**node, "customData": parsed_custom}
        if isinstance(node.get("customData"), dict):
            records.append(node)
            return
        for key, value in node.items():
            if key == "d" and isinstance(value, str) and len(value) >= 12:
                if value in seen_b64:
                    continue
                seen_b64.add(value)
                decoded = _b64_json(value)
                if decoded is not None:
                    walk(decoded, depth + 1)
                    if len(records) >= MAX_FRAME_RECORDS:
                        return
            else:
                walk(value, depth + 1)

    walk(payload, 0)
    return records


class XiaohongshuSource(WebLiveSource):
    """小红书（网页采集）。"""

    name = "xiaohongshu"
    label = "小红书（网页采集）"
    CONF_KEY = "xiaohongshu"
    DEFAULT_INTERVAL = 1.0

    WS_CAPTURE = True
    WS_URL_HINTS = ("apppush", "rwp", "xiaohongshu")

    CHAT_SELECTORS = [
        '[class*="comment-item"]',
        '[class*="message-item"]',
        '[class*="chat-item"]',
        '[class*="danmu"]',
        '[class*="comment-list"] [class*="item"]',
    ]

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._xhs_ids: deque[str] = deque(maxlen=SEEN_IDS)
        self._xhs_id_set: set[str] = set()
        self._quiet_error = False

    def browser_profile_dir(self) -> Path:
        """复用「自动获取 Cookie」那个登录浏览器配置目录。

        不能每次开全新 profile：小红书的风控会把「只有 Cookie、没有设备指纹/
        localStorage」的新浏览器判成环境异常（错误 300015），页面会跳安全验证页，
        WebSocket 连上了也一帧弹幕都不推。登录窗口用的就是这个目录，里面已经有
        设备标识、RWP token 等本地状态，所以网页采集直接用同一份。
        """
        return BROWSER_PROFILE_DIR / self.CONF_KEY

    def check_quiet(self) -> bool:
        """页面开了却没有任何 WS 下行帧：多半是被小红书风控拦到安全验证页了。"""
        if not self._connected or not self._opened_at or self._ws_frames:
            return False
        elapsed = time.monotonic() - self._opened_at
        if elapsed < NO_FRAME_AFTER:
            return False
        self._quiet_error = True
        self._connected = False
        self._error = (
            f"{self.label}页面已打开 {elapsed:.0f} 秒，仍未收到弹幕 WebSocket 帧。"
            "小红书现在会把新浏览器 / 自动化环境跳到「安全验证」（错误 300015）："
            "页面看着打开了，但弹幕一帧都不会推。请先点「自动获取Cookie」用弹出的浏览器登录"
            "小红书（采集会复用这个登录浏览器配置目录，登录后把窗口关掉再开始采集）；"
            "仍被拦时把「监听方式」改成可见浏览器，在窗口里完成安全验证。"
        )
        logger.warning(self._error)
        return True

    def room_url(self) -> str:
        """必须填完整链接（中控台或直播页）；只填号拿不到推送通道。"""
        conf = self.conf
        link = str(getattr(conf, "live_url", "") or "").strip()
        if link:
            return link
        room = str(getattr(conf, "live_room_id", "") or "").strip()
        if not room:
            return ""
        if room.startswith(("http://", "https://")):
            return room
        raise RuntimeError(
            "小红书直播必须填直播间链接（蒲公英/方舟中控台或直播页的完整地址，地址里带直播间 ID）："
            "请把完整链接粘进来，不能只填号"
        )

    def cookie_domain(self) -> str:
        return ".xiaohongshu.com"

    def _remember(self, key: str) -> bool:
        if not key:
            return True
        if key in self._xhs_id_set:
            return False
        if len(self._xhs_ids) >= self._xhs_ids.maxlen:
            self._xhs_id_set.discard(self._xhs_ids.popleft())
        self._xhs_ids.append(key)
        self._xhs_id_set.add(key)
        return True

    def parse_ws_frame(self, frame: dict[str, Any]) -> list[LiveEvent]:
        if frame.get("dir") == "out":
            return []
        if getattr(self, "_quiet_error", False):
            # 有帧了：清掉「安全验证」那条结论，界面恢复成已连接
            self._quiet_error = False
            self._error = ""
            self._connected = True
            logger.info(f"{self.label}弹幕通道已恢复")
        kind, payload = ws_capture.decode_frame(frame)
        if kind == "bytes":
            try:
                payload = json.loads(bytes(payload).decode("utf-8", "ignore"))
            except (TypeError, ValueError):
                return []
            kind = "json"
        if kind != "json":
            return []
        events: list[LiveEvent] = []
        for record in decode_xhs_records(payload):
            events.extend(self._events_of(record))
            if len(events) >= MAX_EVENTS_PER_FRAME:
                break
        return events[:MAX_EVENTS_PER_FRAME]

    def _events_of(self, record: dict[str, Any]) -> list[LiveEvent]:
        data = record.get("customData")
        if not isinstance(data, dict):
            return []
        profile = data.get("profile")
        if isinstance(profile, str):
            try:
                profile = json.loads(profile)
            except (TypeError, ValueError):
                profile = {}
        if not isinstance(profile, dict):
            profile = {}
        nick = _clean(
            profile.get("nickname")
            or profile.get("nickName")
            or profile.get("name")
            or data.get("nickname")
            or data.get("nickName")
        ) or "观众"
        user_id = _clean(profile.get("user_id") or profile.get("userId") or data.get("userId"))
        raw_type = _clean(data.get("type") or data.get("msgType")).lower()
        desc = _clean(
            data.get("desc")
            or data.get("content")
            or data.get("text")
            or data.get("message")
        )
        mid = str(
            record.get("msgId")
            or record.get("id")
            or data.get("commentId")
            or data.get("msgId")
            or data.get("id")
            or ""
        ).strip()
        base = {"platform": self.name, "channel": "ws", "msgId": mid}
        raw_type = raw_type or "text"

        if raw_type in ("text", "chat", "comment") or not data.get("type"):
            if not desc:
                return []
            if not self._remember(mid or f"{nick}|{desc}"):
                return []
            return [
                LiveEvent(
                    kind=ev.CHAT,
                    user=nick,
                    user_id=user_id,
                    content=desc,
                    source=self.name,
                    raw={**base, "text": f"{nick}：{desc}"},
                )
            ]
        if "like" in raw_type or "praise" in raw_type or "zan" in raw_type:
            if not self._remember(mid or f"like|{user_id or nick}"):
                return []
            return [
                LiveEvent(
                    kind=ev.LIKE,
                    user=nick,
                    user_id=user_id,
                    like_count=1,
                    source=self.name,
                    raw={**base, "text": f"{nick} 为主播点赞"},
                )
            ]
        if "follow" in raw_type or "subscribe" in raw_type:
            if not self._remember(mid or f"follow|{user_id or nick}"):
                return []
            return [
                LiveEvent(
                    kind=ev.SOCIAL,
                    user=nick,
                    user_id=user_id,
                    content="follow",
                    source=self.name,
                    raw={**base, "text": f"{nick} 关注了主播", "action": "follow"},
                )
            ]
        if "share" in raw_type:
            if not self._remember(mid or f"share|{user_id or nick}"):
                return []
            return [
                LiveEvent(
                    kind=ev.SOCIAL,
                    user=nick,
                    user_id=user_id,
                    content="share",
                    source=self.name,
                    raw={**base, "text": f"{nick} 分享了直播间", "action": "share"},
                )
            ]
        if "enter" in raw_type or "join" in raw_type:
            if not self._remember(mid or f"enter|{user_id or nick}"):
                return []
            return [
                LiveEvent(
                    kind=ev.MEMBER,
                    user=nick,
                    user_id=user_id,
                    source=self.name,
                    raw={**base, "text": f"{nick} 进入直播间"},
                )
            ]
        if "gift" in raw_type:
            gift_name = _clean(
                data.get("giftName")
                or data.get("gift_name")
                or data.get("presentName")
                or data.get("name")
            )
            if not gift_name:
                return []
            count = max(
                _int(data.get("giftCount") or data.get("gift_count") or data.get("count")) or 1,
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
                    },
                )
            ]
        return []
