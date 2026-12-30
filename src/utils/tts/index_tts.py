# -*- coding: UTF-8 -*-
"""IndexTTS 本地 Gradio 服务：POST {api_url}/tts，支持 JSON/二进制/流式返回。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.config import VOICE_DIR
from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, decode_base64_audio, fetch_audio, find_audio_path, find_audio_payload

DEFAULT_API_URL = "http://127.0.0.1:7880"
STREAM_MODES = ("流式", "stream", "streaming")
# 老版 GET /?text=… 走查询串：超过这个长度就改走 POST（URL 编码后 ~9 字节/汉字，别撑爆服务端）
GET_MAX_CHARS = 500


class IndexTTS(TTSEngine):
    """IndexTTS，兼容两代本地服务。

    1. 原版（Flask/Werkzeug，老版同类直播助手用的就是这个）：
       GET {api_url}/?text=...&speaker=音色文件名  -> audio/wav
       speaker 省略时服务用默认参考音频；这条不需要本机有参考音频。
    2. Gradio / 新版：
       POST {api_url}/tts  body: {text, voice, speed, volume}（流式时带 is_stream=1）
       新版服务用 voice_path / voice_base64 指定参考音频，本机会把音色目录里的
       文件名解析成绝对路径放进 voice_path。

    先试 1（更快、且没有参考音频也能出声），不是音频响应再退到 2。
    探测不能再拿 GET / 的 400 当「服务没起来」——老服务的 GET / 少了 text 就是 400。
    """

    name = "index_tts"
    label = "Index TTS"

    def __init__(self, cfg) -> None:
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None
        # 某个音色试成功过的 speaker 写法（绝对路径 / prompts/xxx.wav …），下次直接用它，少打几次 400
        self._speaker_ok: dict[str, str] = {}

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
        return self._client

    def _base_url(self, params: dict[str, Any]) -> str:
        base = str(params.get("api_url") or DEFAULT_API_URL).strip() or DEFAULT_API_URL
        return base.rstrip("/")

    async def _synth_get(self, client: httpx.AsyncClient, base: str,
                         text: str, speaker: str) -> bytes:
        """原版 API：GET /?text=...&speaker=...，成功时直接是 audio/wav。

        不是音频响应（Gradio 的 HTML、JSON 报错）就抛 TTSError，让调用方退 POST /tts。
        连接层异常原样往外抛（调用方据此报「服务未启动」，不会再去试 POST）。
        """
        query: dict[str, Any] = {"text": text}
        if speaker:
            query["speaker"] = speaker
        resp = await client.get(base + "/", params=query)
        if resp.status_code >= 400:
            raise TTSError(f"{self.label} GET / HTTP {resp.status_code}: {resp.text[:160]}")
        ctype = (resp.headers.get("content-type") or "").lower()
        if "audio/" not in ctype and "octet-stream" not in ctype:
            raise TTSError(f"{self.label} GET / 返回的不是音频（{ctype or '未知类型'}）")
        if not resp.content:
            raise TTSError(f"{self.label} GET / 返回空音频")
        return resp.content

    def _speaker_candidates(self, chosen: str, ref: str) -> list[str]:
        """IndexTTS 各版本对 speaker 的写法不同，按最可能成功的顺序试：

        1. 本机参考音频的绝对路径（本机新版服务；旧版 os.path.join 遇到绝对路径也会直接用）；
        2. 服务端 prompts/<文件名>（IndexTTS 默认把音色放在服务目录的 prompts 下）；
        3. 音色名本身（老版服务会自己拼 prompts/）；
        4. 带 .wav 的版本（服务端文件有扩展名，而界面里只写了名字）。
        """
        order: list[str] = []

        def add(value: str) -> None:
            value = str(value or "").strip()
            if value and value not in order:
                order.append(value)

        cached = self._speaker_ok.get(chosen or "")
        if cached:
            add(cached)
        if ref:
            add(ref)
            add("prompts/" + Path(ref).name)
        name = (chosen or "").strip()
        if name:
            add("prompts/" + name)
            add(name)
            if not Path(name).suffix:
                add("prompts/" + name + ".wav")
                add(name + ".wav")
        if not order:
            # 没有任何音色线索：老版服务不带 speaker 会用默认参考音频（新版会明确报缺参数）
            order.append("")
        return order

    async def _reference_path(self, chosen: str, params: dict[str, Any]) -> str:
        """把音色名解析成本机参考音频的绝对路径（新版服务要 voice_path）。"""
        if chosen:
            direct = Path(chosen).expanduser()
            try:
                if direct.is_file():
                    return str(direct.resolve())
            except OSError:
                pass
        directory = str(params.get("voice_directory") or "").strip()
        if directory:
            found = await find_audio_path(directory, chosen)
            if found:
                return found
        # 配置目录没写权限时，上传会退回 data/tts/<service>；这里按文件名兜底，
        # 把绝对路径塞进新版服务的 voice_path（老版服务仍会试 prompts/<文件名>）。
        name = Path(str(chosen or "")).name
        for sub in ("index_tts", "index_tts_cloud"):
            candidate = Path(VOICE_DIR) / sub / name
            try:
                if candidate.is_file():
                    return str(candidate.resolve())
            except OSError:
                pass
        return ""

    async def _voice(self, voice: str, params: dict[str, Any]) -> str:
        chosen = (voice or str(params.get("voice") or "")).strip()
        if chosen:
            return chosen
        directory = str(params.get("voice_directory") or "").strip()
        found = await find_audio_path(directory, "")
        if not found:
            logger.warning(f"{self.label} 未指定音色且音色目录为空（{directory or '未配置'}）")
            return ""
        return Path(found).name

    @staticmethod
    def _payload(text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        # voice 只传文件名（老版 POST 协议认的是音色名）；完整路径走 voice_path
        return {"text": text, "voice": Path(voice).name if voice else "",
                "speed": float(params.get("speed_ratio") or 1.0),
                "volume": float(params.get("volume_scale") or 1.0)}

    @classmethod
    def _join_chunks(cls, items: Any) -> bytes:
        pieces: list[bytes] = []
        items = [items] if isinstance(items, str) else (items or [])
        for item in items:
            if isinstance(item, str):
                data = decode_base64_audio(item)
                if data:
                    pieces.append(data)
            elif isinstance(item, dict):
                data, _url = find_audio_payload(item)
                if data:
                    pieces.append(data)
        if not pieces:
            raise TTSError(f"{cls.label} 流式响应里没有可用音频块")
        return b"".join(pieces)

    async def _stream(self, client: httpx.AsyncClient, url: str, payload: dict[str, Any]) -> bytes:
        async with client.stream("POST", url, json=payload) as resp:
            if resp.status_code >= 400:
                raw = await resp.aread()
                raise TTSError(f"{self.label} 流式 HTTP {resp.status_code}: {raw[:200]!r}")
            ctype = (resp.headers.get("content-type") or "").lower()
            if "json" in ctype or "event-stream" in ctype:
                raw = await resp.aread()
                text = raw.decode("utf-8", "ignore").strip()
                if "event-stream" in ctype:
                    items: list[Any] = []
                    for line in text.splitlines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        body = line[5:].strip()
                        if not body or body == "[DONE]":
                            continue
                        try:
                            items.append(json.loads(body))
                        except json.JSONDecodeError:
                            items.append(body)
                    return self._join_chunks(items)
                try:
                    data = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise TTSError(f"{self.label} 流式返回无法解析的 JSON") from exc
                if isinstance(data, dict):
                    for key in ("chunks", "audios", "data", "audio"):
                        if key in data:
                            return self._join_chunks(data[key])
                return self._join_chunks(data)
            chunks: list[bytes] = []
            async for piece in resp.aiter_bytes():
                if piece:
                    chunks.append(piece)
        data = b"".join(chunks)
        if not data:
            raise TTSError(f"{self.label} 流式返回空音频")
        return data

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        client = self._http()
        base = self._base_url(params)
        chosen = await self._voice(voice, params)
        ref = await self._reference_path(chosen, params)
        # 1) 原版 API：GET /?text=...&speaker=...（speaker 是参考音频路径）
        #    长文本不走 GET：查询串会被 URL 长度限制截断，交给下面的 POST
        last_error = None
        if len(spoken) <= GET_MAX_CHARS:
            for speaker in self._speaker_candidates(chosen, ref):
                try:
                    audio = await self._synth_get(client, base, spoken, speaker)
                    if chosen:
                        self._speaker_ok[chosen] = speaker
                    return audio
                except httpx.HTTPError as exc:
                    raise TTSError(f"{self.label} 服务未启动（{base}/）：{exc}") from exc
                except TTSError as exc:
                    last_error = exc
            logger.debug(f"{self.label} GET 合成不可用（{last_error}），改试 POST /tts")
        # 2) Gradio / 新版：POST /tts；新版要参考音频时带 voice_path
        payload = self._payload(spoken, chosen, params)
        if ref:
            payload["voice_path"] = ref
        url = base + "/tts"
        mode = str(params.get("inference_mode") or "").strip().lower()
        if mode in STREAM_MODES:
            try:
                return await self._stream(client, url, {**payload, "is_stream": 1})
            except TTSError as exc:
                logger.warning(f"{self.label} 流式合成失败，回退普通请求：{exc}")
        try:
            resp = await client.post(url, json=payload)
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"{self.label} 请求失败（{url}）：{exc}") from exc
        if resp.status_code >= 400:
            # 1.5 根本没有 POST /tts（404）；这时 GET 的原因（缺参考音频 / 找不到文件）更有用
            if resp.status_code == 404 and last_error is not None:
                raise TTSError(str(last_error))
            raise TTSError(f"{self.label} HTTP {resp.status_code}: {resp.text[:200]}")
        return await fetch_audio(client, resp)
