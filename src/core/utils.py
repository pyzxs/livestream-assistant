# -*- coding: UTF-8 -*-
"""模板占位符替换、随机取值、时间格式化等小工具。"""
from __future__ import annotations

import random
import re
from datetime import datetime, timedelta


def _weekday_cn(dt: datetime) -> str:
    return "星期" + "一二三四五六日"[dt.weekday()]


def render_template(template: str, ctx: dict[str, str] | None = None) -> str:
    """替换 {用户名} {当前时间} 等占位符；未知占位符原样保留。"""
    ctx = dict(ctx or {})
    now = datetime.now()
    nxt = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    base = {
        "用户名": "",
        "聊天内容": "",
        "礼物名": "",
        "礼物数量": "",
        "在线人数": "",
        "当前时间": now.strftime("%H:%M"),
        "下个整点": nxt.strftime("%H:%M"),
        "当前星期": _weekday_cn(now),
        "年月日": now.strftime("%Y年%m月%d日"),
    }
    base.update({k: str(v) for k, v in ctx.items() if v is not None})
    text = template
    for key, value in base.items():
        text = text.replace("{" + key + "}", value)
    return text


_NAME_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def audio_stem(text: str, fallback: str = "话术音频") -> str:
    """把一段文字变成合法的音频文件名（不含扩展名）：去非法字符、压空白、限长，中文保留。"""
    name = _NAME_BAD.sub(" ", str(text or "")).strip()
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:40].strip(" .") or fallback


def pick(items: list[str] | None, default: str = "") -> str:
    if not items:
        return default
    return random.choice(items)


