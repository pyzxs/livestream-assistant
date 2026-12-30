# -*- coding: UTF-8 -*-
"""微软 Edge TTS（免费、免注册、中文音色齐全）。"""
from __future__ import annotations

from typing import Any

import edge_tts

from src.utils.tts.base import TTSEngine, TTSError

# 常用中文音色（value 为 edge-tts 的 voice 全名，label 给界面显示）
ZH_VOICES: dict[str, str] = {
    "zh-CN-XiaoxiaoNeural": "晓晓（女 · 温暖）",
    "zh-CN-XiaoyiNeural": "晓伊（女 · 活泼）",
    "zh-CN-YunjianNeural": "云健（男 · 激情）",
    "zh-CN-YunxiNeural": "云希（男 · 阳光）",
    "zh-CN-YunxiaNeural": "云夏（男 · 少年）",
    "zh-CN-YunyangNeural": "云扬（男 · 新闻）",
    "zh-CN-liaoning-XiaobeiNeural": "晓北（女 · 东北）",
    "zh-CN-shaanxi-XiaoniNeural": "晓妮（女 · 陕西）",
    "zh-HK-HiuMaanNeural": "曉曼（粤语女）",
    "zh-TW-HsiaoChenNeural": "曉臻（台湾女）",
}


class EdgeTTS(TTSEngine):
    name = "edge_tts"
    label = "Edge TTS"

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        voice = voice or "zh-CN-XiaoxiaoNeural"
        rate = params.get("rate") or "+0%"
        volume = params.get("volume") or "+0%"
        try:
            comm = edge_tts.Communicate(text, voice, rate=rate, volume=volume)
            chunks: list[bytes] = []
            async for item in comm.stream():
                if item.get("type") == "audio" and item.get("data"):
                    chunks.append(item["data"])
            data = b"".join(chunks)
            if not data:
                raise TTSError("Edge TTS 返回空音频")
            return data
        except TTSError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"Edge TTS 合成失败：{exc}") from exc
