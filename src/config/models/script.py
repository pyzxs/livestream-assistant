# -*- coding: UTF-8 -*-
"""配置模型分片：话术（由 models 包统一导出）。"""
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

from .audio import DEFAULT_SCRIPT_PROMPT, DEFAULT_VARIATION_PROMPT, SynthesisConfig

class ScriptConfig(BaseModel):
    loop_mode: str = "sequential"
    min_interval: float = 2
    max_interval: float = 3
    loop_interval: float = 3
    synthesis: SynthesisConfig = Field(default_factory=SynthesisConfig)
    items: list[str] = Field(default_factory=list)
    # 合并后的「实时话术」页里，音频话术文件的「话术生成 / 改写」用这份提示词（搬自 AI 回复页）。
    # 与 realtime_script.prompt 分开：那个是轮播池逐句生成用的短句提示词，
    # 这里是整篇带货话术，混用会把两边的默认提示词改烂。
    prompt: str = DEFAULT_SCRIPT_PROMPT

    @field_validator("items", mode="before")
    @classmethod
    def _items(cls, value: Any) -> Any:
        return value or []

    @field_validator("prompt", mode="before")
    @classmethod
    def _prompt(cls, value: Any) -> Any:
        """空提示词等于没提示词：界面里会是空白框，生成出来也是没头没尾的话术。
        配到空的（老版本存过空串、用户误清空）就回落到出厂默认，界面直接有内容可改。"""
        return str(value or "").strip() or DEFAULT_SCRIPT_PROMPT


class RealtimeScriptConfig(BaseModel):
    min_interval: float = 2
    max_interval: float = 5
    prompt: str = DEFAULT_SCRIPT_PROMPT
    content: str = ""
    variation_prompt: str = DEFAULT_VARIATION_PROMPT
    original_loop_enabled: bool = True
    # 循环播放：True=播完最后一条又从第一条继续（老行为，默认开）；
    # False=播完轮播池一遍就自动停（界面「轮播控制」里的单选）。
    loop_play: bool = True
    # 2026-11-29 用户：「开播自动轮播」——只标注意图，开播（音频播报）时自动把轮播池跑起来；
    # 界面上打开这个开关本身**不会**立刻开始播报。默认关：保持「开播不自动念话术」的老行为。
    auto_start: bool = False
    # 取材来源（auto / items / library / pool）：用户在「实时话术」页点的是哪个
    # 「开始轮播」，开播自动轮播 / 暂停→继续就按它起轮播。auto = 轮播池优先（池子空着
    # 才回落到话术条目 → 话术库）：用户把轮播池改成 3 句、播出来却是「话术条目」里那句
    # 老的欢迎语（2026-12 用户反馈的「设置的直播话术和播出来的不是同一批」）。
    source: str = "auto"
    play_mode: int = 0
    buffer_size: int = 3
    pool: list[str] = Field(default_factory=list)

    @field_validator("pool", mode="before")
    @classmethod
    def _pool(cls, value: Any) -> Any:
        return value or []

    @field_validator("source", mode="before")
    @classmethod
    def _source(cls, value: Any) -> Any:
        """取材来源只认这四个值，老配置 / 手改错的统一落回 auto（老优先级）。"""
        raw = str(value or "").strip().lower()
        return raw if raw in ("auto", "items", "library", "pool") else "auto"

    @field_validator("prompt", mode="before")
    @classmethod
    def _prompt(cls, value: Any) -> Any:
        """同 ScriptConfig：空串回落出厂默认，别让生成框空着。"""
        return str(value or "").strip() or DEFAULT_SCRIPT_PROMPT

    @field_validator("variation_prompt", mode="before")
    @classmethod
    def _variation_prompt(cls, value: Any) -> Any:
        return str(value or "").strip() or DEFAULT_VARIATION_PROMPT


# ── 直播源 ──
# 抖音的四种侦听方式（界面上「抖音」页的「监听方式」下拉里选，值落在
# sources.douyin.listen_mode，抖音 / 抖音（网页）两个页共用这一份）：
#   线路1 hook            → sources/douyin_web.py（网页里注入 JS Hook 读消息对象）
#   线路2 wss             → sources/douyin.py（旁路直播间 websocket 解 protobuf）
#   线路3 companion       → sources/douyin_companion.py（自己带调试端口拉起直播伴侣，抓 WSS 帧）
#   线路4 companion_hook  → sources/douyin_companion.py（连已就绪的调试端口，在伴侣页面注入 Hook）
LISTEN_MODES: tuple[str, ...] = ("hook", "wss", "companion", "companion_hook")

LISTEN_MODE_LABELS: dict[str, str] = {
    "hook": "线路1 · 页面 JS Hook",
    "wss": "线路2 · 网页 WSS 拦截",
    "companion": "线路3 · 直播伴侣调试端口",
    "companion_hook": "线路4 · 直播伴侣页面 Hook",
}

# 老配置里的历史值：别让它把整份配置变成校验错误。
# web 是线路1 的旧名；desktop / companion_patch 是已下线的 mitmproxy、改伴侣 index.js 两条路线，
# 现在都换成「伴侣调试端口 + 页面 Hook」（线路4）——同样拿 webcast 事件，但不装证书、不改安装文件。
LEGACY_LISTEN_MODES: dict[str, str] = {
    "web": "hook",
    "desktop": "companion_hook",
    "companion_patch": "companion_hook",
}


