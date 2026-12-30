# -*- coding: UTF-8 -*-
"""配置分组：把 AppConfig 的顶层字段按业务域拆开存。

2026-12 用户要求：别再让整份配置挤在 config 表的一条记录里、也别再只写一个
data/config.json —— **库里一段一行、磁盘上一段一个文件**，改哪一块只动哪一块。

分组只决定「存在哪里」，不改变任何调用方：读的时候 merge_groups() 把各段合并
回一份完整的 AppConfig，写的时候 split_groups() 再拆开。

约定（新增顶层字段必须遵守）：
* 在 CONFIG_GROUPS 里登记字段所属的业务域；漏登记的字段会被放进 extra 段，
  不会丢，但也就没有业务域可言了。AppConfig 的字段集合应与这里的登记一一对应。
* 段名同时是数据库里的 config.section 和磁盘上的 data/config/<段名>.json，
  一旦发布就不能随便改名（改名的代价是用户本地数据要再迁一次）。
"""
from __future__ import annotations

from typing import Any

# 业务域 → 该域包含的 AppConfig 顶层字段（顺序即合并/落盘的顺序）。
CONFIG_GROUPS: dict[str, tuple[str, ...]] = {
    # 基本设置：房间号、界面偏好、消息过滤、启动行为、服务端口、备份记录
    "general": (
        "live_room_id",
        "ui_settings",
        "message_filters",
        "startup",
        "server",
        "backup",
    ),
    # AI 模型与回复策略
    "ai": ("ai", "ai_reply"),
    # 语音合成（音色 / 服务商 / 通道）
    "tts": ("tts",),
    # 播报音量、麦克风闪避、播放设备
    "audio": ("audio",),
    # 播报节奏、话术循环、实时话术、模板文案、关键词回复
    "broadcast": (
        "broadcast",
        "script",
        "realtime_script",
        "templates",
        "keyword_rules",
        "keyword_options",
        "keyword_user_cooldown",
    ),
    # 礼物管理（动作规则 / 总开关 / 未匹配动作）
    "gifts": ("gift_rules", "gift_options", "gift_unmatched"),
    # 直播源（各平台连接参数、Cookie、监听方式）
    "sources": ("sources", "douyin", "meituan"),
    # 数字人 + 视频画音同步
    "video": ("video_sync", "digital_human"),
    # 本场商品
    "commerce": ("commerce",),
}

# 没登记过的顶层字段落到这一段，保证「读进来什么、写回去还是什么」。
EXTRA_GROUP = "extra"

# 字段 → 业务域（写配置时按它分桶）
FIELD_GROUP: dict[str, str] = {
    field: name for name, fields in CONFIG_GROUPS.items() for field in fields
}


def split_groups(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把一份完整配置拆成 {业务域: {顶层字段: 值}}；空段不出现。"""
    groups: dict[str, dict[str, Any]] = {name: {} for name in CONFIG_GROUPS}
    extra: dict[str, Any] = {}
    for key, value in (data or {}).items():
        name = FIELD_GROUP.get(key)
        if name is None:
            extra[key] = value
        else:
            groups[name][key] = value
    out = {name: part for name, part in groups.items() if part}
    if extra:
        out[EXTRA_GROUP] = extra
    return out


def merge_groups(sections: dict[str, Any]) -> dict[str, Any]:
    """把各段合并回一份完整配置；未登记段里的字段也原样带上（不覆盖已登记字段）。"""
    out: dict[str, Any] = {}
    for name in CONFIG_GROUPS:
        part = sections.get(name)
        if isinstance(part, dict):
            out.update(part)
    for name, part in (sections or {}).items():
        if name in CONFIG_GROUPS or not isinstance(part, dict):
            continue
        for key, value in part.items():
            if key not in FIELD_GROUP:
                out.setdefault(key, value)
    return out