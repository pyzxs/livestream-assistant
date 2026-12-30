# -*- coding: UTF-8 -*-
"""配置模型分片：数字人（由 models 包统一导出）。"""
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

from .base import DEFAULT_DIGITAL_HUMAN_PROVIDER, DH_STREAM_MODES, DIGITAL_HUMAN_PROVIDERS, DigitalHumanCustomProvider, _default_dh_services, dh_provider_meta


class DigitalHumanServiceConfig(BaseModel):
    """一个数字人服务商的连接配置（= 界面右栏那几格，按 provider 的 fields 决定显示哪些）。

    字段是「各家超集」：实时型（LiveTalking / Vidu）只用 server_url + avatar_id + api_key + model；
    离线渲染型（Duix / LatentSync / Sonic / EchoMimic / Hallo3 / AniPortrait）还要参考图 / 参考视频 /
    服务的数据目录 / 英文画面描述，具体显示哪几格由 provider 的 fields 决定。
    """

    enabled: bool = False
    server_url: str = ""
    avatar_id: str = ""
    # 2026-11-28 用户：「数字人名称」——形象起个名（试一句默认读「{名称}向你问好」）。
    # 必须声明成字段：model_config 是 extra="ignore"，不声明的话保存时会直接被丢掉。
    avatar_name: str = ""
    api_key: str = ""
    model: str = ""
    # 参考图（人像）/ 参考视频（口播底片 / 模特视频）：填本地绝对路径，原样交给引擎
    ref_image: str = ""
    ref_video: str = ""
    # Duix 这类「服务进程只能看自己挂载目录」的引擎：素材要写进这个宿主目录
    data_dir: str = ""
    # Hallo3 这类要文字提示词的引擎（官方只吃英文）
    prompt: str = ""
    # 传输类型（画面通道，2026-12 用户：「也增加一个传输类型下拉框，支持 mjpeg 和 webRTC」）：
    #   ""       —— 跟随这家服务商的出厂默认（DIGITAL_HUMAN_PROVIDERS[key]["stream"]）；
    #   "mjpeg"  —— 引擎渲染一条会话、编码成 JPEG，客户端集中分发给所有窗口（要 --output mjpeg 启动）；
    #   "webrtc" —— 一个页面一条 PeerConnection（LiveTalking 的默认启动方式）。
    # 同一个引擎换个启动参数就得换通道，所以这里是「配置」而不是元数据：界面改完立刻生效，
    # 不用改代码，也不用重启客户端。
    stream: str = ""

    model_config = {"extra": "ignore"}

    @field_validator("server_url", "avatar_id", "avatar_name", "api_key", "model", "ref_image", "ref_video",
                     "data_dir", "prompt", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return str(value or "").strip()

    @field_validator("stream", mode="before")
    @classmethod
    def _stream(cls, value: Any) -> str:
        """只认 mjpeg / webrtc；留空（老配置没这个键 / 手填错）都按「跟随服务商默认」。

        老配置读进来一律是 ""，所以行为完全不变——LiveTalking 还是 WebRTC、
        直播数字人还是 MJPEG，只有用户在界面上主动选过才写死。
        """
        text = str(value or "").strip().lower()
        return text if text in DH_STREAM_MODES else ""


# ── 数字人（LiveTalking / Vidu） ──
class DigitalHumanConfig(BaseModel):
    """数字人：把播报的音频交给数字人服务商，数字人对着音频动嘴，声音也从它那边出。

    关着的时候一切老样子（本机播放器出声）。打开后播报队列里的每一条 wav 都发给
    `provider` 指定的那一家（本地 LiveTalking / 云端 Vidu），画面在「绿幕窗口」里拉回来，
    直播伴侣照旧按绿幕抠像。
    """

    enabled: bool = False
    # 当前用哪一家：只能有一家生效（界面「启用服务商」就是在改它 + 各家的 enabled）
    provider: str = DEFAULT_DIGITAL_HUMAN_PROVIDER
    # 2026-11-28 用户：云端按分钟计费——说完最后一句后空闲 N 秒就挂断会话，
    # 下次播报再重建（0 = 不自动挂断，一直挂着）
    # 2026-12 省钱：云端「连线即计费」（Vidu 1 积分/秒 ≈ ¥0.03/秒），空闲一秒就多花一秒的钱。
    # 2026-12-06 用户拍板「默认 15 秒」：比 30 秒省、又不会像 5 秒那样每句之间都断
    # （断一次要重建会话 5~15 秒 + 窗口重新入会 1~3 秒，画面开头就空着）。
    # 老配置里仍是旧默认值（60 / 30 / 5）的由 migrate_idle_default() 一次性升级。
    remote_idle_seconds: float = 15.0
    # 各家的连接配置；出厂就把已知服务商补齐，界面左栏永远能列出全部
    services: dict[str, DigitalHumanServiceConfig] = Field(default_factory=dict)
    # 用户自己加的数字人服务商（底部「+ 添加」），按 LiveTalking 协议接
    custom_providers: list[DigitalHumanCustomProvider] = Field(default_factory=list)
    # 预合成：先把要念的话生成成数字人 mp4 存进缓存，直播时直接播片，不吃 GPU 实时推理。
    # 关掉就是实时模式（每句话现推给 LiveTalking，GPU 跟得上就没延迟）。
    preset_enabled: bool = True
    # 录制数字人视频缓存（界面上的开关名，2026-12 用户：「加一个开关，如果开启，录制数字人视频缓存」；
    # 之前叫「播报后自动存缓存」）：实时口播这一遍顺手录下来转成缓存 mp4，
    # 下一次同一句话直接播片、不再跑口型同步。只管「录不录」，与 preset_enabled（播的时候先找现成片）
    # 解耦——关掉预合成优先仍然可以继续攒缓存。只要能拿到录像就会录（见下面的 record_dir：没填也能取）。
    auto_cache: bool = True
    # LiveTalking 的录制目录（它自己的 data/record），**可选**。
    # 留空：客户端用 `GET /record/<会话id>` 把录像拉回 data/cache/video（2026-12 起默认这条，
    # 因为 LiveTalking 的 app.py 根本没有 --record_path 这种参数，录像位置写死在它自己目录下）。
    # 填了：就优先读本机那个目录里的 <会话id>.mp4，省一次 HTTP 往返。
    # 只在 record_source = provider（让服务商录）时才用得上。
    record_dir: str = ""
    # 缓存片从哪来（2026-12 用户：「统一本地录制存储缓存」）：
    #   local    —— 绿幕窗口自己用 MediaRecorder 录 #dh 的画面，客户端拿原 wav 混音、
    #               按 is_speaking 裁掉片头待机帧。谁都能用（含 Vidu 这类不给录像的云端），
    #               不占服务商的会话录制、也不会串别人的那一段。
    #   provider —— 老路：调 LiveTalking 的 /record 让它录，客户端再用 /record/<会话id> 取回。
    #               只有 LiveTalking 系支持；保留它是为了出问题时能一键退回。
    record_source: str = "local"
    # 预合成一条最长等多久（秒）：GPU 慢 / 句子长时录制时间会拉长，超时就放弃这条缓存
    record_timeout: float = 90.0
    # 调 LiveTalking 的 HTTP 超时（秒）：地址不通时要快点报错，不能把播报队列卡住
    timeout: float = 5.0
    # 数字人窗口（绿幕窗口）的尺寸：竖屏直播常用 720×1280
    window_width: int = 720
    window_height: int = 1280
    # 数字人在画布里的位置 / 缩放（2026-12 用户：预览里四角能拖、能缩放）：
    # x/y 是相对画布中心的百分比（-100 ~ 100），scale 是 0.2 ~ 3.0 的倍数。
    # 绿幕窗口和「数字人页 › 预览」都按这三个值做 CSS transform，播出去的画面和预览一致。
    view_x: float = 0.0
    view_y: float = 0.0
    view_scale: float = 1.0
    # 2026-12-03 用户：「让位 / 念完即停 把配置和后端代码也都去掉」——
    # 原来的 digital_human.stop_with_speech / pause_during_video 两个字段已删：
    #   · stop_with_speech 其实没有后端消费者（播放器那边的念完即停是 video_sync.stop_with_speech）；
    #   · pause_during_video 关掉只会让数字人「白吃 GPU」被视频盖住，行为固定成「视频占画面就让位」。
    # 老配置里还写着这两个键也没关系：model_config 是 extra="ignore"，读出来直接丢掉。

    @model_validator(mode="before")
    @classmethod
    def _migrate_providers(cls, value: Any) -> Any:
        """老配置（server_url / avatar_id 直接挂在 digital_human 上）搬进 services.live_talking。

        这是唯一一次搬运：之后地址 / 形象只存在于 services 里，避免两份真源互相覆盖。
        """
        raw = dict(value) if isinstance(value, dict) else {}
        stored = raw.get("services")
        stored = dict(stored) if isinstance(stored, dict) else {}
        # 旧配置迁移：weigou_avatar → livestream_avatar
        if "weigou_avatar" in stored:
            stored.setdefault("livestream_avatar", stored.pop("weigou_avatar"))
        legacy_url = raw.pop("server_url", "")
        legacy_avatar = raw.pop("avatar_id", "")
        if legacy_url or legacy_avatar:
            item = dict(stored.get("live_talking") or {})
            item.setdefault("server_url", legacy_url or "")
            item.setdefault("avatar_id", legacy_avatar or "")
            item["enabled"] = True
            stored["live_talking"] = item
        merged: dict[str, Any] = {}
        for key, defaults in _default_dh_services().items():
            item = dict(stored.get(key) or {})
            merged[key] = {**defaults, **{k: v for k, v in item.items() if v is not None}}
        # 手改配置塞进来的未知服务商也别丢（不认它，但别把里面填过的密钥抹掉）
        for key, item in stored.items():
            if key not in merged and isinstance(item, dict):
                merged[key] = item
        # 直播数字人（改造版引擎）出厂默认就是 8011；旧路径曾把它写成 live_talking 的 8010，
        # 这里把「恰好是旧默认 8010」的掰回 8011：只认这个精确值，用户填了别的地址
        # （比如远端机器）一律不动。
        livestream_avatar = merged.get("livestream_avatar")
        if isinstance(livestream_avatar, dict):
            url = str(livestream_avatar.get("server_url") or "").strip().rstrip("/")
            if url == "http://127.0.0.1:8010":
                livestream_avatar["server_url"] = "http://127.0.0.1:8011"
        # 清掉出厂那份「幽灵启用」：老版本把 live_talking 的 enabled 默认写成 true，用户只是登录过
        # 一次就落进了配置文件，升级 / 重装上来会一直顶着「当前使用」+ 开关是开的（2026-12 用户：
        # 「首次进入数字人设置，应该所有的服务上都是未启用状态的」）。
        # 只在「一眼就是出厂默认、从没人动过」时清：只开了它一家、字段全等于出厂值、也没勾
        # digital_human.enabled（真点过『启用服务商』的话 toggleProvider 会把两处一起写上）。
        switched = {k for k, v in merged.items() if isinstance(v, dict) and v.get("enabled")}
        if not raw.get("enabled") and switched == {DEFAULT_DIGITAL_HUMAN_PROVIDER}:
            phantom = dict(merged[DEFAULT_DIGITAL_HUMAN_PROVIDER])
            base = _default_dh_services()[DEFAULT_DIGITAL_HUMAN_PROVIDER]
            untouched = all(
                str(phantom.get(f) or "") == str(base.get(f) or "")
                for f in (
                    "server_url", "avatar_id", "avatar_name", "api_key",
                    "model", "ref_image", "ref_video", "data_dir", "prompt",
                )
            )
            if untouched:
                phantom["enabled"] = False
                merged[DEFAULT_DIGITAL_HUMAN_PROVIDER] = phantom
        raw["services"] = merged
        custom_keys = {
            str((p or {}).get("key") or "").strip()
            for p in (raw.get("custom_providers") or []) if isinstance(p, dict)
        }
        name = str(raw.get("provider") or "").strip()
        raw["provider"] = name if (name in DIGITAL_HUMAN_PROVIDERS or name in custom_keys) else DEFAULT_DIGITAL_HUMAN_PROVIDER
        return raw

    # ── 取某一家 / 当前这一家的配置 ──
    def service(self, key: str | None = None) -> DigitalHumanServiceConfig:
        name = str(key or "").strip() or self.provider
        found = self.services.get(name)
        if found is None:
            found = DigitalHumanServiceConfig(**_default_dh_services().get(name) or {})
        return found

    def active_service(self) -> DigitalHumanServiceConfig:
        return self.service(self.provider)

    def caps(self, key: str | None = None) -> dict[str, Any]:
        """这家服务商能干什么（界面 / 后端共用一份）。"""
        meta = dh_provider_meta(self, str(key or self.provider).strip())
        return dict(meta.get("caps") or {})

    @field_validator("record_source", mode="before")
    @classmethod
    def _record_source(cls, value: Any) -> str:
        """只认 local / provider；老配置没这个键、或手填错的都按 local（2026-12 起默认本地录）。"""
        text = str(value or "").strip().lower()
        return text if text in ("local", "provider") else "local"

    @field_validator("view_scale", mode="before")
    @classmethod
    def _view_scale(cls, value: Any) -> float:
        try:
            scale = float(value)
        except (TypeError, ValueError):
            return 1.0
        return max(0.2, min(3.0, scale))

    @field_validator("view_x", "view_y", mode="before")
    @classmethod
    def _view_pos(cls, value: Any) -> float:
        try:
            pos = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(-100.0, min(100.0, pos))

