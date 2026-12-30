# -*- coding: UTF-8 -*-
"""本地克隆语音 HTTP 引擎：ChatTTS / IndexTTS / VoxCPM2。

ChatTTS 认的是 jianchang512/ChatTTS-ui（默认 127.0.0.1:9880/tts）的接口，它的两个坑：

1. **只读表单**：文档示例是 `requests.post(url, data={...})`，服务端从 form 取 text；
   发 JSON 会直接回 `{"code": 1, "msg": "text params lost"}`（界面表现为「合成失败，
   找不到音频字段」）。所以主路走 form，失败再换 JSON 重试一次，兼容只认 JSON 的分支。
2. **音色是 .pt 文件名**（0.95+，放在服务自己的 speaker 目录），不是本机 wav 路径；
   所以 voice 原样发过去，别拼绝对路径。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import LOCAL_TIMEOUT, fetch_audio

# 各引擎在界面上的称呼（只影响报错/日志里那一句是谁说的）
_LABELS = {"chattts": "ChatTTS", "indextts": "IndexTTS", "voxcpm2": "VoxCPM2"}


def _server_message(data: Any) -> str:
    """从 {"code":1,"msg":"text params lost"} 这类响应里抠一句人能看懂的错因。"""
    if isinstance(data, dict):
        for key in ("msg", "message", "error", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _explicit_failure(data: Any) -> bool:
    """服务明确报错（ChatTTS-ui 用 code!=0 表示失败）。"""
    if not isinstance(data, dict) or "code" not in data:
        return False
    try:
        return int(data.get("code")) != 0
    except (TypeError, ValueError):
        return False


def _clamp_speed(value: Any, default: int = 5) -> int:
    """ChatTTS 原生语速 1~10，5 = 正常；空值 / 越界回 5，别把 0 或 999 发给服务端。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(10, n))


class LocalHTTPTTS(TTSEngine):
    """兼容各家本地推理服务的简易封装。

    - chattts:  POST {server_url}  表单 body: {text, voice, temperature, ...} -> JSON/audio
    - indextts: POST {api_url}/tts JSON body: {text, voice, ...}            -> audio/*
    - voxcpm2:  POST {server_url}/tts JSON body                              -> audio/*
    响应若为 JSON，则尝试 url / audio / data / audio_files[0].url 字段（base64 直接解）。
    """

    def __init__(self, cfg, name: str = "chattts", label: str = "") -> None:
        super().__init__(cfg)
        self.name = name
        self.label = label or _LABELS.get(name, "本地克隆语音")

    def _endpoint(self, params: dict[str, Any]) -> str:
        if self.name == "indextts":
            base = (params.get("api_url") or "http://127.0.0.1:7880").rstrip("/")
            return base + "/tts"
        if self.name == "voxcpm2":
            base = (params.get("server_url") or "http://localhost:8808").rstrip("/")
            return base + "/tts"
        if self.name == "chattts":
            # 用户可能只填 http://127.0.0.1:9880（MOSS 那种写法）；ChatTTS-ui 的接口在 /tts，
            # 直接 POST 根路径会回 {"code":1,"msg":"error"}。只在「没有路径」时补 /tts，
            # 已经写了自定义路径（/tts、/api/tts…）就原样用，别拼成 /tts/tts。
            base = str(params.get("server_url") or "http://127.0.0.1:9880/tts").strip().rstrip("/")
            path = urlparse(base).path
            return base + "/tts" if path in ("", "/") else base
        return params.get("server_url") or "http://127.0.0.1:9880/tts"

    def _payload(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.name == "indextts":
            return {"text": text, "voice": voice or params.get("voice", ""), "volume": params.get("volume_scale", 1.0)}
        if self.name == "voxcpm2":
            return {
                "text": text,
                "voice": voice or params.get("voice", ""),
                "mode": params.get("mode", "auto"),
                "emotion": params.get("emotion", ""),
                "cfg_value": params.get("cfg_value", 2.0),
                "inference_timesteps": params.get("inference_timesteps", 10),
            }
        payload: dict[str, Any] = {
            "text": text,
            "voice": voice or params.get("voice", ""),
            "temperature": params.get("temperature", 0.1),
            "top_p": params.get("top_p", 0.701),
            "top_k": params.get("top_k", 20),
            # 这两个界面里能填，但以前从没发出去过（服务端一直用默认 384/2048）
            "refine_max_new_token": params.get("refine_max_new_token", 384),
            "infer_max_new_token": params.get("infer_max_new_token", 2048),
            "text_seed": params.get("text_seed", 42),
            "skip_refine": params.get("skip_refine", 1),
            "is_stream": 0,
            "custom_voice": params.get("custom_voice", 0),
            "speed": _clamp_speed(params.get("speed", 5)),
        }
        # 笑声/停顿控制符（[break_6] 这类），配在 extra.prompt 里才发，空着不要占位
        prompt = str((params.get("extra") or {}).get("prompt") or "").strip()
        if prompt:
            payload["prompt"] = prompt
        return payload

    async def _request(self, client: httpx.AsyncClient, url: str, payload: dict[str, Any],
                       form: bool) -> tuple[httpx.Response, Any]:
        """发一次请求，顺手把 JSON 响应解出来（非 JSON 时为 None）。"""
        if form:
            resp = await client.post(url, data=payload)
        else:
            resp = await client.post(url, json=payload)
        data: Any = None
        if "json" in (resp.headers.get("content-type") or "").lower():
            try:
                data = resp.json()
            except ValueError:
                data = None
        return resp, data

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        url = self._endpoint(params)
        payload = self._payload(text, voice, params)
        # ChatTTS-ui 只认表单（见模块头注释）；其它引擎照旧发 JSON
        form = self.name == "chattts"
        try:
            async with httpx.AsyncClient(timeout=LOCAL_TIMEOUT) as client:
                resp, data = await self._request(client, url, payload, form)
                if form and (resp.status_code >= 400 or _explicit_failure(data)):
                    # 表单被拒：可能是只认 JSON 的分支，换一种编码再试一次。
                    # 重试仍失败就报第一次的错因（那才是主协议的答复），别把 JSON 分支的
                    # 「参数丢了」盖在上面。
                    first_error = _server_message(data)
                    retry_resp, retry_data = await self._request(client, url, payload, False)
                    if retry_resp.status_code >= 400 or _explicit_failure(retry_data):
                        raise TTSError(f"{self.label} 返回错误：{first_error or '服务拒绝了请求参数'}")
                    resp, data = retry_resp, retry_data
                if resp.status_code >= 400:
                    raise TTSError(f"{self.label} HTTP {resp.status_code}: {_server_message(data) or resp.text[:200]}")
                if _explicit_failure(data):
                    raise TTSError(f"{self.label} 返回错误：{_server_message(data) or '未知错误'}")
                return await fetch_audio(client, resp)
        except TTSError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"{self.label} 连接失败（{url}）：{exc}") from exc
