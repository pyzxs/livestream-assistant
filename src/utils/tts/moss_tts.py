# -*- coding: UTF-8 -*-
"""MOSS-TTS 推理服务：内置音色（demo/voice 预设）或参考音频克隆。

对接的是 MOSS-TTS-Nano ONNX Demo 的 HTTP 接口：
    POST {base}/api/generate   multipart/form-data
        text            必填
        voice           预设音色名（demo_id 也可）
        demo_id         预设编号（与 voice 二选一）
        prompt_audio    参考音频文件（克隆，与上面两个二选一）
        text_temperature / audio_temperature / ... 采样参数（可选）
    返回 JSON，音频在 audio_base64（RIFF/WAV）字段里。

为了兼容早期自建服务，/generate、/tts、/api/tts 的 JSON 协议仍作为兜底。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, fetch_audio, find_audio_path, join_url

DEFAULT_SERVER = "http://127.0.0.1:9880"
GENERATE_PATH = "/api/generate"
# 旧版 JSON 接口，最后一档兜底
LEGACY_PATHS = ("/generate", "/tts", "/api/tts")
# 这些后缀出现在 server_url 末尾时先剥掉，避免拼成 /api/generate/api/generate
_PATH_SUFFIXES = (GENERATE_PATH, *LEGACY_PATHS)


class MossttsTTS(TTSEngine):
    """MOSS-TTS。

    voice 命中 extra.builtin_voices 或直接给了名字 → 走服务端预设音色；
    否则取 reference_audio_dir 下的 wav 走声音克隆。
    """

    name = "moss_tts"
    label = "MOSS-TTS"

    def __init__(self, cfg) -> None:
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None
        # 多实例负载：server_url 里可以写多个地址（逗号/换行分隔），
        # 每个地址一个端口；选当前在飞请求最少的，失败自动换下一个。
        self._inflight: dict[str, int] = {}
        self._rr = 0
        # 挂掉的端口冷却 15 秒：否则每次合成都要先等它超时，多端口反而更慢
        self._fail_until: dict[str, float] = {}

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
        return self._client

    @staticmethod
    def _builtin_voices(params: dict[str, Any]) -> list[str]:
        extra = params.get("extra") or {}
        values = extra.get("builtin_voices") or []
        return [str(v).strip() for v in values if str(v).strip()]

    @staticmethod
    def _bases(params: dict[str, Any]) -> list[str]:
        """server_url 支持多实例：逗号 / 分号 / 换行分隔，每个地址一个端口。

        例：`http://127.0.0.1:9880,http://127.0.0.1:9881`
        """
        raw = str(params.get("server_url") or DEFAULT_SERVER)
        pieces = re.split(r"[,，;；\n\r]+", raw)
        bases: list[str] = []
        for piece in pieces:
            base = piece.strip().rstrip("/")
            if not base:
                continue
            for suffix in _PATH_SUFFIXES:
                if base.lower().endswith(suffix.lower()):
                    base = base[: -len(suffix)]
                    break
            if base and base not in bases:
                bases.append(base)
        return bases or [DEFAULT_SERVER]

    def _ordered_bases(self, bases: list[str]) -> list[str]:
        """按「在飞请求最少」排序；一样忙时轮询，避免总打第一个端口。

        冷却中的失败端口排到最后（健康端口全挂了才回头试它们），
        否则一个死端口会让每条播报都先等一次连接超时。
        """
        now = time.time()
        healthy = [base for base in bases if self._fail_until.get(base, 0) <= now]
        pool = healthy or bases
        start = self._rr % len(pool)
        self._rr += 1
        return sorted(
            pool,
            key=lambda base: (self._inflight.get(base, 0), (pool.index(base) - start) % len(pool)),
        )

    def _fields(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        """多部分表单里的普通字段（文本 + 采样参数）。"""
        fields: dict[str, Any] = {"text": text}
        chosen = (voice or str(params.get("voice") or "")).strip()
        builtin = self._builtin_voices(params)
        if chosen and (not builtin or chosen in builtin):
            fields["voice"] = chosen
        mapping = {
            "text_temperature": "temperature",
            "text_top_p": "top_p",
            "text_top_k": "top_k",
            "max_new_frames": "refine_max_new_token",
            "seed": "seed",
        }
        for field, key in mapping.items():
            value = params.get(key)
            if value not in (None, ""):
                fields[field] = value
        if "do_sample" in params:
            fields["do_sample"] = "1" if params.get("do_sample") else "0"
        return fields

    async def _prompt_audio(self, voice: str, params: dict[str, Any]) -> str:
        """克隆模式下找参考音频文件；没有就返回空串（交给预设音色）。"""
        directory = str(params.get("reference_audio_dir") or "").strip()
        if not directory:
            return ""
        reference = await find_audio_path(directory, (voice or "").strip())
        if not reference:
            reference = await find_audio_path(directory, "")
        if reference:
            logger.debug(f"MOSS-TTS 克隆音色：{reference}")
        return reference

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        fields = self._fields(spoken, voice, params)
        prompt_audio = "" if "voice" in fields else await self._prompt_audio(voice, params)
        if "voice" not in fields and not prompt_audio:
            raise TTSError(
                f"MOSS-TTS 需要预设音色或参考音频：请选择音色（当前 {voice or '未设置'}），"
                f"或在引擎设置里指定参考音频目录"
            )
        bases = self._bases(params)
        last: TTSError | None = None
        for base in self._ordered_bases(bases):
            # 先占坑再 await：并行的预取请求才会看到「这个端口忙了」，自动分流到下一个
            self._inflight[base] = self._inflight.get(base, 0) + 1
            try:
                audio = await self._synth_one(base, fields, prompt_audio, voice)
                self._fail_until.pop(base, None)
                return audio
            except TTSError as exc:
                last = exc
                self._fail_until[base] = time.time() + 15.0
                if len(bases) > 1:
                    logger.warning(f"{self.label} 实例 {base} 失败，换下一个端口：{exc}")
            finally:
                self._inflight[base] = max(0, self._inflight.get(base, 1) - 1)
        if last is not None:
            raise TTSError(f"{self.label} 所有实例都失败：{last}") from last
        raise TTSError(f"{self.label} 没有可用的实例（{bases}）")

    async def _synth_one(self, base: str, fields: dict[str, Any], prompt_audio: str,
                         voice: str) -> bytes:
        """在单个实例上合成：multipart /api/generate 优先，老的 JSON 接口兜底。"""
        client = self._http()
        url = join_url(base, GENERATE_PATH)
        files = None
        files_cm = None
        try:
            if prompt_audio:
                path = Path(prompt_audio)
                files_cm = path.open("rb")
                files = {"prompt_audio": (path.name, files_cm, "audio/wav")}
            try:
                resp = await client.post(url, data=fields, files=files)
            except Exception as exc:
                raise TTSError(f"{self.label} 请求失败（{url}）：{exc}") from exc
            if resp.status_code < 400:
                return await fetch_audio(client, resp)
            detail = resp.text[:200]
            if resp.status_code not in (404, 405):
                raise TTSError(f"{self.label} HTTP {resp.status_code}: {detail}")
        finally:
            if files_cm is not None:
                files_cm.close()
        # 老版本接口兜底：JSON 协议
        payload: dict[str, Any] = {"text": fields.get("text", ""), "voice": fields.get("voice", voice)}
        last = "无可用接口"
        for path in LEGACY_PATHS:
            legacy = join_url(base, path)
            try:
                resp = await client.post(legacy, json=payload)
            except Exception as exc:  # noqa: BLE001 连接类异常换下一个路径
                last = f"{legacy}: {exc}"
                continue
            if resp.status_code in (404, 405):
                last = f"{legacy} HTTP {resp.status_code}"
                continue
            if resp.status_code >= 400:
                raise TTSError(f"{self.label} HTTP {resp.status_code}: {resp.text[:200]}")
            return await fetch_audio(client, resp)
        raise TTSError(
            f"{self.label} 无可用接口（{GENERATE_PATH} 需要 multipart 协议）：{last}。"
            f"请确认 MOSS-TTS 服务已启动（{base}）"
        )
