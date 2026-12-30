# -*- coding: UTF-8 -*-
"""本地离线渲染型数字人（Duix / LatentSync / Sonic / EchoMimic / Hallo3 / AniPortrait）。

统一入口见 `base.renderer_for`：上层只认 `probe()` / `render(wav)`，不关心各家协议。
"""
from __future__ import annotations

from src.utils.avatar.render.base import BaseRenderer, RenderError, renderer_for

__all__ = ["BaseRenderer", "RenderError", "renderer_for"]
