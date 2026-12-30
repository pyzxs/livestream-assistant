# -*- coding: UTF-8 -*-
"""阿里云百炼 DashScope Qwen TTS：多模态生成接口，返回音频链接或 base64。"""
from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, fetch_audio, join_url, post_json

DEFAULT_API_URL = "https://dashscope.aliyuncs.com/api/v1"
DEFAULT_MODEL = "qwen-audio-3.0-tts-flash"
GENERATION_PATH = "/services/aigc/multimodal-generation/generation"
# 声音复刻：新接口 input.action=create_voice + input.audio，官方支持公网 URL 与 Base64
# Data URI（本地 wav 直接转 base64 提交，不用先传到公网）。老接口 action=create + url
# 只认公网地址、官方标注「将逐步废弃」，这里保留兜底，老账号/老域名照样能用。
CLONE_PATH = "/services/audio/tts/customization"
ENROLLMENT_PATH = "/services/audio/voice/enrollment"
CLONE_MODEL = "voice-enrollment"
# 阿里要求参考音频 10MB 以内；按后缀给 data URI 选 MIME
CLONE_MAX_BYTES = 10 * 1024 * 1024
CLONE_MIME: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}

# 内置音色：键为 DashScope 音色 ID，值为界面显示名
ALIYUN_VOICES: dict[str, str] = {
    "Cherry": "芊悦·女",
    "Serena": "苏瑶·女",
    "Ethan": "晨煦·男",
    "Chelsie": "千雪·女",
    "Nofish": "不吃鱼·男",
    "Jennifer": "詹妮弗·女",
    "Ryan": "甜茶·男",
    "Katerina": "卡捷琳娜·女",
    "Elias": "墨讲师·男",
    "Jada": "阿珍·女",
    "Dylan": "晓东·北京·男",
    "Li": "南京-老李·男",
    "Marcus": "陕西-秦川·男",
    "Roy": "闽南-阿杰·男",
    "Peter": "天津-李彼得·男",
    "Sunny": "四川-晴儿·女",
    "Eric": "四川-程川·男",
    "Rocky": "粤语-阿强·男",
    "Kiki": "粤语-阿清·女",
}


def clone_prefix(name: str) -> str:
    """复刻音色的名称前缀：阿里只允许英文字母与数字，且不超过 10 个字符。"""
    raw = "".join(ch for ch in str(name or "") if ch.isascii() and ch.isalnum())
    return (raw or "voice")[:10]


def audio_data_uri(path: Path) -> str:
    """把本机参考音频读成 data:audio/...;base64,...（阿里 HTTP 接口直接收这个）。"""
    try:
        size = path.stat().st_size
        data = path.read_bytes()
    except OSError as exc:
        raise TTSError(f"读取参考音频失败（{path}）：{exc}") from exc
    if not data:
        raise TTSError(f"参考音频是空文件：{path}")
    if size > CLONE_MAX_BYTES:
        raise TTSError(
            f"参考音频 {size / 1024 / 1024:.1f}MB 超过 10MB，请先截成 10~30 秒的清晰人声再复刻"
        )
    mime = CLONE_MIME.get(path.suffix.lower(), "audio/wav")
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


