# -*- coding: UTF-8 -*-
"""配置模型分片：礼物（由 models 包统一导出）。"""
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

from .base import DOUYIN_GIFTS
from .tts import video_frame_override, video_transition_key


class GiftAction(BaseModel):
    """礼物动作：不触发 / 文本 / 音频 / 视频 / 场景（未匹配礼物也用它）。"""
    type: str = "none"
    text: str = ""
    media: str = ""


class GiftOptions(BaseModel):
    """礼物管理里的行为开关（2026-12 用户要求）。"""
    # 「启用礼物回复」总开关（2026-12 用户：「设置放到顶部，并还有一个开关是否启用礼物回复」）：
    # 缺省 True——老配置里没有这个字段时行为不变；关掉后 TaskEngine._on_gift 直接返回，
    # 礼物不播报、也不进合并连击窗口，映射与其他开关原样保留。
    enabled: bool = True
    jump_queue: bool = False      # 礼物动作插队：排到关键词回复（如 888）前面，队列满可挤掉队尾关键词
    merge_combo: bool = False     # 同一人短时间连送同一礼物合并成一个动作，显示 ×N


class GiftRule(BaseModel):
    name: str = ""
    # 直播源（douyin / shipinhao / ...）；空 = 所有来源通用
    source: str = ""
    value: int = 0                 # 钻值（展示 + 排序；不参与匹配）
    match: str = "exact"           # exact | fuzzy
    every: int = 1                 # 每收到 N 个触发一次
    # 冷却时间（秒；0 = 不限制）：这条映射播过一次后 N 秒内再收到同一个礼物就静默跳过。
    # 2026-12 用户「礼物中也要像回复中一样增加冷却时间」——和 KeywordRule.cooldown 同一套语义，
    # 按 (来源, 礼物名, 匹配方式) 记上次播报时间，冷却在 TaskEngine._dispatch_gift 里判。
    cooldown: float = 0.0
    action_type: str = "text"      # text | audio | video | scene | ai
    text: str = ""                 # 文本动作（ai 时作为提示词/参考话术）
    media: str = ""                # 音频 / 视频动作（相对 data 的路径）；scene 动作存 'scene:<场景id>'
    # 动作类型是视频时：在直播间里怎么摆（空串 = 跟随全局 video_sync.video_frame）+ 入场转场
    video_frame: str = ""
    video_trans: str = "none"
    # 连续（连击）动作：同一笔礼物连送（count > 1）时改用它；三个都空 = 连击也走上面那套普通动作
    cont_type: str = ""            # text | audio | video | scene | ai
    cont_text: str = ""
    cont_media: str = ""
    cont_video_frame: str = ""
    cont_video_trans: str = "none"
    # 后续动作（2026-12 用户：「礼物中增加一个后续动作……动作 + 后续动作 合成的视频」）：
    # 在动作（连击时是连续动作）之后紧接着播的那一下，支持 text / audio / video / ai 即兴。
    # 同类型且非 AI 时和前面的动作合成一个文件 / 一句话（音频、视频真的用 ffmpeg 拼起来）；
    # 类型不同（或 AI 即兴）时先播动作、再播后续动作；空串 = 没配，行为与老配置完全一致。
    follow_type: str = ""          # "" | text | audio | video | ai
    follow_text: str = ""
    follow_media: str = ""
    follow_video_frame: str = ""
    follow_video_trans: str = "none"
    # 最大连击上限（2026-12 用户：「最大连击上限在连续动作设置弹窗中设置限制数，默认 20」）：
    # 合成「连续动作 ×N + 后续动作」时 M 最多按这个数重复（小心心连击 x99 不真拼 99 段）。
    # 在「连续动作」弹窗里配；运行期 TaskEngine._dispatch_gift 按它砍 repeat。
    max_repeat: int = 20
    # 图标（礼物墙的图片地址；空 = 前端按礼物名首字画一个色块，不联网也能看）
    icon: str = ""
    enabled: bool = False          # 2026-12 用户要求：礼物管理默认不启动，逐条开关
    # 旧字段：老的「礼物专属话术」只有 reply，等价于 action_type=text + text
    reply: str = ""

    @field_validator("video_frame", "cont_video_frame", "follow_video_frame", mode="before")
    @classmethod
    def _gift_video_frame(cls, value: Any) -> str:
        return video_frame_override(value)

    @field_validator("video_trans", "cont_video_trans", "follow_video_trans", mode="before")
    @classmethod
    def _gift_video_trans(cls, value: Any) -> str:
        return video_transition_key(value)


DEFAULT_GIFT_TEXT = "感谢{用户名}送的{礼物名}，太有心了，主播给你记着。"


def default_douyin_gift_rules() -> list[GiftRule]:
    """抖音 116 个礼物墙的出厂映射：礼物名 + 钻值 + 通用感谢文本。

    只在首次启动 / 老配置迁移时写进 cfg.gift_rules；之后用户改/删都不会再补回。
    """
    return [
        GiftRule(
            name=name, source="douyin", value=int(value), match="exact", every=1,
            action_type="text", text=DEFAULT_GIFT_TEXT, enabled=False,
        )
        for name, value in DOUYIN_GIFTS
    ]