def normalize_listen_mode(value: Any) -> str:
    """把任意来源的 listen_mode 归一成四种之一；空值 / 未知值一律回落到线路1。"""
    key = str(value or "").strip().lower()
    key = LEGACY_LISTEN_MODES.get(key, key)
    return key if key in LISTEN_MODES else LISTEN_MODES[0]


# 视频号的两种通信方式（界面「通信方式」下拉，值落在 sources.shipinhao.listen_mode）：
#   web  → 推荐：无头浏览器打开中控台，旁路 live/msg 响应（DOM 兜底，默认）
#   http → 备用：不启浏览器，用登录 Cookie 直接请求同一套中控台接口
SHIPINHAO_LISTEN_MODES: tuple[str, ...] = ("web", "http")
SHIPINHAO_LISTEN_LABELS: dict[str, str] = {
    "web": "中控台接口旁路 · 推荐",
    "http": "HTTP 直连 · 备用",
}


def normalize_shipinhao_mode(value: Any) -> str:
    """视频号 listen_mode 归一：空值 / 历史脏值一律回落到 web。"""
    key = str(value or "").strip().lower()
    return key if key in SHIPINHAO_LISTEN_MODES else SHIPINHAO_LISTEN_MODES[0]


# 淘宝 / 快手 / 小红书 / 京东的两种通信方式（界面「通信方式」下拉，值落在
# sources.<平台>.listen_mode）。这些平台的采集实现是同一套网页采集（sources/web_base.py），
# 所以差别只有一个：浏览器有没有窗口。美团已改成 pike/browser/pullmsg 三种，见下面的
# MEITUAN_LISTEN_MODES（仍然复用 web_base 的浏览器采集部分）。
#   web     无头浏览器（默认）：不弹窗、省资源，日志里看进度
#   visible 可见浏览器：无头被拦（要登录 / 要拖滑块 / 要过验证码）时，用它在窗口里手动过
WEB_LISTEN_MODES: tuple[str, ...] = ("web", "visible")
WEB_LISTEN_LABELS: dict[str, str] = {
    "web": "网页采集 · 无头浏览器",
    "visible": "网页采集 · 可见浏览器",
}


def normalize_web_mode(value: Any) -> str:
    """网页采集类平台 listen_mode 归一：空值 / 历史脏值一律回落到 web（无头）。"""
    key = str(value or "").strip().lower()
    return key if key in WEB_LISTEN_MODES else WEB_LISTEN_MODES[0]


# 美团的三种通信方式（2026-12 新增：不再用无头/可见浏览器当通信方式）。
# 值落在 sources.meituan.listen_mode；界面「通信方式」下拉直接列这三项：
#   pike     pike IM 直连（默认，不启浏览器）
#   browser  H5 观看页浏览器（pike WebSocket 帧 + DOM；窗口由 headless 决定）
#   pullmsg  H5 的 pullmsg HTTP 轮询兜底接口
MEITUAN_LISTEN_MODES: tuple[str, ...] = ("pike", "browser", "pullmsg")
MEITUAN_LISTEN_LABELS: dict[str, str] = {
    "pike": "pike 直连 · 不占浏览器",
    "browser": "浏览器 · DOM 采集",
    "pullmsg": "pullmsg 轮询 · H5 兜底接口",
}
# 老版本界面的 web / visible 迁移：web（无头浏览器）→ pike（新默认），
# visible（可见浏览器）→ browser 且把 headless 设为 False，保留“弹窗口”的老选择。
MEITUAN_LEGACY_MODES: dict[str, str] = {"web": "pike", "visible": "browser"}


def normalize_meituan_mode(value: Any) -> str:
    """美团 listen_mode 归一：空值 / 历史脏值 -> pike；老 web/visible 自动迁移。"""
    key = str(value or "").strip().lower()
    key = MEITUAN_LEGACY_MODES.get(key, key)
    return key if key in MEITUAN_LISTEN_MODES else MEITUAN_LISTEN_MODES[0]


# B站的两种通信方式（值落在 sources.bilibili.listen_mode）。B站走官方 web 弹幕协议，
# 不需要浏览器，两种方式的差别只在「用不用登录态」：
#   ws    先登录再听：有 Cookie 就走登录鉴权，拿不到登录态（Cookie 过期）自动回落游客
#   guest 强制游客鉴权：忽略 Cookie。Cookie 被风控（连上就被踢、返回 -352）时用这条
BILIBILI_LISTEN_MODES: tuple[str, ...] = ("ws", "guest")
BILIBILI_LISTEN_LABELS: dict[str, str] = {
    "ws": "协议直连 · 官方 WebSocket",
    "guest": "协议直连 · 游客模式（忽略 Cookie）",
}


def normalize_bilibili_mode(value: Any) -> str:
    """B站 listen_mode 归一：空值 / 历史脏值一律回落到 ws（用登录态）。"""
    key = str(value or "").strip().lower()
    return key if key in BILIBILI_LISTEN_MODES else BILIBILI_LISTEN_MODES[0]

