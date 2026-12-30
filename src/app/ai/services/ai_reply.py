# -*- coding: UTF-8 -*-
"""大模型客户端：统一走 OpenAI 兼容协议（DeepSeek / 豆包 / 硅基流动系 / OpenAI）。"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import deque
from typing import Any

import httpx
from loguru import logger

from src.config import AppConfig, ModelConfig
from src.core import warmup

# 表情符号：口播念不出来，还会被 TTS 读成乱码，统一剥掉
_EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002600-\U000027BF"
    "\U00002B00-\U00002BFF"
    "\U00002190-\U000021FF"
    "\uFE0F\u200D\u20E3"
    "]+"
)

# 这些状态码重试也没用（鉴权/参数错），直接失败，省得用户白等两轮
_NO_RETRY_STATUS = {400, 401, 403, 404, 422}

# 平台侧判死的模型（下线 / 禁用 / 不存在）重试多少次都一样：同一条通道先冷 5 分钟，
# 否则每次请求都先撞一遍 403，日志里全是「Model disabled」（2026-11 用户反馈）
MODEL_DEAD_COOLDOWN = 300.0
# 平台提示里的「这个模型不能用」：命中就当通道已死，别当网络抖动重试
_DEAD_HINTS = (
    "model disabled", "model_disabled", "model not found", "model_not_found",
    "does not exist", "invalid model", "no such model", "deprecated",
    "模型不存在", "模型已禁用", "模型下线",
)
_HTTP_STATUS = re.compile(r"HTTP (\d{3})")

# 一次调用最多试几条模型通道：全挂时不至于把 4 条的超时叠成几分钟
MAX_POOL_FAILOVER = 4
# 一次回复的总预算（秒）：池子里每条通道各自有 timeout（默认 30 秒）× 两次重试，
# 换一轮 4 条就是 240 秒——弹幕等的是一句话，两分钟后念出来的还是「这条问题」，
# 观众早走了、界面也一直挂着「AI 思考中」。所以整轮换通道共用这一个预算，
# 用完就认输报错，让上一条播报 / 兜底文案先顶上。
POOL_TOTAL_BUDGET = 45.0
MODEL_CHANNEL_WAIT_TIMEOUT = 60.0  # 等空闲模型通道的上限：宁可报错，别让界面以为卡死

# 各家「关掉思考」的入参不一样，发错字段会被 400 拒掉，所以只对认识的服务商下发；
# deepseek / chatgpt 这类没有通用开关的，只靠提示词 + 丢弃 reasoning_content 兜底，
# 请求里绝不塞未知字段（宁可慢一点，也不能整个调用失败）。
_THINKING_OFF_PARAMS: dict[str, dict[str, Any]] = {
    # 火山方舟 / 豆包：seed 系列
    "doubao": {"thinking": {"type": "disabled"}},
    # 硅基流动 / 阿里兼容模式 / vLLM 系（Qwen3 一类）
    "guijiliudong": {"enable_thinking": False},
}


class AIError(RuntimeError):
    pass


def _describe(exc: BaseException) -> str:
    """httpx 的连接错误 str() 常常是空的，界面不能显示「大模型调用失败：」这种没头没尾的提示。"""
    text = str(exc).strip()
    if isinstance(exc, httpx.TimeoutException):
        return f"请求超时（{text or type(exc).__name__}）"
    if isinstance(exc, httpx.ConnectError):
        return f"无法连接模型服务，请检查 Base URL / 网络（{text or '连接被拒绝'}）"
    if isinstance(exc, httpx.HTTPError):
        return f"网络错误（{text or type(exc).__name__}）"
    return text or type(exc).__name__


# 粘贴 API Key 时经常带进来的壳：整段带引号、前面顺手带上 Authorization: Bearer、
# 夹了换行 / 零宽字符。这些上游一律回 401（"Please carry the API secret key..."），
# 光看报错根本看不出是复制带进来的脏字符，所以进门前先洗干净。
_KEY_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"
_KEY_SHELL = re.compile(r"^\s*(?:authorization\s*:\s*)?(?:bearer\s+)?", re.I)
_KEY_QUOTES = "\"'\u201c\u201d\u2018\u2019\u3000`"


def clean_api_key(raw: Any) -> str:
    """洗掉 Key 外面那层复制带进来的壳；只清白壳，不动 Key 本身。"""
    text = "".join(ch for ch in str(raw or "")
                   if ch not in _KEY_ZERO_WIDTH and ch not in "\r\n\t").strip()
    for _ in range(3):  # 壳可能套了几层（"Bearer sk-…" 外面还带引号）
        before = text
        text = _KEY_SHELL.sub("", text).strip().strip(_KEY_QUOTES).strip()
        if text == before:
            break
    return text


# 句末标点 / 句中停顿：压缩超长回复时优先在这些位置收口，别把一句话从中间剪断。
# 两者分开：句号类收口后带上标点（读起来是一整句）；逗号类只留前半句（读起来是一小句）。
_SENTENCE_END = re.compile(r"[。！？!?…；;]")
_CLAUSE_END = re.compile(r"[，,、：:]")
_BOUNDARY = re.compile(r"[。！？!?…；;，,、：:]")
# 收口点比上限晚多少字还算「可以接受」：宁可多念三四个字，也别把半句话交出去
_OVERRUN = 4


def fit_length(text: str, limit: int) -> str:
    """把回复压到字数上限内：先按句号收口，再按逗号收口，实在没有标点才按字数硬截。

    提示词里写了「最多 N 个字」，但模型经常写到两倍长；一句 120 字的回复要念二十
    多秒，热门直播间里等于把播报队列彻底堵死。所以在代码里兜底，不只靠提示词。

    2026-12 用户报障：上限设 10，回复却变成「陪你们唠嗑的，闲着也」这种半句话。
    以前只认句号，逗号在（或快到）上限时一律硬截；现在逗号 / 顿号 / 冒号也算收口点，
    「陪你们唠嗑的，闲着也是闲着」会压成完整的「陪你们唠嗑的」，不再剪在半句上。
    上限内实在找不到够晚的收口点时，往后多看几个字（_OVERRUN）也要把这一小句收完整；
    连标点都没有才按字数硬截。
    limit <= 0 表示不限制（测试 / 特殊场景）。
    """
    try:
        limit = int(limit or 0)
    except (TypeError, ValueError):
        return text
    if limit <= 0 or len(text) <= limit:
        return text
    floor = max(4, limit // 2)
    head = text[:limit]
    # 句号 / 问号 / 感叹号：收口并保留标点
    ends = list(_SENTENCE_END.finditer(head))
    if ends and ends[-1].end() >= floor:
        return head[: ends[-1].end()].strip()
    # 逗号 / 顿号 / 冒号：只保留逗号前面那一小句（去掉尾随标点）
    clauses = list(_CLAUSE_END.finditer(head))
    if clauses and clauses[-1].start() >= floor:
        return head[: clauses[-1].start()].rstrip("，,、：: ").strip()
    # 上限里没有「够晚」的收口点（典型是「好的。今天这款……」这种短开场 + 长半句）：
    # 往后最多看 _OVERRUN 个字，找到第一个标点就把这一小句收完整。
    budget = limit + _OVERRUN
    for match in _BOUNDARY.finditer(text):
        if match.start() < limit:
            continue
        if match.start() > budget:
            break
        if match.group() in "，,、：:":
            return text[: match.start()].rstrip("，,、：: ").strip()
        return text[: match.end()].strip()
    # 一整句都没有标点：只能按字数硬截
    return head.rstrip("，,、；;：: ").strip()


def _clean_reply(text: str) -> str:
    """去掉模型偶尔带出的前后缀、引号、编号、表情与思考过程。"""
    text = (text or "").strip()
    text = _EMOJI.sub("", text)
    text = re.sub(r"^\s*(回答|回复|答)[:：]\s*", "", text)
    text = re.sub(r"^\s*(\d+[.、)]|[-*•])\s*", "", text)
    text = text.strip("\"'“”‘’ ")
    text = re.sub(r"\s*\n+\s*", " ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()
