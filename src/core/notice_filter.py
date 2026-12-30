# -*- coding: UTF-8 -*-
"""直播间系统提示过滤。

平台的「安全提示 / 直播间公告」经常伪装成一条普通聊天（抖音最常见：观众栏显示
「观众」、内容是一大段《欢迎来到直播间！抖音严禁未成年人直播或礼物消费……》）。
这类消息照原样往下走会同时做两件错事：**占一行实时消息流**，并且**触发 AI 回复**
（真机上就回过「感谢提醒，我们会遵守平台规则…」，对着系统提示念一遍很傻）。

所以过滤放在唯一的漏斗 core/runtime.py 的 on_event() 里：所有源（协议直连 / 网页 DOM /
Hook / 外部推送 / 演示数据）都经过它，一行改动覆盖全部平台。

判定规则（宁可漏、不可错杀真弹幕）：
- 发送者是「系统 / 系统消息 / 直播间公告 / 官方公告」这种身份 → 直接判系统；
- 命中 2 个以上特征词（见 SYSTEM_HINTS）→ 判系统；
- 命中 1 个特征词且正文 ≥ 60 字 → 判系统（真弹幕很少一口气说 60 字还带这些词）；
- 其它一律当正常弹幕放过去。
"""
from __future__ import annotations

import re

# 各平台安全提示 / 公告的常见措辞。多写几个是为了「命中 2 个」这条规则站得住：
# 单个词（如「理性消费」）单独出现不足以判定系统消息。
SYSTEM_HINTS: tuple[str, ...] = (
    "欢迎来到直播间",
    "抖音严禁",
    "严禁未成年人",
    "严禁违法违规",
    "低俗色情",
    "吸烟酗酒",
    "人身伤害",
    "理性消费",
    "诱导消费",
    "私下交易",
    "人身财产损失",
    "谨防网络诈骗",
    "直播间公告",
    "平台规则",
    "本直播间禁止",
    "请勿相信",
    "官方提醒",
)

# 平台把系统消息的发送者写成这些名字时直接判系统（视频号中控台的徽标另走 SKIP_BADGES）
SYSTEM_USERS: tuple[str, ...] = (
    "系统",
    "系统消息",
    "系统提示",
    "系统通知",
    "直播间公告",
    "官方公告",
    "官方提醒",
    "通知",
    "公告",
)

# 命中 1 个特征词时，还要正文够长才判系统
LONG_NOTICE_CHARS = 60
# 单个特征词命中要几个才算系统消息
HITS_TO_DROP = 2

_WHITESPACE = re.compile(r"\s+")


def _clean(value: str) -> str:
    return _WHITESPACE.sub(" ", str(value or "")).strip()


def is_system_notice(text: str, user: str = "") -> bool:
    """这条内容是不是平台塞进来的系统提示 / 公告。"""
    body = _clean(text)
    if not body:
        return False
    if _clean(user) in SYSTEM_USERS:
        return True
    hits = sum(1 for hint in SYSTEM_HINTS if hint in body)
    if hits >= HITS_TO_DROP:
        return True
    if hits >= 1 and len(body) >= LONG_NOTICE_CHARS:
        return True
    return False


def drop_reason(text: str, user: str = "") -> str:
    """给日志用的一句话（判不判系统都给原因，排查线上为什么少了一条消息）。"""
    body = _clean(text)
    if not body:
        return "空正文"
    name = _clean(user)
    if name in SYSTEM_USERS:
        return f"发送者是系统身份「{name}」"
    hits = [hint for hint in SYSTEM_HINTS if hint in body]
    if len(hits) >= HITS_TO_DROP:
        return "命中系统提示特征词：" + "、".join(hits[:4])
    if hits and len(body) >= LONG_NOTICE_CHARS:
        return f"长文本（{len(body)} 字）命中「{hits[0]}」"
    return ""
