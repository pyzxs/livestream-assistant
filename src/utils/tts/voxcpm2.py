# -*- coding: UTF-8 -*-
"""VoxCPM2 推理服务：自动 / 声音设计 / 音色克隆 / 极限克隆四种模式。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
from loguru import logger

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, fetch_audio, find_audio_path, find_audio_payload, join_url

DEFAULT_SERVER = "http://localhost:8808"
POLL_INTERVAL = 2.0
POLL_TIMEOUT = 120.0
# 界面上可能出现的中文模式名 → 接口模式值
MODE_ALIASES = {
    "自动": "auto",
    "声音设计": "design",
    "音色克隆": "clone",
    "极限克隆": "extreme",
}
MODES = ("auto", "design", "clone", "extreme")


class VoxCPM2TTS(TTSEngine):
    """VoxCPM2。

    POST {server_url}/tts
    body: {text, mode, prompt_text, reference_audio, voice, emotion, cfg_value,
           inference_timesteps, dit_steps, normalize, denoise_prompt}
    若返回 202 + 任务 id，则轮询 {server_url}/task/{id}，最多 120 秒。
    """

    name = "voxcpm2"
    label = "VoxCPM2"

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

    @staticmethod
    def _mode(params: dict[str, Any]) -> str:
        raw = str(params.get("mode") or "auto").strip()
        mode = MODE_ALIASES.get(raw, raw.lower())
        if mode not in MODES:
            logger.warning(f"VoxCPM2 收到未知模式 {raw}，改用 auto")
            return "auto"
        return mode

    async def _payload(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        mode = self._mode(params)
        payload: dict[str, Any] = {
            "text": text,
            "mode": mode,
            "voice": (voice or str(params.get("voice") or "")).strip(),
            "emotion": str(params.get("emotion") or ""),
            "cfg_value": float(params.get("cfg_value") or 2.0),
            "inference_timesteps": int(params.get("inference_timesteps") or 10),
            "dit_steps": int(params.get("dit_steps") or 10),
            "normalize": bool(params.get("DoNormalizeText", True)),
            "denoise_prompt": bool(params.get("DoDenoisePromptAudio", False)),
        }
        if mode == "design":
            payload["prompt_text"] = str(params.get("prompt_text") or "")
        if mode in ("clone", "extreme"):
            directory = str(params.get("reference_audio_dir") or "").strip()
            reference = await find_audio_path(directory, payload["voice"])
            if not reference:
                reference = await find_audio_path(directory, "")
            if reference:
                payload["reference_audio"] = reference
            else:
                logger.warning(f"VoxCPM2 {mode} 模式未找到参考音频（目录：{directory or '未配置'}）")
        return payload

    async def _poll(self, client: httpx.AsyncClient, base: str, task_id: str) -> bytes:
        url = join_url(base, f"/task/{task_id}")
        deadline = time.monotonic() + POLL_TIMEOUT
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            try:
                resp = await client.get(url)
            except Exception as exc:  # noqa: BLE001 轮询期间的连接异常可重试一次循环
                logger.debug(f"VoxCPM2 轮询任务 {task_id} 失败：{exc}")
                continue
            if resp.status_code >= 400:
                raise TTSError(f"{self.label} 任务 {task_id} 查询失败 HTTP {resp.status_code}")
            if resp.status_code == 202:
                continue
            ctype = (resp.headers.get("content-type") or "").lower()
            if "json" in ctype:
                try:
                    data = resp.json()
                except json.JSONDecodeError:
                    data = None
                if isinstance(data, dict):
                    state = str(data.get("status") or data.get("state") or "").lower()
                    if state in ("pending", "queued", "running", "processing", "starting"):
                        continue
                    if state in ("failed", "error", "cancelled"):
                        raise TTSError(f"{self.label} 任务 {task_id} 失败：{str(data)[:200]}")
                    payload, link = find_audio_payload(data)
                    if payload:
                        return payload
                    if link:
                        return await fetch_audio(client, resp)
                    raise TTSError(f"{self.label} 任务 {task_id} 未返回音频：{str(data)[:200]}")
            return await fetch_audio(client, resp)
        raise TTSError(f"{self.label} 任务 {task_id} 轮询超时（{int(POLL_TIMEOUT)} 秒）")

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        client = self._http()
        base = self._base(params)
        url = join_url(base, "/tts")
        body = await self._payload(spoken, voice, params)
        try:
            resp = await client.post(url, json=body)
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"{self.label} 请求失败（{url}）：{exc}") from exc
        if resp.status_code == 202:
            try:
                task = resp.json()
            except json.JSONDecodeError as exc:
                raise TTSError(f"{self.label} 任务受理响应不是 JSON") from exc
            task_id = str(
                task.get("task_id") or task.get("id") or task.get("taskId") or ""
            ).strip() if isinstance(task, dict) else ""
            if not task_id:
                raise TTSError(f"{self.label} 服务返回 202 但没有任务 ID：{resp.text[:200]}")
            logger.info(f"{self.label} 异步任务已受理：{task_id}")
            return await self._poll(client, base, task_id)
        if resp.status_code >= 400:
            raise TTSError(f"{self.label} HTTP {resp.status_code}: {resp.text[:200]}")
        return await fetch_audio(client, resp)
