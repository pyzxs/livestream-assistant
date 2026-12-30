# -*- coding: UTF-8 -*-
"""配置模型分片：直播源（由 models 包统一导出）。"""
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

from .script import MEITUAN_LEGACY_MODES, normalize_bilibili_mode, normalize_listen_mode, normalize_meituan_mode, normalize_shipinhao_mode, normalize_web_mode


class DouyinConfig(BaseModel):
    cookie: str = ""
    # 最近一次扫码/手工保存 cookie 的 unix 秒，以及 cookie 自带的过期时间（0=未知，按 TTL 估算）。
    # 老配置文件没有这两个字段也没关系：BaseModel 默认值兜底，db 里是整份 JSON，不用迁移。
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    live_room_id: str = ""
    live_url: str = ""
    headless: bool = True
    interval: float = 1.0
    # 走哪条线路（见本段开头的 LISTEN_MODES）：老配置没有这个字段，默认线路1。
    listen_mode: str = "hook"
    # 线路3/4 的远程调试端口：线路4 必须和启动伴侣时用的端口一致；
    # 线路3 自己拉起伴侣时会另挑一个空闲端口，用不到这个值（但会显示在状态里）。
    companion_port: int = 19222
    # 直播伴侣的可执行文件路径（界面「直播伴侣」那一栏里选/填的）。
    # 空串 = 让后端自动探测（注册表卸载项 → 常见安装目录）。安装器把本体放在
    # <安装根>\<版本号>\直播伴侣.exe，根目录只有 Launcher 时会丢启动参数，所以允许手动指定。
    companion_path: str = ""

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        """历史值 / 空值 / 手改坏的值都不许报错：归一成四种之一，默认为线路1。"""
        return normalize_listen_mode(value)

    @field_validator("companion_port", mode="before")
    @classmethod
    def _companion_port(cls, value: Any) -> Any:
        """端口只认 1~65535，其余（0、空串、乱填）回落到 19222。"""
        try:
            port = int(value)
        except (TypeError, ValueError):
            return 19222
        return port if 0 < port < 65536 else 19222


class ShipinhaoConfig(BaseModel):
    live_url: str = ""
    headless: bool = True
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    # web = 无头浏览器中控台旁路（默认）；http = 纯 HTTP 直连（不占浏览器）
    listen_mode: str = "web"

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_shipinhao_mode(value)


class TaobaoConfig(BaseModel):
    live_url: str = ""
    headless: bool = True
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    # web = 无头浏览器（默认）；visible = 可见浏览器（要手动登录 / 过验证时用）
    listen_mode: str = "web"

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_web_mode(value)


class MeituanConfig(BaseModel):
    live_id: str = ""
    live_url: str = ""
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    # 浏览器通道（listen_mode=browser）是否无头；pike/pullmsg 用不到它
    headless: bool = True
    # pike / browser / pullmsg，详见 normalize_meituan_mode
    listen_mode: str = "pike"

    @model_validator(mode="before")
    @classmethod
    def _legacy_listen_mode(cls, data: Any) -> Any:
        """老配置的 visible 必须保留“弹窗口”：映射到 browser 并关掉 headless。"""
        if isinstance(data, dict):
            raw = str(data.get("listen_mode") or "").strip().lower()
            if raw in MEITUAN_LEGACY_MODES:
                data = dict(data)
                data["listen_mode"] = MEITUAN_LEGACY_MODES[raw]
                if raw == "visible":
                    data["headless"] = False
        return data

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_meituan_mode(value)


class BilibiliConfig(BaseModel):
    """B站：只要房间号（或直播间链接）就能听弹幕，Cookie 是可选加速项。

    没登录也能收弹幕（官方 web 弹幕协议对游客开放），但登录后 token 更稳、不容易被风控；
    cookie 失效时源会自动按游客鉴权，不用主播手动清空（见 sources/bilibili.py 的 _auth_uid）。
    """

    live_room_id: str = ""
    live_url: str = ""
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    # ws = 有 Cookie 就用登录态（默认）；guest = 强制游客，忽略 Cookie
    listen_mode: str = "ws"

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_bilibili_mode(value)


class KuaishouConfig(BaseModel):
    """快手：填快手号（会拼成 live.kuaishou.com/u/<号>）或整条直播间链接。"""

    live_url: str = ""
    live_room_id: str = ""
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    headless: bool = True
    # web = 无头浏览器（默认）；visible = 可见浏览器（要手动登录 / 过验证时用）
    listen_mode: str = "web"

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_web_mode(value)