class AliyunTTS(TTSEngine):
    """阿里云百炼 Qwen TTS。

    POST {api_url}/services/aigc/multimodal-generation/generation
    body: {model, input: {text, voice, instructions}, parameters: {instructions}}
    响应兼容 output.audio.url / output.audio.data / output.audio.voice 三种形态。
    clone_name 非空时先做音色复刻（POST /services/audio/tts/customization，input.audio 支持
    公网 URL 与本机 wav 的 Base64 Data URI），拿到音色 ID 再用它合成。
    """

    name = "aliyun"
    label = "阿里语音"

    def __init__(self, cfg) -> None:
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None
        self._clone_voice: str = ""

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
        return self._client

    def _api_key(self, params: dict[str, Any]) -> str:
        extra = params.get("extra") or {}
        key = os.environ.get("DASHSCOPE_API_KEY", "").strip() or str(extra.get("api_key") or "").strip()
        if not key:
            raise TTSError("未配置阿里语音 API Key（环境变量 DASHSCOPE_API_KEY）")
        return key

    def _model(self, params: dict[str, Any]) -> str:
        extra = params.get("extra") or {}
        return str(extra.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL

    def _instruction(self, params: dict[str, Any]) -> str:
        parts: list[str] = []
        language = str(params.get("language") or "").strip()
        dialect = str(params.get("dialect") or "").strip()
        emotion = str(params.get("emotion") or "").strip()
        if language:
            parts.append(f"请使用{language}播报")
        if dialect and dialect not in ("无", "none", "None", "-"):
            parts.append(f"方言口音：{dialect}")
        if emotion:
            parts.append(f"情绪：{emotion}")
        return "；".join(parts)

    # ── 声音复刻（参考音频可以是公网 URL，也可以是本机 wav 转 Base64） ──
    def clone_dirs(self, params: dict[str, Any]) -> list[Path]:
        """参考音频可能落的位置：配置里的音色目录 + data/音色/aliyun。"""
        from src.config import DATA_DIR, VOICE_DIR

        dirs: list[Path] = []
        extra = params.get("extra") or {}
        for value in (params.get("voice_directory"), params.get("reference_audio_dir"),
                      extra.get("clone_audio_dir")):
            text = str(value or "").strip()
            if not text:
                continue
            path = Path(text)
            dirs.append(path if path.is_absolute() else Path(DATA_DIR) / path)
        dirs.append(Path(VOICE_DIR) / self.name)
        return dirs

    def _resolve_audio_path(self, value: str, directory: Path | None = None) -> Path | None:
        """把「URL 之外」的参考音频定位成本机文件（相对路径按 data 目录解析）。"""
        from src.config import DATA_DIR

        text = str(value or "").strip()
        if not text:
            return None
        direct = Path(text)
        candidates = [direct if direct.is_absolute() else Path(DATA_DIR) / text]
        if directory is not None:
            candidates.append(Path(directory) / text)
            candidates.append(Path(directory) / (Path(text).stem + ".wav"))
        for path in candidates:
            if path.is_file() and path.suffix.lower() in CLONE_MIME:
                return path
        return None

    def clone_audio_source(self, params: dict[str, Any]) -> tuple[str, str]:
        """定位参考音频，返回 (交给阿里的 audio 值, 给界面看的来源说明)。

        顺序：clone_audio_url（公网 URL 或本机文件）→ clone_audio_file（本机文件）
        → 音色目录里按「当前音色名 / 复刻名称」找同名 wav。
        """
        extra = params.get("extra") or {}
        for key in ("clone_audio_url", "clone_audio_file"):
            value = str(params.get(key) or extra.get(key) or "").strip()
            if not value:
                continue
            if value.lower().startswith(("http://", "https://")):
                return value, value
            path = self._resolve_audio_path(value)
            if path is not None:
                return audio_data_uri(path), str(path)
        names = (str(params.get("voice") or "").strip(), str(params.get("clone_name") or "").strip())
        for name in names:
            if not name:
                continue
            for directory in self.clone_dirs(params):
                path = self._resolve_audio_path(name, directory)
                if path is not None:
                    return audio_data_uri(path), str(path)
        raise TTSError(
            "阿里语音声音复刻需要参考音频：请到「AI 语音 → 克隆音色文件」上传一段 .wav（10MB 以内），"
            "或在服务参数里填写公网可访问的「参考音频URL」"
        )

    async def enroll_voice(self, name: str, audio: str, model: str, base: str,
                           headers: dict[str, str]) -> str:
        """创建复刻音色并返回阿里侧音色 ID；新接口不可用时退回老接口（仅公网 URL）。"""
        prefix = clone_prefix(name)
        payload = {
            "model": CLONE_MODEL,
            "input": {"action": "create_voice", "target_model": model, "prefix": prefix, "audio": audio},
        }
        try:
            resp = await post_json(
                self._http(), join_url(base, CLONE_PATH), payload,
                f"{self.label} 音色复刻", headers=headers
            )
        except TTSError as exc:
            if not audio.lower().startswith(("http://", "https://")):
                raise
            logger.warning(f"{self.label} 新版复刻接口不可用（{exc}），改用老接口重试")
            legacy = {
                "model": model,
                "input": {"action": "create", "target_model": model, "prefix": prefix, "url": audio},
            }
            resp = await post_json(
                self._http(), join_url(base, ENROLLMENT_PATH), legacy,
                f"{self.label} 音色复刻", headers=headers
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise TTSError(f"{self.label} 音色复刻返回非 JSON：{resp.text[:200]}") from exc
        output = data.get("output") if isinstance(data, dict) else None
        output = output if isinstance(output, dict) else {}
        voice_id = str(output.get("voice") or output.get("voice_id") or output.get("id") or "").strip()
        if not voice_id:
            raise TTSError(f"{self.label} 音色复刻未返回音色 ID：{str(data)[:200]}")
        logger.info(f"{self.label} 已创建复刻音色 {prefix} -> {voice_id}")
        return voice_id

    async def clone(self, name: str, params: dict[str, Any] | None = None,
                    audio_url: str = "", audio_file: str = "") -> dict[str, Any]:
        """界面「复刻音色」入口：本机 wav 自动转 Base64，返回 voice_id/来源/前缀。"""
        box = dict(params or {})
        if audio_url:
            box["clone_audio_url"] = audio_url
        if audio_file:
            box["clone_audio_file"] = audio_file
        key = self._api_key(box)
        model = self._model(box)
        base = str(box.get("api_url") or DEFAULT_API_URL).strip() or DEFAULT_API_URL
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        audio, source = self.clone_audio_source(box)
        voice_id = await self.enroll_voice(name, audio, model, base, headers)
        self._clone_voice = voice_id
        return {"voice_id": voice_id, "source": source, "prefix": clone_prefix(name), "model": model}

    async def _clone_voice_id(
        self, params: dict[str, Any], headers: dict[str, str], model: str, base: str
    ) -> str:
        extra = params.get("extra") or {}
        cached = str(extra.get("clone_voice_id") or "").strip()
        if cached:
            return cached
        if self._clone_voice:
            return self._clone_voice
        audio, source = self.clone_audio_source(params)
        name = str(params.get("clone_name") or "").strip() or "voice"
        voice_id = await self.enroll_voice(name, audio, model, base, headers)
        self._clone_voice = voice_id
        logger.info(f"{self.label} 复刻音色来源：{source}")
        return voice_id

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        key = self._api_key(params)
        model = self._model(params)
        base = str(params.get("api_url") or DEFAULT_API_URL).strip() or DEFAULT_API_URL
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        chosen = (voice or str(params.get("voice") or "")).strip() or "Cherry"
        if str(params.get("clone_name") or "").strip():
            chosen = await self._clone_voice_id(params, headers, model, base)
        elif chosen not in ALIYUN_VOICES:
            logger.debug(f"阿里语音使用自定义音色 ID：{chosen}")
        body: dict[str, Any] = {"model": model, "input": {"text": spoken, "voice": chosen}}
        instruction = self._instruction(params)
        if instruction:
            body["input"]["instructions"] = instruction
            body["parameters"] = {"instructions": instruction}
        resp = await post_json(
            self._http(), join_url(base, GENERATION_PATH), body, self.label, headers=headers
        )
        return await fetch_audio(self._http(), resp)
