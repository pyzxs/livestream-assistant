# -*- coding: UTF-8 -*-
"""TTS 引擎抽象。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from src.config import AppConfig


class TTSError(RuntimeError):
    pass


class TTSEngine(ABC):
    name: str = "base"
    label: str = ""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    @abstractmethod
    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        """返回音频字节（mp3/wav 均可，播放层统一转码）。"""

    async def close(self) -> None:
        return None