class XiaohongshuConfig(BaseModel):
    """小红书：只认完整直播间链接（蒲公英/方舟中控台或直播页），只填号拿不到推送通道。"""

    live_url: str = ""
    # 仅兼容前端那个「直播间」合并输入框：值必须也是链接，只填号会在 sources/xiaohongshu.py 里被明确拒绝
    live_room_id: str = ""
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    headless: bool = True
    # web = 无头浏览器（默认）；visible = 可见浏览器（要手动登录 / 过验证时用）
    listen_mode: str = "web"

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_web_mode(value)


class JdConfig(BaseModel):
    """京东：填直播间链接（lives.jd.com/#/<场次>）或数字场次。"""

    live_url: str = ""
    live_room_id: str = ""
    cookie: str = ""
    cookie_saved_at: float = 0.0
    cookie_expires_at: float = 0.0
    headless: bool = True
    # web = 无头浏览器（默认）；visible = 可见浏览器（要手动登录 / 过验证时用）
    listen_mode: str = "web"

    @field_validator("listen_mode", mode="before")
    @classmethod
    def _listen_mode(cls, value: Any) -> Any:
        return normalize_web_mode(value)


# 已下线的直播源：整节配置丢掉，current 还指着它们的退回 mock，绝不悄悄换别的平台。
# pdd：拼多多（2026-12 下线，老配置里还有与快手合并的 kspdd 节）；
# huya / douyu：虎牙 / 斗鱼（2026-12-17 用户要求去掉）。
RETIRED_SOURCES = ("pdd", "huya", "douyu")


def strip_retired_sources(sources: dict[str, Any]) -> dict[str, Any]:
    """清掉已下线平台的配置节；当前选择若还指着它们就退回 mock。幂等。"""
    for name in RETIRED_SOURCES:
        sources.pop(name, None)
    if str(sources.get("current") or "").strip() in RETIRED_SOURCES:
        sources["current"] = "mock"
    return sources


# 老配置里「快手 / 拼多多」是一个合并源（sources.kspdd + current="kspdd"）。
# 2026-12 拼多多直播源已整体下线：合并节只把快手的字段搬到 sources.kuaishou；
# 合并节里如果填的是拼多多地址，按已下线处理，不再冒充快手。
_KSPDD_FIELDS = ("cookie", "cookie_saved_at", "cookie_expires_at", "live_url", "live_room_id", "headless")


def _looks_like_pdd(text: Any) -> bool:
    low = str(text or "").strip().lower()
    return "pinduoduo" in low or "yangkeduo" in low


def split_legacy_kspdd(sources: dict[str, Any]) -> dict[str, Any]:
    """迁移老 sources.kspdd（只保留快手），并清掉已下线平台（pdd / 虎牙 / 斗鱼）。

    幂等，可反复执行。当前源若还指着 kspdd(拼多多) 或已下线平台一律改回 mock，
    绝不悄悄换成另一个平台去采集；用户升级后自己重新选平台。
    """
    old = sources.pop("kspdd", None)
    current = str(sources.get("current") or "").strip()
    if isinstance(old, dict):
        hint = str(old.get("live_url") or "").strip() or str(old.get("live_room_id") or "").strip()
        if _looks_like_pdd(hint):
            if current == "kspdd":
                sources["current"] = "mock"
        else:
            box = sources.get("kuaishou")
            if not isinstance(box, dict):
                box = sources["kuaishou"] = {}
            for field in _KSPDD_FIELDS:
                value = old.get(field)
                if value in (None, ""):
                    continue
                # 新配置节已经有值就以新值为准（用户后来在界面上填过）
                if box.get(field) in (None, ""):
                    box[field] = value
            if current == "kspdd":
                sources["current"] = "kuaishou"
    elif current == "kspdd":
        sources["current"] = "kuaishou"
    return strip_retired_sources(sources)


# 演示数据源自动造事件的间隔（秒）：界面「直播平台 › 演示数据 › 开始监听」下面那个输入框。
# 0.3 秒已经能看到弹幕刷起来，60 秒够做「慢慢来」的演示；范围外一律夹回来。
MOCK_INTERVAL_DEFAULT = 2.5
MOCK_INTERVAL_MIN = 0.3
MOCK_INTERVAL_MAX = 60.0


