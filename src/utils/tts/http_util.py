# -*- coding: UTF-8 -*-
"""TTS 引擎共用的 HTTP/文件小工具：URL 拼接、从 JSON 抠音频、下载 URL、查找音色文件。"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.tts.base import TTSError

# 连接阶段单独限时：服务地址填错（或对端根本不在线）时，别让一次合成卡到两三分钟
CONNECT_TIMEOUT = 8.0
CLIENT_TIMEOUT = httpx.Timeout(180.0, connect=CONNECT_TIMEOUT)
LOCAL_TIMEOUT = httpx.Timeout(120.0, connect=CONNECT_TIMEOUT)

AUDIO_SUFFIXES = (".wav", ".mp3", ".flac", ".ogg", ".m4a")
# JSON 响应里可能承载 base64 音频 / 下载地址的字段（长度需过门槛，避免把音色名误判成音频）
_B64_KEYS = ("audio", "data", "voice", "wav", "mp3", "audio_data", "audioData", "audio_base64", "audioBase64", "audioContent", "voice_audio")
_URL_KEYS = ("url", "audio_url", "audioUrl", "voice", "download_url", "downloadUrl", "file_url")
_MIN_B64_LEN = 64


def join_url(base: str, path: str) -> str:
    """拼出 {base}/{path}；base 已经以该路径结尾时原样返回。"""
    base = (base or "").strip().rstrip("/")
    if not base:
        raise TTSError("服务地址未配置")
    tail = "/" + (path or "").strip("/")
    return base if base.lower().endswith(tail.lower()) else base + tail


def decode_base64_audio(value: str) -> bytes | None:
    """把 base64（可带 data: 前缀）解成字节，失败或过短返回 None。"""
    raw = (value or "").strip()
    if len(raw) < _MIN_B64_LEN:
        return None
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        data = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError):
        return None
    return data or None


def find_audio_payload(node: Any, depth: int = 0) -> tuple[bytes | None, str | None]:
    """在 JSON 结构里递归找音频，返回 (字节, 下载地址)。"""
    if node is None or depth > 5:
        return None, None
    if isinstance(node, dict):
        for key in _B64_KEYS:
            value = node.get(key)
            data = decode_base64_audio(value) if isinstance(value, str) else None
            if data:
                return data, None
        for key in _URL_KEYS:
            value = node.get(key)
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                return None, value
        for value in node.values():
            data, url = find_audio_payload(value, depth + 1)
            if data or url:
                return data, url
        return None, None
    if isinstance(node, (list, tuple)):
        for value in node:
            data, url = find_audio_payload(value, depth + 1)
            if data or url:
                return data, url
    return None, None


async def download_audio(client: httpx.AsyncClient, url: str) -> bytes:
    """按 URL 下载音频字节。"""
    try:
        resp = await client.get(url)
    except Exception as exc:
        raise TTSError(f"音频下载失败（{url}）：{exc}") from exc
    if resp.status_code >= 400 or not resp.content:
        raise TTSError(f"音频下载失败 HTTP {resp.status_code}（{url}）")
    return resp.content


async def fetch_audio(client: httpx.AsyncClient, resp: httpx.Response) -> bytes:
    """把响应统一成音频字节：二进制原样返回，JSON 里抠 base64 或下载链接。"""
    ctype = (resp.headers.get("content-type") or "").lower()
    if "audio/" in ctype or "octet-stream" in ctype:
        if not resp.content:
            raise TTSError("服务返回空音频")
        return resp.content
    body = resp.text or ""
    if "json" in ctype or body.lstrip()[:1] in ("{", "["):  # noqa: E501 保持单行判断
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            data = None
        if data is not None:
            payload, url = find_audio_payload(data)
            if payload:
                return payload
            if url:
                return await download_audio(client, url)
            raise TTSError(f"响应里找不到音频字段：{body[:200]}")
    if resp.content:
        return resp.content
    raise TTSError("服务返回空响应")


async def post_json(client: httpx.AsyncClient, url: str, payload: dict[str, Any], label: str, headers: dict[str, str] | None = None) -> httpx.Response:
    """POST JSON；连接异常与 4xx/5xx 统一包成 TTSError。"""
    try:
        resp = await client.post(url, json=payload, headers=headers)
    except Exception as exc:
        raise TTSError(f"{label} 请求失败（{url}）：{exc}") from exc
    if resp.status_code >= 400:
        raise TTSError(f"{label} HTTP {resp.status_code}: {resp.text[:200]}")
    return resp


def voice_entry(voices: Any, name: str = "") -> dict[str, Any]:
    """按名字取一条音色配置（兼容 dict 与 VoiceItem 对象）；名字为空时取第一条有参考音频的。"""
    target = (name or "").strip()
    for item in voices or []:
        if isinstance(item, dict):
            data = dict(item)
        else:
            dump = getattr(item, "model_dump", None)
            data = dump() if callable(dump) else dict(getattr(item, "__dict__", {}) or {})
        if target and str(data.get("name") or "").strip() != target:
            continue
        if not target and not str(data.get("reference_audio") or "").strip():
            continue
        return data
    return {}


def _scan_audio(directory: str, name: str) -> str:
    root = Path(directory or "")
    if not root.is_dir():
        return ""
    files = [p for p in sorted(root.iterdir()) if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES]
    target = name.strip()
    if target:
        for candidate in files:
            if candidate.name == target or candidate.stem.lower() == target.lower():
                return str(candidate)
        return ""
    return str(files[0]) if files else ""


async def find_audio_path(directory: str, name: str = "") -> str:
    """在线程里扫描音色目录（目录 IO 是阻塞操作，不能放在事件循环里）。"""
    if not directory:
        return ""
    try:
        return await asyncio.to_thread(_scan_audio, directory, name)
    except OSError as exc:
        logger.warning(f"扫描音色目录失败（{directory}）：{exc}")
        return ""
