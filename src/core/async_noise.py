# -*- coding: UTF-8 -*-
"""Windows Proactor 事件循环的「对端已断开」噪音过滤。

浏览器刷新/关标签页、对端服务重启时，Windows 的 ProactorEventLoop 会在
`_ProactorBasePipeTransport._call_connection_lost` 里对已断开的 socket 再
shutdown 一次，抛 `ConnectionResetError: [WinError 10054]`。这是连接已关闭的
正常现象，但 asyncio 的默认异常处理器会把它打成一段带 traceback 的
「Exception in callback …」，日志看起来像崩溃。

只过滤 Windows 上的 ConnectionResetError / ConnectionAbortedError /
BrokenPipeError；其它异常仍交给默认处理器，不吞真正的 bug。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from loguru import logger

# 这些异常都表示「另一端已经走了」，不是本进程逻辑错误
QUIET_DISCONNECTS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


def quiet_connection_reset(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """asyncio 的 exception_handler：断连噪音降级成 debug，其它异常照旧。"""
    exc = context.get("exception")
    if isinstance(exc, QUIET_DISCONNECTS):
        logger.debug("对端连接已断开，忽略 asyncio 回调异常：{}", exc)
        return
    loop.default_exception_handler(context)


def install_quiet_disconnects(loop: asyncio.AbstractEventLoop | None = None) -> bool:
    """在当前（或指定）事件循环上装过滤器；非 Windows 不动，返回是否安装。"""
    if os.name != "nt":
        return False
    try:
        target = loop or asyncio.get_running_loop()
    except RuntimeError:
        return False
    target.set_exception_handler(quiet_connection_reset)
    return True
