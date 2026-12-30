# -*- coding: UTF-8 -*-
"""淘宝直播网页采集源：中控台 JSONP 响应 + WebSocket / DOM 兜底。

淘宝直播的评论主通道不是页面 WebSocket，而是页面自己轮询的 JSONP：

    https://h5api.m.taobao.com/h5/mtop.taobao.iliad.comment.query.latest/...
    → mtopjsonp123({"data":{"commentList":[{content,userNick,commentId,...}]}})

参考 hotdogarea/chrome-taobao-live-crx（2025-02）：它正是代理这个 JSONP 的
回调函数来拿评论。这里用同一口径：Playwright/CDP 旁路响应文本，剥掉 JSONP
外壳后取 data.commentList / comments / result.commentList；WebSocket 与 DOM
只当兜底（不同版本/不同活动页仍可能用它们）。
"""
from __future__ import annotations

import json
import time
from collections import deque
from typing import Any

from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources.web_base import WebLiveSource

# 淘宝直播评论 JSONP 接口（URL 子串匹配；h5api.m.taobao.com 的路径也含这一段）
TAOBAO_COMMENT_API = "mtop.taobao.iliad.comment.query.latest"

# 单条评论最大长度 / 最近多少条 ID 用于去重
COMMENT_MAX = 300
SEEN_IDS = 500
# JSONP 主通道还没失效时，WS / DOM 兜底的心跳宽限（秒）。页面自己的评论接口
# 大约 1 秒一轮；超过这个时间收不到合法 commentList 就让兜底通道重新上报。
JSONP_FALLBACK_GRACE_SECONDS = 15.0


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())[:COMMENT_MAX]


