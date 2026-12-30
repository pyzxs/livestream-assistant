# -*- coding: UTF-8 -*-
"""Vidu 数字人（S2 组件版）：HTTP 建会话 + WebSocket 推 PCM + RTC 拉画面。

模块分工（都是本项目的改写版，出处与 AGPL-3.0 署名见各文件头）：
- client.py    建会话 / 查状态 / 查额度 / 形象列表（httpx，一个实例对一份配置）
- signaling.py WS 信令：conn_init、推 PCM、打断、挂断
- audio.py     任意音频 → s16le / 24kHz / mono，按 20ms 切帧
- provider.py  ViduAvatar：主代理调的入口（ensure_session / speak / wait_done / ping）
"""
from __future__ import annotations
