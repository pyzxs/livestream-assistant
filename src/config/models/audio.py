# -*- coding: UTF-8 -*-
"""配置模型分片：音频与播报（由 models 包统一导出）。"""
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

from .keywords import _clamp_jitter


class DuckConfig(BaseModel):
    """音频回避：麦克风有人说话时压低播报音量。"""

    enabled: bool = False
    threshold: int = -30
    reduction: int = 60
    delay: float = 0.2


class AudioConfig(BaseModel):
    priority: dict[str, int] = Field(default_factory=lambda: {
        "script": 5,
        # 关键词回复通常就是促销话术（888 / 价格 / 库存），比 AI 闲聊更有时效性：
        # 默认排在最前（6，高于话术 / 素材的 5）——话术轮播是每 2~5 秒入一条，
        # 只压过 AI(4) 的话，关键词仍会排在几条待播话术后面。老配置仍是 3 的由
        # migrate_keyword_priority() 一次性升级，主播自己调过的优先级不动。
        "keyword_reply": 6,
        # AI 回复（2026-12 提速）：默认从 4 提到 6（与关键词同级、高于话术轮播的 5）。
        # 话术轮播每 2~5 秒就入一条且不参与 max_wait 过期，AI 回复排在它后面时
        # 常常等到 15 秒超时被丢；提到 6 以后入队就排到待播话术前面，轮到即合成。
        # 老配置（ai_reply 仍是 4、script 仍是默认 5）由 migrate_ai_priority() 一次性升级。
        "ai_reply": 6,
        "like": 4,
        "timer": 4,
        "welcome": 2,
        "follow": 2,
        "gift": 2,
        "fansclub": 2,
        "file": 5,
    })
    output_device: str = "default"
    input_device: str = "default"
    show_all_devices: bool = False
    effects: dict[str, float] = Field(default_factory=lambda: {"speed": 1.0, "volume": 1.0})
    duck: DuckConfig = Field(default_factory=DuckConfig)
    gap_ms: int = 120
    # 合成时裁掉首尾静音（系统设置 › 音频设备里那个勾选，默认开）。
    # TTS 引擎返回的音频两端自带 0.1~0.9 秒数字静音（Edge 尤其明显），不裁的话两条播报
    # 之间会平白多出将近一秒空白，听起来就是「播完一条停一下才播第二条」。
    # 关掉 = 原样播（老行为）；缓存 key 里带这个开关，切换后按新设置重新合成。
    trim_silence: bool = True
    # 语速/音量随机变化：防机械化（同一句话每次念得一模一样，观众听两句就腻）
    random_enabled: bool = False
    # 抖动比例（不是百分比）：0.06 表示语速在 ±6% 内随机浮动
    speed_jitter: float = 0.06
    volume_jitter: float = 0.08

    @field_validator("speed_jitter", mode="before")
    @classmethod
    def _speed_jitter(cls, value: Any) -> float:
        return _clamp_jitter(value, 0.06)

    @field_validator("volume_jitter", mode="before")
    @classmethod
    def _volume_jitter(cls, value: Any) -> float:
        return _clamp_jitter(value, 0.08)


# ── 播报 ──
class IntervalConfig(BaseModel):
    min_interval: float = 0
    max_interval: float = 0


class BroadcastConfig(BaseModel):
    # 自动播报最多排队多少秒：互动一多，队列会越排越长、念出来的是几十秒前的消息。
    # 超过这个时间的自动播报（AI 回复 / 关键词 / 点赞 / 欢迎…）轮到时不念、直接跳过；
    # 话术轮播、本地素材、手动试播（meta.manual）不受影响。0 = 不限。
    max_wait: float = 15.0
    timer: IntervalConfig = Field(default_factory=lambda: IntervalConfig(min_interval=30, max_interval=60))
    welcome: IntervalConfig = Field(default_factory=lambda: IntervalConfig(min_interval=150, max_interval=180))
    follow: IntervalConfig = Field(default_factory=lambda: IntervalConfig(min_interval=60, max_interval=180))
    fansclub: IntervalConfig = Field(default_factory=lambda: IntervalConfig(min_interval=60, max_interval=180))
    like: IntervalConfig = Field(default_factory=lambda: IntervalConfig(min_interval=60, max_interval=180))
    gift: IntervalConfig = Field(default_factory=lambda: IntervalConfig(min_interval=5, max_interval=30))
    random_insert_enabled: bool = False
    # 2026-11-29 用户：进场 / 关注 / 点赞 三类事件播报各自一个开关（和消息过滤分开：
    # 过滤决定「收不收这条事件」，这里只决定「要不要为它出声」）。
    welcome_enabled: bool = True
    follow_enabled: bool = True
    fansclub_enabled: bool = True
    like_enabled: bool = True


# ── 话术 ──
# 这两个默认提示词要在 ScriptConfig / RealtimeScriptConfig 之前定义（类体里当默认值用）。
DEFAULT_VARIATION_PROMPT = (
    "请对以下话术进行改写和泛化，要求：\n"
    "1. 保持原意的基础上，生成一个不同表达方式的版本\n"
    "2. 语气自然、亲切\n"
    "3. 适合直播场景使用\n"
    "4. 泛化的时候将原话术拆分成每行一句话，每句话控制在10到50个字。"
    "每句话前面不要使用编号，不要使用标点符号。\n\n"
    "原话术：\n{content}"
)

DEFAULT_SCRIPT_PROMPT = (
    "请撰写一份可以直接照念的直播带货话术，突出产品卖点并引导下单，不要带有特殊字符"
    "200 字左右，分段清晰，语气自然。"
)

class SynthesisConfig(BaseModel):
    batch_size: int = 3
    sleep_seconds: float = 1.0


