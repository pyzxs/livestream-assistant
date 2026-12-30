# -*- coding: UTF-8 -*-
"""配置模型分片：TTS 音色（由 models 包统一导出）。"""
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


# ── TTS ──
class VoiceItem(BaseModel):
    """GPT-SoVITS / 复刻音色条目。"""

    name: str = ""
    reference_audio: str = ""
    text_lang: str = "中英混合"
    reference_lang: str = "中英混合"


class TTSServiceConfig(BaseModel):
    voice: str = ""
    # 通用
    rate: str = "+0%"
    volume: str = "+0%"
    speed_ratio: float = 1.0
    volume_scale: float = 1.0
    is_stream: int = 0
    # 火山（豆包）
    appid: str = ""
    access_token: str = ""
    cluster: str = "volcano_tts"
    emotion: str = ""
    # ChatTTS
    server_url: str = "http://127.0.0.1:9880/tts"
    temperature: float = 0.1
    top_p: float = 0.701
    top_k: int = 20
    refine_max_new_token: int = 384
    infer_max_new_token: int = 2048
    text_seed: int = 42
    skip_refine: int = 1
    custom_voice: int = 0
    # ChatTTS 原生语速：1~10，5 = 正常；全局 tts.speed 仍会在合成后用 ffmpeg 再处理
    speed: int = 5
    # MOSS-TTS
    reference_audio_dir: str = ""
    do_sample: bool = False
    seed: int = 0
    # Index TTS / 云端
    api_url: str = "http://127.0.0.1:7880"
    voice_directory: str = ""
    inference_mode: str = "普通推理"
    # 云算力（SSH + 端口映射）
    ssh_host: str = ""
    ssh_user: str = "root"
    ssh_password: str = ""
    ssh_command: str = ""
    local_port: int = 7880
    remote_port: int = 7880
    tunnel_enabled: bool = False
    # VoxCPM2
    mode: str = "auto"
    prompt_text: str = ""
    cfg_value: float = 2.0
    inference_timesteps: int = 10
    dit_steps: int = 10
    DoNormalizeText: bool = True
    DoDenoisePromptAudio: bool = False
    # GPT-SoVITS
    model_directory: str = ""
    current_model: str = ""
    reference_text: str = ""
    text_lang: str = "中英混合"
    reference_lang: str = "中英混合"
    cut_method: str = "cut5"
    # 阿里语音
    language: str = "中文"
    dialect: str = "无"
    clone_name: str = ""
    clone_audio_url: str = ""
    # 音色列表（Index / GPT-SoVITS / MOSS 克隆）
    voices: list[VoiceItem] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("voices", mode="before")
    @classmethod
    def _voices(cls, value: Any) -> Any:
        return value or []


class VoiceSwitchConfig(BaseModel):
    enabled: bool = False
    interval: int = 2
    voices: list[str] = Field(default_factory=list)

    @field_validator("voices", mode="before")
    @classmethod
    def _voices(cls, value: Any) -> Any:
        return value or []


def _default_services() -> dict[str, TTSServiceConfig]:
    return {
        "edge_tts": TTSServiceConfig(voice="zh-CN-XiaoxiaoNeural"),
        "volcengine": TTSServiceConfig(
            voice="zh_female_vv_uranus_bigtts", cluster="volcano_tts",
        ),
        "aliyun": TTSServiceConfig(
            voice="Cherry", api_url="https://dashscope.aliyuncs.com/api/v1",
            extra={"model": "qwen-audio-3.0-tts-flash"},
        ),
        "chattts": TTSServiceConfig(
            server_url="http://127.0.0.1:9880/tts", voice_directory="tts/chattts",
        ),
        "moss_tts": TTSServiceConfig(
            server_url="http://localhost:9880", voice="Junhao",
            reference_audio_dir="tts/moss_tts",
            extra={"builtin_voices": ["Junhao", "Lingyu", "Xiaoyu", "Trump", "Ava"]},
        ),
        "index_tts": TTSServiceConfig(
            api_url="http://127.0.0.1:7880", voice_directory="tts/index-tts/prompts",
        ),
        "index_tts_cloud": TTSServiceConfig(
            api_url="http://localhost:7880", local_port=7880, remote_port=7880,
            voice_directory="tts/index-tts/prompts",
        ),
        "voxcpm2": TTSServiceConfig(
            server_url="http://localhost:8808", mode="auto",
            reference_audio_dir="tts/voxcpm2",
        ),
        "gpt_sovits": TTSServiceConfig(
            server_url="http://127.0.0.1:9880", model_directory="tts/GPT-SoVITS",
        ),
        # Kokoro：82M 小模型，CPU 能跑，走 OpenAI 兼容 /v1/audio/speech；
        # 音色是内置角色 id 或服务端克隆音色 id（形如 z_clone_laowang，在 kokoro-uiapi
        # 网页上传 wav 生成，列表由 GET /voices 拉取，客户端不需要参考音频目录）。
        # 默认地址按 kokoro-uiapi 的常见本机端口 5066 填写；
        # 换成社区版 Kokoro-FastAPI 时把端口改成 8880 即可，接口形状一样。
        "kokoro": TTSServiceConfig(
            server_url="http://127.0.0.1:5066", voice="zf_xiaoxiao",
            extra={"speed": 1.0, "response_format": "wav"},
        ),
        # OpenAI 兼容云端：一次 POST {服务地址}/audio/speech 就出声。
        # 地址留空 = 没配；模型名 / 密钥 / 参考音色都走 extra
        # （voice_list 里有候选才有下拉，参考音色用 prompt_audio_url + prompt_text）。
        "openai_tts": TTSServiceConfig(
            server_url="", voice="alloy",
            extra={
                "model": "", "api_key": "", "response_format": "mp3",
                "prompt_audio_url": "", "prompt_text": "", "voice_list": "",
            },
        ),
        # 硅基流动（SiliconFlow）云端：地址/模型都给官方默认值（留空也能用），
        # 用户只要把控制台的 Key 粘进来就能合成；voice 是「模型名:音色名」。
        # 详见 utils/tts/siliconflow_tts.py
        "siliconflow_tts": TTSServiceConfig(
            server_url="https://api.siliconflow.cn/v1",
            voice="FunAudioLLM/CosyVoice2-0.5B:alex",
            extra={
                "model": "FunAudioLLM/CosyVoice2-0.5B", "api_key": "",
                "response_format": "mp3", "sample_rate": "", "gain": "",
                "voice_list": "",
            },
        ),
        # 自定义服务：出厂不填地址（填了错的默认值反而让人以为「已经配好了」），
        # 其它字段先给一套最常见的形状，用户只改地址就能对接大多数网关。
        "custom": TTSServiceConfig(
            server_url="", voice="",
            extra={
                "method": "POST", "body_type": "json",
                "text_field": "text", "voice_field": "voice",
                "params": "", "headers": "", "voice_list": "",
            },
        ),
    }


