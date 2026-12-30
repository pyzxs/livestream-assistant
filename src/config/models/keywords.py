# -*- coding: UTF-8 -*-
"""配置模型分片：关键词回复（由 models 包统一导出）。"""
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

from .base import KEYWORD_MODES
from .tts import video_frame_override, video_transition_key

# ── 关键词回复 ──
class KeywordRule(BaseModel):
    """文件名即关键词；匹配模式决定文件名后缀。"""

    keyword: str = ""
    reply: str = ""
    audio: str = ""              # 相对 data 的音频路径；非空时命中直接播音频，不做 TTS
    mode: str = "contains"       # contains | exact | regex
    cooldown: float = 5.0
    enabled: bool = True
    exact: bool = False
    play_voice: bool = True
    priority: int = 3
    replies: list[str] = Field(default_factory=list)
    # 「连续动作」（2026-11-28 用户要求，和礼物管理的动作/连续动作一致）：
    # 同一观众在 KEYWORD_COMBO_WINDOW（30 秒）内重复命中同一个关键词时改用它；
    # 三项都空 = 没有连续动作，仍旧走上面那套普通回复。类型：text | audio | video | scene
    # （scene：cont_media 里存 'scene:<场景id>'，命中就把画面切到那一场，不播声音）
    cont_type: str = ""
    cont_text: str = ""
    cont_media: str = ""
    # 普通回复的动作类型（空串 = 照旧由 audio 后缀自动派生）：text | audio | video | ai
    # ai = 把 reply/replies 的文案作为提示词交给 AI 现场生成一句（失败回退原文案）
    action_type: str = ""
    # 动作类型是视频时：这段视频在直播间里怎么摆 + 从上一个画面切过来的入场转场。
    # video_frame 空串 = 跟随全局 video_sync.video_frame；video_trans 默认 none（直接切）。
    video_frame: str = ""
    video_trans: str = "none"
    cont_video_frame: str = ""
    cont_video_trans: str = "none"

    @field_validator("action_type", mode="before")
    @classmethod
    def _action_type(cls, value: Any) -> str:
        kind = str(value or "").strip().lower()
        return kind if kind in ("text", "audio", "video", "ai") else ""

    @field_validator("video_frame", "cont_video_frame", mode="before")
    @classmethod
    def _action_video_frame(cls, value: Any) -> str:
        return video_frame_override(value)

    @field_validator("video_trans", "cont_video_trans", mode="before")
    @classmethod
    def _action_video_trans(cls, value: Any) -> str:
        return video_transition_key(value)

    @field_validator("replies", mode="before")
    @classmethod
    def _replies(cls, value: Any) -> Any:
        return value or []

    def mode_key(self) -> str:
        if self.mode in KEYWORD_MODES:
            return self.mode
        return "exact" if self.exact else "contains"


class KeywordOptions(BaseModel):
    """关键词管理里的全局行为开关（2026-12-25 用户：「关键词也要像礼品增加一个全局开关」）。"""
    # 关键词插队：和礼物的「插队」同一套语义——打开后关键词回复 / 动作优先播，
    # 来了就抢占当前正在播的内容；关掉就走正常队列（不抢占）。
    jump_queue: bool = False


# ── 音频 ──
# 语速/音量抖动比例的上限：超过 0.5 就完全变声了；越界的配置夹紧而不是抛异常，
# 免得主播手改 data/config 里的文件写个 3 就把整个配置加载炸掉。
JITTER_MIN = 0.0
JITTER_MAX = 0.5


def _clamp_jitter(value: Any, fallback: float) -> float:
    """把抖动比例夹到 0~0.5；非数字（脏配置）回退默认值，绝不抛异常。"""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback
    if num != num:          # NaN：别信它
        return fallback
    return max(JITTER_MIN, min(JITTER_MAX, num))

