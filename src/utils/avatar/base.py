# -*- coding: UTF-8 -*-
"""数字人服务商的统一错误。

本项目的数字人有两个后端：本机的 LiveTalking（src/utils/avatar/live_talking.py）和
云端 Vidu（src/utils/avatar/vidu/）。接口层、播报队列、绿幕窗口只关心「主播该看到
什么」，不该各自去 catch httpx / websockets 的异常——那些原始异常的 message 是
"ConnectTimeout(...)" 一类英文，主播看不懂，日志里还会刷一屏 traceback。

所以所有服务商都只抛 AvatarError：message 一律中文，并写清「怎么办」。
"""
from __future__ import annotations

__all__ = ["AvatarError"]


class AvatarError(RuntimeError):
    """数字人服务商统一异常：str(exc) 直接显示给主播。"""
