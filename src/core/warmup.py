# -*- coding: UTF-8 -*-
"""启动预热：把「进程里只贵一次、却会堵住事件循环」的库初始化提前到事件循环启动之前。

2026-12-09 的日志里两条卡顿各自停在这里（都发生在**处理请求的过程中**，各堵 1~1.5 秒）：

1. mimetypes.py:288 in read_windows_registry —— Starlette 回静态文件时用
   mimetypes.guess_type() 猜 Content-Type；Windows 上第一次猜要把注册表整个扫一遍。
2. ssl.py:717 in create_default_context —— httpx.AsyncClient() 每新建一个客户端都会
   ssl.create_default_context(cafile=certifi.where())，把系统证书库 + certifi 的 150 多张
   CA 装进 SSLContext；每新建一个客户端都要重装一次，于是每次卡一下。

这两件事都是「做一次、全局生效」：在这里于 uvicorn 起事件循环之前同步做掉，之后循环上
只剩查表和复用。代价是启动多花 1~2 秒（只在冷启动明显），换来开播中不再被它们各卡一秒。

别想着「丢到线程里做」：read_windows_registry 是 C 实现，扫注册表时一直拿着 GIL，
放线程里照样冻住事件循环，只是换了个线程卡。
"""
from __future__ import annotations

import mimetypes
import ssl
import threading
import time

from loguru import logger

# 前端产物里最常见的几种文件：init() 之后先把它们各猜一次，把首次开销全压在启动阶段
_HINTS = (
    "index.html", "app.js", "app.css", "app.js.map", "state.json",
    "logo.png", "favicon.ico", "wall.js", "font.woff2", "a.svg", "a.webp", "a.mp4",
)

# 可重入：run() 里要调 ssl_context()，两个函数都会拿这把锁
_lock = threading.RLock()
_ssl_ctx: ssl.SSLContext | None = None
_done = False
_spent: dict[str, float] = {}


def _build_ssl_context() -> ssl.SSLContext:
    """和 httpx 内部建的是同一个东西（同样的 certifi 证书库），只是只建这一次。"""
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


def ssl_context() -> ssl.SSLContext:
    """全局共用的 SSLContext：httpx 客户端传 verify=ssl_context() 就不再重装证书库。"""
    global _ssl_ctx
    with _lock:
        if _ssl_ctx is None:
            _ssl_ctx = _build_ssl_context()
        return _ssl_ctx


def run(force: bool = False) -> dict[str, float]:
    """预热一次（同进程只做一次），返回各项耗时（毫秒）。

    失败一律降级：预热不成只是回到「第一次用到时卡一下」，不能挡住启动。
    """
    global _done
    with _lock:
        if _done and not force:
            return dict(_spent)
        began = time.perf_counter()
        try:
            mimetypes.init()
            for name in _HINTS:
                mimetypes.guess_type(name)
        except Exception as exc:  # pragma: no cover - 注册表异常不该影响启动
            logger.debug("mimetypes 预热失败（忽略）：{}", exc)
        _spent["mimetypes"] = (time.perf_counter() - began) * 1000.0
        began = time.perf_counter()
        try:
            ssl_context()
        except Exception as exc:  # pragma: no cover - 证书库坏了也该照常启动
            logger.debug("SSL 证书库预热失败（忽略）：{}", exc)
        _spent["ssl"] = (time.perf_counter() - began) * 1000.0
        _done = True
        return dict(_spent)


def spent() -> dict[str, float]:
    """已经量到的预热耗时（毫秒）；没跑过返回空。"""
    with _lock:
        return dict(_spent)


__all__ = ["run", "ssl_context", "spent"]