class TTSChannel(BaseModel):
    """一条 TTS 通道：一个引擎/端口 + 音色。播报按目标音色路由到能念它的通道。"""

    id: str = ""
    name: str = ""
    service: str = "moss_tts"
    mode: str = "local"    # local | cloud：只影响详情页的服务候选（云端引擎 / 本地引擎）
    url: str = ""          # 可选：覆盖该服务的 server_url / api_url（MOSS 多端口就靠它）
    voice: str = ""        # 可选：覆盖服务配置里的音色
    enabled: bool = True
    # 这条通道同时能接几条合成（同机多进程/多并发实例时调大；默认 1 = 一条一条来）。
    concurrency: int = 1
    # 历史「主通道」标记：播报队列按目标音色路由、同音色多通道按健康度/空闲度挑，
    # 不再让这个标记抢位。只保留字段，别拿它排顺序。
    primary: bool = False


class TTSConfig(BaseModel):
    enabled: bool = True
    current_service: str = "edge_tts"
    voice: str = "zh-CN-XiaoxiaoNeural"
    mode: str = "local"                       # local | cloud
    cloud_service: str = "index_tts_cloud"
    # 1.2 倍：合成后由 ffmpeg atempo 加速，比拖长播放更快出下一句（2026-11 调速）
    speed: float = 1.2
    # 回复专用引擎（AI 回复 / 关键词回复）：留空跟随上面的全局引擎。
    # 填 edge_tts / aliyun 这类云端引擎可以让「回复」合成更快，话术轮播仍用全局的克隆音色；
    # 音色用所选服务自己配置的 voice（不填就按该服务的默认音色）。
    reply_service: str = ""
    # 并行预取条数（1~3）：播这一条时同时合成后面几条。MOSS 等本地引擎可以在
    # 不同端口启动多个实例（server_url 用逗号/换行分隔），把这里调到 2~3 才能真正并行；
    # 单实例保持 1，避免同一个服务排队反而更慢。
    prefetch: int = 1
    # 多通道池：每条 = 一个 TTS（引擎/端口/音色），启用后所有播报按顺序轮询。
    # 空列表 = 老行为（全局引擎 + reply_service 分流）。
    channels: list[TTSChannel] = Field(default_factory=list)
    volume: float = 1.0
    services: dict[str, TTSServiceConfig] = Field(default_factory=_default_services)
    voice_switch: VoiceSwitchConfig = Field(default_factory=VoiceSwitchConfig)

    @model_validator(mode="after")
    def _single_primary_channel(self) -> "TTSConfig":
        """主通道只能有一条：手改配置文件写了两条时，保留第一条，其余清掉。"""
        seen = False
        for channel in self.channels:
            if not getattr(channel, "primary", False):
                continue
            if seen:
                channel.primary = False
            else:
                seen = True
        return self

    @field_validator("services", mode="before")
    @classmethod
    def _merge_services(cls, value: Any) -> Any:
        merged = _default_services()
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, dict):
                    merged[key] = TTSServiceConfig.model_validate(item)
                elif isinstance(item, TTSServiceConfig):
                    merged[key] = item
        return merged


# ── 关键词 / 礼物视频动作的显示方式 + 入场转场（2026-12-26 用户）──
# 显示方式："" = 跟随全局 video_sync.video_frame；其余三档和「直播间」顶栏「视频素材」同义。
# 转场 key 与 gui/src/lib/fxModel.js 的 TRANS_PRESETS 一一对应（none = 直接切）。
# 两边各有一份表（后端校验 / 前端下拉），加效果时一起改。
VIDEO_FRAME_OVERRIDES = ("", "full", "contain", "avatar")
VIDEO_TRANS_KEYS = (
    "none", "fade", "zoomin", "zoomout", "left", "right", "up", "down", "corner",
    "spin", "spinin", "flipx", "flipy", "bounce", "drop", "swing", "blur", "gray",
    "flash",
)


def video_frame_override(value: Any) -> str:
    """视频动作自己的显示方式：空串 = 跟随全局，脏值也回落到跟随全局。"""
    text = str(value or "").strip().lower()
    return text if text in VIDEO_FRAME_OVERRIDES else ""


def video_transition_key(value: Any) -> str:
    """视频动作的入场转场；认不出的 key 一律当「无」，不让窗口套一个不存在的动画。"""
    text = str(value or "").strip().lower()
    return text if text in VIDEO_TRANS_KEYS else "none"


