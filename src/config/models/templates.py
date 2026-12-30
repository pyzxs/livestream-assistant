# -*- coding: UTF-8 -*-
"""配置模型分片：模板（由 models 包统一导出）。"""
from __future__ import annotations

import os
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, field_validator, model_validator

from ..dh_providers import (
    DEFAULT_DIGITAL_HUMAN_PROVIDER,
    DH_STREAM_MODES,
    DIGITAL_HUMAN_PROVIDERS,
    DigitalHumanCustomProvider,
    _default_dh_services,
    dh_provider_meta,
)
from ..endpoints import DEFAULT_PORT, LEGACY_PORTS
from ..gift_catalog import DOUYIN_GIFTS
from ..providers import KEYWORD_MODES, PROVIDERS, PROVIDER_LABELS

from .sources import DEFAULT_TEMPLATES


class TemplatesConfig(BaseModel):
    follow: list[str] = Field(default_factory=lambda: list(DEFAULT_TEMPLATES["follow"]))
    gift: list[str] = Field(default_factory=lambda: list(DEFAULT_TEMPLATES["gift"]))
    like: list[str] = Field(default_factory=lambda: list(DEFAULT_TEMPLATES["like"]))
    timer: list[str] = Field(default_factory=lambda: list(DEFAULT_TEMPLATES["timer"]))
    enter: list[str] = Field(default_factory=lambda: list(DEFAULT_TEMPLATES["enter"]))
    fansclub: list[str] = Field(default_factory=lambda: list(DEFAULT_TEMPLATES["fansclub"]))
    # 2026-12-05 用户：进场 / 关注 / 点赞 / 随机插播「要播报的类型也要像关键词回复一样，
    # 有文本、音频、视频三种类型」。每类事件各一对 <kind>_type + <kind>_media（粉丝团同理）：
    #   type = text  → 照旧从上面的列表随机取一句走 TTS；
    #   type = audio → 直接播 media 指向的音频（相对 data 的路径，不走 TTS）；
    #   type = video → 把 media 指向的视频放进绿幕窗口；
    #   type = ai    → 让 AI 现场即兴一句；上面的列表当参考话术 + 失败回退。
    # 列表在上面的文本字段里**始终保留**：切到音频 / 视频 / AI 只是换个播法，素材丢了还能回退文本。
    # 老配置没有这些字段时默认 text，行为与以前完全一致。
    enter_type: str = "text"
    enter_media: str = ""
    follow_type: str = "text"
    follow_media: str = ""
    like_type: str = "text"
    like_media: str = ""
    timer_type: str = "text"
    timer_media: str = ""
    fansclub_type: str = "text"
    fansclub_media: str = ""

    @field_validator("follow", "gift", "like", "timer", "enter", "fansclub", mode="before")
    @classmethod
    def _lines(cls, value: Any) -> Any:
        return value or []

    @field_validator("enter_type", "follow_type", "like_type", "timer_type", "fansclub_type", mode="before")
    @classmethod
    def _event_type(cls, value: Any) -> str:
        """只认 text / audio / video / ai；脏值（老版本、手改配置）一律当 text，别让整份配置校验失败。"""
        kind = str(value or "").strip().lower()
        return kind if kind in ("text", "audio", "video", "ai") else "text"

    @field_validator("enter_media", "follow_media", "like_media", "timer_media", "fansclub_media", mode="before")
    @classmethod
    def _event_media(cls, value: Any) -> str:
        return str(value or "").strip()