def clamp_mock_interval(value: Any) -> float:
    """把界面上填的间隔收成合法值（秒）：非法 / 空值落回默认，越界夹到 0.3..60。"""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return MOCK_INTERVAL_DEFAULT
    if seconds != seconds or seconds <= 0:      # NaN 或 0 / 负数
        return MOCK_INTERVAL_DEFAULT
    return max(MOCK_INTERVAL_MIN, min(MOCK_INTERVAL_MAX, round(seconds, 2)))


class MockConfig(BaseModel):
    """演示数据源：auto_emit=False 时照样连上，但不自动造事件，只接受界面手动发送。"""

    auto_emit: bool = True
    # 自动造事件的时间间隔（秒）：界面改完立即生效，不用重新点「开始监听」。
    interval: float = MOCK_INTERVAL_DEFAULT

    @field_validator("interval", mode="before")
    @classmethod
    def _coerce_interval(cls, value: Any) -> float:
        """间隔护栏：读老库 / PUT 整份配置 / 手改 json 都从这里过一遍。"""
        return clamp_mock_interval(value)


class SourcesConfig(BaseModel):
    current: str = "mock"   # mock | douyin | shipinhao | bilibili | taobao | meituan | kuaishou | xiaohongshu | jd | push
    # 「自动获取 Cookie」拿到登录态之后，要不要留着那个浏览器窗口。
    # 默认 False＝取到就关（老行为）；True 时窗口留着，主播可以接着在里面看/操作，用完自己关。
    # 一个开关管所有平台：抓取器（CookieCapturer）本来就只有一份，逐个平台配只会互相打架。
    keep_login_browser: bool = False
    # 直播源稳定性：长时间无事件视为断流；可选自动切到备用源；礼物长时间无事件时告警
    auto_fallback_enabled: bool = False
    fallback_source: str = ""
    stall_seconds: float = 120.0
    gift_alert_enabled: bool = True
    gift_alert_seconds: float = 300.0
    mock: MockConfig = Field(default_factory=MockConfig)
    douyin: DouyinConfig = Field(default_factory=DouyinConfig)
    shipinhao: ShipinhaoConfig = Field(default_factory=ShipinhaoConfig)
    bilibili: BilibiliConfig = Field(default_factory=BilibiliConfig)
    taobao: TaobaoConfig = Field(default_factory=TaobaoConfig)
    meituan: MeituanConfig = Field(default_factory=MeituanConfig)
    kuaishou: KuaishouConfig = Field(default_factory=KuaishouConfig)
    xiaohongshu: XiaohongshuConfig = Field(default_factory=XiaohongshuConfig)
    jd: JdConfig = Field(default_factory=JdConfig)

    @model_validator(mode="before")
    @classmethod
    def _legacy_kspdd(cls, value: Any) -> Any:
        """老配置里的合并源 sources.kspdd 在这里折成 kuaishou，已下线的 pdd / 虎牙 / 斗鱼配置一并清掉。

        每次建模都要过（不能只在出现 kspdd 时才过）：老库里可能只留下
        current="pdd" / "huya" / "douyu"，不跑这一步就会被额外字段忽略后继续指着已下线的源。
        """
        if isinstance(value, dict):
            return split_legacy_kspdd(dict(value))
        return value


# 2026-11 按用户要求下线的出厂模板原文：新配置不再带，老配置在 _migrate() 里按原文剔掉
# （"欢迎{用户名}来到直播间，想要什么颜色、什么发质问题，打在公屏上，主播一个个给你解答。"
#  ——「什么颜色、什么发质」是护发专属话术，跟通用场景不符）。把文案留在这里只用于迁移比对，
# 别再往 DEFAULT_TEMPLATES 里加回去。
RETIRED_TEMPLATE_LINES = frozenset({
    "欢迎{用户名}来到直播间，想要什么颜色、什么发质问题，打在公屏上，主播一个个给你解答。",
})

DEFAULT_TEMPLATES = {
    "follow": [
        "感谢{用户名}的关注。",
    ],
    "gift": [
        "感谢{用户名}送的{礼物名}，太有心了，主播给你记着。",
    ],
    "like": [
        "谢谢{用户名}的点赞。",
    ],
    "timer": [
        "家人们，现在是{当前时间}，整点福利到了。",
    ],
    "enter": [
        "{用户名}来了。",
    ],
    "fansclub": [
        "感谢{用户名}点亮粉丝团。",
    ],
}

