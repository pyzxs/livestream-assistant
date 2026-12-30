# -*- coding: UTF-8 -*-
"""OpenAI 兼容云端 TTS 引擎（第三方网关 / 自建服务都行）。

协议就是 OpenAI 的那一套，一次 POST 出声：

    POST {服务地址}/audio/speech
    Header: Authorization: Bearer <API Key>
    Body:   {"model": "Step-Audio-TTS-3B", "input": "要念的字", "voice": "alloy",
             "response_format": "mp3",
             "prompt_audio_url": "参考音频地址（可选，模型模仿它的音色/语调）",
             "prompt_text": "参考音频对应的文本（可选）"}
    回包:   audio/* 字节（也认 JSON 里带 base64 或音频外链，交给 fetch_audio）

为什么单独开一个引擎而不是让用户用「自定义服务」：
自定义服务只能改字段名，**发不出 prompt_audio_url / prompt_text 这种参考音色参数**，
也没有「模型名称」这一格。而云端 TTS 现在基本都是这套形状（moark、硅基流动、
自建 vLLM-TTS…），所以把它做成一个正经服务商：服务地址 + Key + 模型名称 + 参考音色
四格就够，其余交给默认值。

三格都在 extra 里（不新增配置字段，老配置原样兼容）：
- extra.model            模型名称
- extra.api_key          API Key（留空则读环境变量 OPENAI_TTS_API_KEY，再不行报错）
- extra.prompt_audio_url 参考音色：参考音频地址（本机文件也行，自动转 data URI）
- extra.prompt_text      参考音色：参考音频对应的文本
- extra.voice_list       音色候选（逗号分隔），只影响界面下拉，不影响请求
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

import httpx

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, fetch_audio, join_url

SPEECH_PATH = "/audio/speech"
DEFAULT_FORMAT = "mp3"
# 参考音频转 data URI 的体积上限：再大就别塞进请求体了，让用户改用外链
REF_MAX_BYTES = 10 * 1024 * 1024
_API_KEY_ENV = "OPENAI_TTS_API_KEY"
_MIME = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
    ".flac": "audio/flac", ".ogg": "audio/ogg", ".opus": "audio/opus",
}


def reference_audio(value: str) -> str:
    """参考音频：http(s) 原样返回；本机文件转 data URI；空串返回空。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://", "data:")):
        return raw
    path = Path(raw)
    if not path.is_file():
        return ""
    try:
        if path.stat().st_size > REF_MAX_BYTES:
            raise TTSError(f"参考音频太大（超过 {REF_MAX_BYTES // 1024 // 1024}MB）：{path}")
        data = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as exc:
        raise TTSError(f"读参考音频失败：{exc}") from exc
    mime = _MIME.get(path.suffix.lower(), "audio/wav")
    return f"data:{mime};base64,{data}"


class OpenAITTS(TTSEngine):
    """POST {服务地址}/audio/speech（OpenAI 形状）。"""

    name = "openai_tts"
    label = "OpenAI 兼容云端"

    def __init__(self, cfg):
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    # ---- 配置读取 -------------------------------------------------------

    @staticmethod
    def _extra(params: dict[str, Any]) -> dict[str, Any]:
        return params.get("extra") or {}

    def _endpoint(self, params: dict[str, Any]) -> str:
        """服务地址可以是网关根、/v1、或直接写到 /audio/speech，都收敛成一个地址。"""
        base = str(params.get("server_url") or "").strip()
        if not base:
            raise TTSError("OpenAI 兼容云端还没填服务地址：填到 /v1 就行，例如 https://api.moark.com/v1")
        if "://" not in base:
            base = "https://" + base
        return join_url(base, SPEECH_PATH)

    def _key(self, params: dict[str, Any]) -> str:
        extra = self._extra(params)
        key = str(extra.get("api_key") or "").strip() or os.environ.get(_API_KEY_ENV, "").strip()
        if not key:
            raise TTSError(f"OpenAI 兼容云端还没填 API Key（留空时读环境变量 {_API_KEY_ENV}）")
        return key

    def _model(self, params: dict[str, Any]) -> str:
        model = str(self._extra(params).get("model") or "").strip()
        if not model:
            raise TTSError("OpenAI 兼容云端还没填模型名称，例如 Step-Audio-TTS-3B")
        return model

    # ---- 请求体 ---------------------------------------------------------

    def build_payload(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        """把配置翻译成 OpenAI 形状的请求体；参考音色为空时不带那两个字段。"""
        extra = self._extra(params)
        payload: dict[str, Any] = {
            "model": self._model(params),
            "input": text,
            "response_format": str(extra.get("response_format") or DEFAULT_FORMAT),
        }
        chosen = str(voice or params.get("voice") or "").strip()
        if chosen:
            payload["voice"] = chosen
        audio = reference_audio(str(extra.get("prompt_audio_url") or ""))
        if audio:
            payload["prompt_audio_url"] = audio
            prompt_text = str(extra.get("prompt_text") or "").strip()
            if prompt_text:
                payload["prompt_text"] = prompt_text
        speed = extra.get("speed")
        if speed not in (None, ""):
            try:
                value = float(speed)
            except (TypeError, ValueError):
                value = 1.0
            if value > 0:
                payload["speed"] = value
        return payload

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        url = self._endpoint(params)
        payload = self.build_payload(spoken, voice, params)
        headers = {"Authorization": "Bearer " + self._key(params)}
        client = self._http()
        try:
            resp = await client.post(url, json=payload, headers=headers)
        except Exception as exc:  # noqa: BLE001 - 连接错误统一成中文提示
            raise TTSError(f"OpenAI 兼容云端请求失败（{url}）：{exc}") from exc
        if resp.status_code >= 400:
            raise TTSError(f"OpenAI 兼容云端 HTTP {resp.status_code}：{self._error_text(resp)}")
        return await fetch_audio(client, resp)

    @staticmethod
    def _error_text(resp: httpx.Response) -> str:
        message = ""
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001 - 不是 JSON 就退回原文
            data = None
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or "")
            elif err:
                message = str(err)
            if not message:
                message = str(data.get("detail") or data.get("message") or "")
        if not message:
            message = (resp.text or "").strip()
        return message[:200]