def _strip_jsonp(text: str) -> str:
    """把 mtopjsonp1({...}) 剥成 {...}；本来就是 JSON 的原样返回。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if raw[0] in "{[":
        return raw
    start = raw.find("(")
    end = raw.rfind(")")
    if 0 <= start < end:
        return raw[start + 1:end].strip()
    return raw


def _find_comment_items(node: Any, depth: int = 0) -> list[Any] | None:
    """在 JSONP 响应里找评论数组（commentList / comments，允许外面包 data/result）。

    找不到返回 None；找到空数组返回 []——两者要分清：空数组也说明主通道还活着。
    """
    if depth > 6:
        return None
    if isinstance(node, dict):
        for key in ("commentList", "comments"):
            value = node.get(key)
            if isinstance(value, list):
                return value
        for value in node.values():
            found = _find_comment_items(value, depth + 1)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_comment_items(value, depth + 1)
            if found is not None:
                return found
    return None


class TaobaoSource(WebLiveSource):
    """淘宝直播（网页采集）。"""

    name = "taobao"
    label = "淘宝直播（网页采集）"
    CONF_KEY = "taobao"

    # 线路4（文本）：JSONP 评论接口是当前淘宝直播最可靠的弹幕通道
    NET_CAPTURE = True
    NET_URL_HINTS = (TAOBAO_COMMENT_API,)
    NET_TEXT_CAPTURE = True
    NET_TEXT_HINTS = (TAOBAO_COMMENT_API,)

    # 线路3：淘宝直播页仍可能保留评论 socket（不同活动页不一样），只当兜底
    WS_CAPTURE = True
    # 淘宝的 socket 地址都在直播域下（蒙牛/广电等子域也带 live），埋点 socket 不含
    WS_URL_HINTS = ("live",)

    # DOM 兜底：不同版本叫 danmu / comment-item / chat-item，都试一遍
    CHAT_SELECTORS = [
        '[class*="danmu"]',
        '[class*="comment-item"]',
        '[class*="chat-item"]',
        '[class*="message-item"]',
        '[class*="chat-container"] [class*="item"]',
        '[class*="comment"] [class*="content"]',
    ]

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._comment_ids: deque[str] = deque(maxlen=SEEN_IDS)
        self._comment_id_set: set[str] = set()
        self._taobao_baseline_done = False
        # 最近一次 JSONP 评论接口返回合法 commentList 的时间（monotonic）；主通道活着时
        # WS / DOM 只当兜底，不再把同一句弹幕往实时消息流里重复发。
        self._jsonp_last_at = 0.0
        self._ws_last_at = 0.0

    def room_url(self) -> str:
        """淘宝直播间地址，形如 https://live.taobao.com/live/<roomId>。"""
        conf = self.conf
        return (getattr(conf, "live_url", "") or "").strip()

    def cookie_domain(self) -> str:
        """登录 Cookie 注入到 taobao.com 父域，不能只钉在 tbzb.taobao.com。

        2026-12-16 现场：扫码登录已经成功（Cookie 2032 字符 / 39 条，含 unb / cookie2 /
        _tb_token_ / tracknick），采集页也注入了 39 条，但页面仍显示「亲，请登录」。
        原因是基类默认按直播页主机名把 Cookie 全写成 .tbzb.taobao.com；淘宝直播页请求的
        评论接口在 h5api.m.taobao.com，登录/用户信息还在别的 taobao.com 子域，这些请求
        拿不到 Cookie，就仍按游客处理，评论接口不会被请求。和 douyin_web / shipinhao
        注入到父域是同一类问题。
        """
        return ".taobao.com"

    def _remember_comment(self, key: str) -> bool:
        if not key:
            return True
        if key in self._comment_id_set:
            return False
        if len(self._comment_ids) >= self._comment_ids.maxlen:
            self._comment_id_set.discard(self._comment_ids.popleft())
        self._comment_ids.append(key)
        self._comment_id_set.add(key)
        return True

    def _jsonp_active(self) -> bool:
        return bool(self._jsonp_last_at) and (
            time.monotonic() - self._jsonp_last_at < JSONP_FALLBACK_GRACE_SECONDS)

    def _ws_active(self) -> bool:
        return bool(self._ws_last_at) and (
            time.monotonic() - self._ws_last_at < JSONP_FALLBACK_GRACE_SECONDS)

    async def emit(self, event) -> None:
        """结构化通道优先，DOM 兜底只在它们都沉默时才发聊天。

        通道优先级：JSONP 评论接口（主） > WS 泛抓（次） > DOM 选择器（最后）。
        淘宝的 DOM 里弹幕列表常被选择器整块命中，innerText 会把多条消息拼成一
        条「观众」聊天（或与真实昵称的那条重复）；只要 JSONP / WS 还在出聊天，
        就不让低优先级通道再上报。主通道的 commentId / nick|content 去重照旧在
        parse_net_text() 里；高优先级通道断了 15 秒后，低优先级自动恢复。
        """
        if event is not None and getattr(event, "kind", "") == ev.CHAT:
            raw = getattr(event, "raw", None) or {}
            channel = str(raw.get("channel") or "").strip().lower()
            if channel == "jsonp":
                # parse_net_text() 收到合法 commentList 时已经记过时间；这里再刷新一次
                self._jsonp_last_at = time.monotonic()
            elif channel == "ws":
                if self._jsonp_active():
                    self._deduped += 1
                    return
                self._ws_last_at = time.monotonic()
            elif self._jsonp_active() or self._ws_active():
                self._deduped += 1
                return
        await super().emit(event)

    def parse_net_text(self, url: str, text: str) -> list[LiveEvent]:
        """JSONP / JSON 响应 → 评论事件。首批只建基线，避免历史评论刷屏。"""
        raw = _strip_jsonp(text)
        if not raw:
            return []
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return []
        items = _find_comment_items(payload)
        if items is None:
            return []
        # 空 commentList 也算主通道活着：页面在轮询这个接口，只是这会儿没人说话。
        self._jsonp_last_at = time.monotonic()
        if not items:
            return []

        first = not self._taobao_baseline_done
        events: list[LiveEvent] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            content = _clean(
                item.get("content")
                or item.get("message")
                or item.get("commentContent")
            )
            if not content:
                continue
            nick = _clean(
                item.get("userNick")
                or item.get("tbNick")
                or item.get("publisherNick")
                or item.get("nick")
                or item.get("userName")
            ) or "观众"
            mid = str(
                item.get("commentId")
                or item.get("comment_id")
                or item.get("id")
                or ""
            ).strip()
            key = mid or f"{nick}|{content}"
            if not self._remember_comment(key):
                continue
            if first:
                continue
            events.append(
                LiveEvent(
                    kind=ev.CHAT,
                    user=nick,
                    content=content,
                    source=self.name,
                    raw={
                        "text": content,
                        "platform": self.name,
                        "channel": "jsonp",
                        "msgId": mid,
                    },
                )
            )

        if first:
            self._taobao_baseline_done = True
            logger.info(
                f"{self.label}已连上淘宝评论接口：首批 {len(items)} 条只做基线不朗读，"
                f"之后的新弹幕开始采集"
            )
        return events
