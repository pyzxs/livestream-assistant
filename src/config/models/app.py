# -*- coding: UTF-8 -*-
"""配置模型分片：应用与界面（由 models 包统一导出）。"""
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

from .ai import AIConfig, AIReplyConfig
from .audio import AudioConfig, BroadcastConfig
from .base import DEFAULT_PORT, LEGACY_PORTS
from .digital_human import DigitalHumanConfig
from .gift import GiftAction, GiftOptions, GiftRule
from .keywords import KeywordOptions, KeywordRule
from .script import RealtimeScriptConfig, ScriptConfig
from .sources import DouyinConfig, MeituanConfig, SourcesConfig
from .templates import TemplatesConfig
from .tts import TTSConfig
from .video import VideoSyncConfig


class MessageFilters(BaseModel):
    chat: bool = True
    gift: bool = True
    like: bool = True
    social: bool = True
    member: bool = True
    fansclub: bool = True
    room_stats: bool = True
    online_stats: bool = True
    emoji: bool = True


# 实时消息流（「直播平台」页那张消息表）最多保留多少行。
# 2026-12 用户问「超过 1000 条是不是会大量吃 CPU/内存」+「上限能不能自己改」：
# 出厂 300（与旧前端一致），用户可在消息流标题栏直接改，护栏夹在 50..2000 ——
# 50 是还能看清当前一批消息的下限，2000 再往上纯属白吃浏览器内存（只影响界面行数，
# 不影响平台连接、落库和播报）。
MSG_ROWS_MIN = 50
MSG_ROWS_MAX = 2000
MSG_ROWS_DEFAULT = 300


class UISettings(BaseModel):
    """界面偏好：主题只有 light / dark 两种，出厂是白天（浅色）。

    2026-12 用户反馈「首次打开，登录页是白天、主界面是黑夜」：历史默认值写的是
    "default"，前端又把「不是 light 的值」一律当深色，两个窗口就各走各的。
    现在只要不是明确的 dark 就落回 light —— 读老库、PUT 整份配置、导入配置都从这里过一遍。
    """

    theme: str = "light"
    font_size: int = 10
    # 实时消息流最多保留多少行（「直播平台」页消息表）：出厂 300，用户自己改，护栏 50..2000
    max_msg_rows: int = MSG_ROWS_DEFAULT

    @field_validator("theme", mode="before")
    @classmethod
    def _coerce_theme(cls, value: Any) -> str:
        """主题护栏：历史值 "default" / 空值 / 大小写混写都按白天，只有 dark 才是夜间。"""
        text = str(value if value is not None else "").strip().lower()
        return "dark" if text == "dark" else "light"

    @field_validator("max_msg_rows", mode="before")
    @classmethod
    def _coerce_max_msg_rows(cls, value: Any) -> int:
        """消息流行数护栏：非法值 / 空值落回 300，越界夹到 50..2000。

        读老库（没有这个键）、PUT 整份配置、导入配置都从这里过一遍，
        免得手改 config.json 写进 0 或 999999 把表格搞成空白 / 卡死。
        """
        try:
            rows = int(value)
        except (TypeError, ValueError):
            return MSG_ROWS_DEFAULT
        return max(MSG_ROWS_MIN, min(MSG_ROWS_MAX, rows))


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    # 「手机摄像头」那个独立 https 小服务的端口（2026-12 扫码直连）。
    # 主服务 18765 只绑回环，手机进不来；手机页必须走 https 才拿得到摄像头，
    # 所以另起一个只服务手机页面的小服务，默认紧挨着主服务占一个端口。
    # 撞端口时在界面上会明说，改这里或设环境变量 LIVESTREAM_PHONE_PORT 即可。
    phone_port: int = 18766

    @field_validator("port", mode="before")
    @classmethod
    def _coerce_port(cls, value: Any) -> int:
        """端口护栏：历史默认端口 8020 / 8765 和非法值一律落回 DEFAULT_PORT。

        load_config / reload_config / PUT /config / 配置导入都从这里过一遍，
        保证不管哪条路径，客户端都不会再把老端口当本地端口。
        """
        try:
            port = int(value)
        except (TypeError, ValueError):
            return DEFAULT_PORT
        if port in LEGACY_PORTS:
            logger.warning("端口 {} 已停用（历史默认端口），改用 {}", port, DEFAULT_PORT)
            return DEFAULT_PORT
        if not 1 <= port <= 65535:
            return DEFAULT_PORT
        return port

    @field_validator("phone_port", mode="before")
    @classmethod
    def _coerce_phone_port(cls, value: Any) -> int:
        """手机连接服务的端口护栏：非法值落回 18766，撞上主服务端口就顺延一个。

        和 port 不一样，这个端口**不能**等于主服务端口（那样手机服务永远绑不上），
        所以这里多做一步：等于主端口就换 18767，再不行就回默认值。
        """
        try:
            port = int(value)
        except (TypeError, ValueError):
            return 18766
        if not 1 <= port <= 65535:
            return 18766
        return port

    @model_validator(mode="after")
    def _phone_port_not_main(self) -> "ServerConfig":
        """手机端口不能和主服务端口相同（相同就永远绑不上）。顺延一个，别让主播自己去猜。"""
        if self.phone_port == self.port:
            fallback = 18766 if self.port != 18766 else 18767
            object.__setattr__(self, "phone_port", fallback)
        return self


