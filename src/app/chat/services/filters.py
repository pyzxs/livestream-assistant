# -*- coding: UTF-8 -*-
"""内容/用户名过滤规则：支持通配符与 re: 正则，语法与同类直播助手一致。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache


@dataclass
class Rule:
    raw: str
    kind: str            # glob | regex
    pattern: str
    compiled: re.Pattern[str] | None = None

    def match(self, text: str) -> bool:
        # 通配符按“包含”语义匹配：* 任意多字符、? 单字符，未写 * 时等价于子串匹配。
        # 两种规则都在解析时编好正则（见 parse_rules），匹配阶段不再 re.escape / re.search 现场拼。
        return bool(self.compiled and self.compiled.search(text))


@lru_cache(maxsize=128)
def _parse_rules_cached(raw: str) -> tuple[Rule, ...]:
    """按规则原文缓存解析结果。

    每条弹幕都要过一遍内容/用户名过滤，而规则文本只在主播改设置时才变。以前每次
    调用都重新 splitlines + re.compile（`re` 自己的缓存也在 churn），高峰期是纯浪费。
    """
    rules: list[Rule] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("re:"):
            pattern = line[3:].strip()
            try:
                rules.append(Rule(line, "regex", pattern, re.compile(pattern)))
            except re.error:
                continue
        else:
            core = re.escape(line).replace(r"\*", ".*").replace(r"\?", ".")
            try:
                compiled = re.compile(core)
            except re.error:      # 理论上 re.escape 之后不会失败，兜底成「永不匹配」
                compiled = None
            rules.append(Rule(line, "glob", line, compiled))
    return tuple(rules)


def parse_rules(raw: str | None) -> list[Rule]:
    """解析过滤规则（结果按原文缓存，返回的是副本，调用方可随意读写列表）。"""
    return list(_parse_rules_cached(raw or ""))


def matches_any(rules: list[Rule], text: str) -> Rule | None:
    for rule in rules:
        if rule.match(text):
            return rule
    return None


def should_skip_content(cfg_rules: str, enabled: bool, text: str) -> Rule | None:
    if not enabled or not text:
        return None
    return matches_any(parse_rules(cfg_rules), text.strip())


def should_skip_user(cfg_rules: str, enabled: bool, user: str) -> Rule | None:
    if not enabled or not user:
        return None
    return matches_any(parse_rules(cfg_rules), user.strip())


def outbound_filter_reason(cfg_rules: str, enabled: bool, text: str) -> Rule | None:
    """出站（AI 生成的回复）过滤：命中规则就不播报，避免模型自己输出导流/联系方式。"""
    if not enabled or not text:
        return None
    return matches_any(parse_rules(cfg_rules), text.strip())


def filters_enabled(ai_reply: object) -> bool:
    """界面「过滤规则」的总开关。老配置 / 测试里的鸭子对象没有这个字段时按开着处理。"""
    return bool(getattr(ai_reply, "filter_enabled", True))


def check_output(ai_reply: object, text: str) -> Rule | None:
    """AI 回复的出厂安全检查：命中 output_filter_rules 返回命中的规则。"""
    if not filters_enabled(ai_reply):
        return None
    return outbound_filter_reason(
        str(getattr(ai_reply, "output_filter_rules", "") or ""),
        bool(getattr(ai_reply, "output_filter_enabled", False)),
        str(text or ""),
    )


def event_filter_reason(ai_reply: object, kind: str, content: object, user: object) -> str:
    """实时消息流和回复共用的过滤判定：命中返回 content / user，否则空串。

    只拦聊天弹幕（回复侧的内容 / 用户名过滤本来也只作用于 CHAT）；实时消息流
    在 runtime.on_event() 下发前用它决定「这条不显示」，任务引擎再用同一份规则
    决定「这条不回复」。规则文本有 LRU 缓存，重复调用不重新编译正则。
    """
    if str(kind or "") != "chat":
        return ""
    # 总开关关掉时一整类过滤都不判：消息照常显示，也照常回复。
    if not filters_enabled(ai_reply):
        return ""
    text = str(content or "").strip()
    if not text:
        return ""
    if should_skip_content(
        str(getattr(ai_reply, "content_filter_rules", "") or ""),
        bool(getattr(ai_reply, "content_filter_enabled", False)),
        text,
    ):
        return "content"
    if should_skip_user(
        str(getattr(ai_reply, "username_filter_rules", "") or ""),
        bool(getattr(ai_reply, "username_filter_enabled", False)),
        str(user or "").strip(),
    ):
        return "user"
    return ""


# 平台把表情发成 "[名字]" 的文本：抖音的 [打call] / [微笑] / [捂脸] 都长这样。
# 里面是中文字，所以 "纯符号" 那条正则（[\d\W_]+）盖不住它，得单独剥。
EMOTE_RE = re.compile(r"\[[^\[\]]{1,20}\]")
# 剥掉表情之后，剩下的「没有可接内容」的字符：数字、下划线、标点、emoji、空白
# （re.UNICODE 下 \w 含中文，所以中文会留下来 —— 那才是这条弹幕的真内容）
_NO_CONTENT_RE = re.compile(r"[\s\d\W_]+")


def strip_emotes(text: str) -> str:
    """去掉 [微笑] 这类括号表情，留着真正的文字（"主播好[微笑]" → "主播好"）。"""
    return EMOTE_RE.sub("", str(text or ""))


def is_content_free(text: str) -> bool:
    """整条弹幕是不是「没有可接的内容」：只剩括号表情、数字、符号、空白。

    "[打call][打call][打call]" / "666" / "。。。" / "😂😂" / "666[打call]" → True；
    "[微笑]主播好" / "666主播好" / "在吗" → False（有真话要接）。
    """
    return not _NO_CONTENT_RE.sub("", strip_emotes(text))
