# -*- coding: UTF-8 -*-
"""任务引擎的共享常量与纯函数辅助。"""
from __future__ import annotations

from typing import Any

from src.core.events import CHAT, EMOJI, FANSCLUB, GIFT, LIKE, MEMBER, ONLINE_STATS, ROOM_STATS, SOCIAL

# 同时进行的 AI 请求数上限。模型一次往返 1~3 秒，串行等着就等于把弹幕处理速度
# 锁死在「一条 / 一次往返」；两条并行足够把热门直播间的消息接住，又不至于把
# 云端接口打到限流（超出的弹幕直接跳过，不排队等模型）。
AI_CONCURRENCY = 2
# 多模型轮询时放宽到这条上限：请求分散到不同服务商，才拿得到「同时问几家」的提速
MAX_AI_CONCURRENCY = 4

# 「连续动作」判定窗口（秒）：同一观众在这个时间内又一次命中同一个关键词，就算在连刷，
# 改用规则里的连续动作（冷却照旧生效，所以不会因为他刷得快就把队列灌满）
KEYWORD_COMBO_WINDOW = 30.0

# 事件类型 → config.message_filters 里的开关字段；界面「实时消息流」的勾选框就是它们
FILTER_KEYS = {
    CHAT: "chat",
    GIFT: "gift",
    LIKE: "like",
    SOCIAL: "social",
    MEMBER: "member",
    FANSCLUB: "fansclub",
    ROOM_STATS: "room_stats",
    ONLINE_STATS: "online_stats",
    EMOJI: "emoji",
}


def _as_int(value: Any) -> int:
    """把 "1234" / "1.2万" / 1234 这类在线人数文案转成整数。"""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip().replace(",", "").replace("，", "")
    if not text:
        return 0
    if text.endswith("万"):
        try:
            return int(float(text[:-1]) * 10000)
        except ValueError:
            return 0
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else 0


def _rule_match(rule, text: str) -> bool:
    keyword = str(getattr(rule, "keyword", "") or "").strip()
    if not keyword:
        return False
    mode = getattr(rule, "mode_key", lambda: "contains")()
    if mode == "exact":
        return text.strip() == keyword
    if mode == "regex":
        try:
            import re
            return re.search(keyword, text) is not None
        except re.error:
            return False
    return keyword.lower() in text.lower()