class CommerceConfig(BaseModel):
    """带货商品：商品本体在 SQLite 的 products 表里，这里只放「怎么用」的开关。"""

    enabled: bool = False              # 带货模式开关：开着则 AI 回复与实时话术都自动带本场商品上下文；关掉两边都不注入
    # 2026-12 用户：商品信息不再分通道开关——AI 回复与实时话术只看 enabled，两个注入勾选已从界面去掉。
    # 下面两个旧字段只为老配置 / 备份兼容保留，代码里不再读取（ai_client.system_prompt / generate_script）。
    inject_replies: bool = True
    inject_scripts: bool = True
    max_chars: int = 600               # 商品块字数预算，超了先砍 FAQ 再砍「其他在卖」
    max_products: int = 5              # 「其他在卖」最多列几件
    fallback_line: str = "具体价格和库存以购物车为准哈"   # 卡片里没有的价格/库存一律说这句

    @field_validator("fallback_line", mode="before")
    @classmethod
    def _fallback_line_max(cls, value):
        # 2026-12 用户：兜底话术文本输入框要控制长度——最多 100 字（与前端 LiveSetupView 的 FALLBACK_MAX 一致）
        return str(value or "")[:100]


class AppConfig(BaseModel):
    live_room_id: str = ""
    message_filters: MessageFilters = Field(default_factory=MessageFilters)
    ui_settings: UISettings = Field(default_factory=UISettings)
    ai: AIConfig = Field(default_factory=AIConfig)
    ai_reply: AIReplyConfig = Field(default_factory=AIReplyConfig)
    commerce: CommerceConfig = Field(default_factory=CommerceConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    # 同一用户关键字冷却（秒）：同一观众 N 秒内只回一次关键词，0 = 不限制。
    # 与每条规则自己的 cooldown 叠加：规则冷却管「这个关键词多久能再念」，这个管「这个人多久能再触发」。
    keyword_user_cooldown: float = 0.0
    keyword_rules: list[KeywordRule] = Field(default_factory=list)
    keyword_options: KeywordOptions = Field(default_factory=KeywordOptions)
    gift_rules: list[GiftRule] = Field(default_factory=list)
    gift_options: GiftOptions = Field(default_factory=GiftOptions)
    gift_unmatched: GiftAction = Field(default_factory=GiftAction)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    broadcast: BroadcastConfig = Field(default_factory=BroadcastConfig)
    script: ScriptConfig = Field(default_factory=ScriptConfig)
    realtime_script: RealtimeScriptConfig = Field(default_factory=RealtimeScriptConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    templates: TemplatesConfig = Field(default_factory=TemplatesConfig)
    video_sync: VideoSyncConfig = Field(default_factory=VideoSyncConfig)
    digital_human: DigitalHumanConfig = Field(default_factory=DigitalHumanConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    douyin: DouyinConfig = Field(default_factory=DouyinConfig)
    meituan: MeituanConfig = Field(default_factory=MeituanConfig)

    model_config = {"populate_by_name": True, "extra": "ignore"}

    @field_validator("keyword_rules", "gift_rules", mode="before")
    @classmethod
    def _coerce_rules(cls, value: Any) -> Any:
        return value or []