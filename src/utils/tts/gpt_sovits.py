# -*- coding: UTF-8 -*-
"""GPT-SoVITS v2（api.py 协议）：参考音频 + 提示文本驱动的声音克隆合成。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, fetch_audio, join_url, voice_entry

DEFAULT_SERVER = "http://127.0.0.1:9880"
NO_REFERENCE = "GPT-SoVITS 需要先配置参考音频"


def _read_model_config(path: Path) -> dict[str, Any]:
    """读取 {model_directory}/{current_model}.json（容错：缺失或损坏返回空字典）。"""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"读取 GPT-SoVITS 模型配置失败（{path}）：{exc}")
        return {}
    return data if isinstance(data, dict) else {}


class GPTSoVITTS(TTSEngine):
    """GPT-SoVITS。

    POST {server_url}/tts
    音色来源：params["voices"] 里 name==voice 的条目，其次 {model_directory}/{current_model}.json。
    """

    name = "gpt_sovits"
    label = "GPT-SoVITS"

    def __init__(self, cfg) -> None:
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
        return self._client

    @staticmethod
    def _base(params: dict[str, Any]) -> str:
        base = str(params.get("server_url") or DEFAULT_SERVER).strip() or DEFAULT_SERVER
        return base.rstrip("/")

    async def _reference(self, voice: str, params: dict[str, Any]) -> dict[str, str]:
        """解析参考音频与提示文本：先查 voices 列表，再查模型 json。"""
        entry = voice_entry(params.get("voices"), voice)
        if str(entry.get("reference_audio") or "").strip():
            return self._normalize(entry, params)
        model = str(params.get("current_model") or "").strip()
        directory = str(params.get("model_directory") or "").strip()
        if model and directory:
            data = await asyncio.to_thread(_read_model_config, Path(directory) / f"{model}.json")
            if str(data.get("reference_audio") or "").strip():
                return self._normalize(data, params)
            logger.debug(f"GPT-SoVITS 模型配置缺少参考音频：{Path(directory) / f'{model}.json'}")
        raise TTSError(NO_REFERENCE)

    @staticmethod
    def _normalize(source: dict[str, Any], params: dict[str, Any]) -> dict[str, str]:
        return {
            "reference_audio": str(source.get("reference_audio") or "").strip(),
            "reference_text": str(
                source.get("reference_text")
                or source.get("prompt_text")
                or params.get("reference_text")
                or ""
            ),
            "text_lang": str(source.get("text_lang") or params.get("text_lang") or "中英混合"),
            "reference_lang": str(
                source.get("reference_lang") or params.get("reference_lang") or "中英混合"
            ),
        }

    @staticmethod
    async def _resolve_audio(reference: str, params: dict[str, Any]) -> str:
        """参考音频可能是相对路径（相对 model_directory），逐级探测存在性。"""
        path = Path(reference)
        candidates = [path]
        directory = str(params.get("model_directory") or "").strip()
        if not path.is_absolute() and directory:
            candidates.append(Path(directory) / reference)
        for candidate in candidates:
            try:
                if await asyncio.to_thread(candidate.is_file):
                    return str(candidate)
            except OSError as exc:
                logger.debug(f"探测参考音频失败（{candidate}）：{exc}")
        raise TTSError(f"{NO_REFERENCE}（文件不存在：{reference}）")

    def _payload(self, text: str, ref: dict[str, str], ref_audio: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "text": text,
            "text_lang": ref["text_lang"],
            "ref_audio_path": ref_audio,
            "prompt_text": ref["reference_text"],
            "prompt_lang": ref["reference_lang"],
            "top_k": 5,
            "top_p": 1,
            "temperature": 1,
            "text_split_method": str(params.get("cut_method") or "cut5"),
            "batch_size": 1,
            "media_type": "wav",
            "streaming_mode": bool(params.get("is_stream")),
            "parallel_infer": True,
            "repetition_penalty": 1.35,
        }

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        ref = await self._reference(voice, params)
        ref_audio = await self._resolve_audio(ref["reference_audio"], params)
        client = self._http()
        url = join_url(self._base(params), "/tts")
        payload = self._payload(spoken, ref, ref_audio, params)
        try:
            resp = await client.post(url, json=payload)
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"{self.label} 请求失败（{url}）：{exc}") from exc
        if resp.status_code >= 400:
            raise TTSError(f"{self.label} HTTP {resp.status_code}: {resp.text[:200]}")
        return await fetch_audio(client, resp)
