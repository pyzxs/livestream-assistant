# -*- coding: UTF-8 -*-
"""直播源基类。"""
from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable

from loguru import logger

from src.config import AppConfig
from src.core.events import LiveEvent

Handler = Callable[[LiveEvent], Awaitable[None]]


class LiveSource(ABC):
    name: str = "base"
    label: str = ""
    # 停止最多让用户等这么久；后台浏览器/网络清理卡住时先放开「停止监听」按钮。
    STOP_TIMEOUT: float = 5.0

    def __init__(self, cfg: AppConfig, handler: Handler) -> None:
        self.cfg = cfg
        self.handler = handler
        self._running = False
        # 是否真的连上了（网页源要等页面打开、协议源要等 websocket 连上）。
        # 和 _running 分开：进程在重试时 running=True、connected=False，界面才能显示"连接中/已断开"。
        self._connected = False
        self._started_at = 0.0
        self._count = 0
        self._error = ""
        self._last_event: dict[str, Any] | None = None

    @property
    def running(self) -> bool:
        return self._running

    @abstractmethod
    async def _start(self) -> None: ...

    async def _stop(self) -> None: ...

    async def start(self) -> None:
        if self._running:
            return
        self._error = ""
        await self._start()
        # 有些源（例如网页采集没装 playwright）不抛异常，只把原因写进 _error。
        # 这种情况必须当失败处理，否则界面显示"已连接"却一条消息都收不到。
        if self._error:
            raise RuntimeError(self._error)
        self._running = True
        self._connected = True
        self._started_at = time.time()

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._connected = False
        # 停止任务放进独立 task 再限时等待：超时只收回按钮，清理继续在后台跑，
        # 否则一个卡住的 WS close / 浏览器退出会把整条 /source/stop 请求拖住。
        cleanup = asyncio.create_task(self._stop(), name=f"source-stop-{self.name}")
        try:
            await asyncio.wait_for(asyncio.shield(cleanup), timeout=self.STOP_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning(
                "{}停止超过 {:.1f} 秒，先结束等待；后台清理继续进行",
                self.label or self.name,
                self.STOP_TIMEOUT,
            )
            cleanup.add_done_callback(self._consume_stop_error)
        except Exception:
            pass

    @staticmethod
    def _consume_stop_error(task: asyncio.Task) -> None:
        """超时后才完成的清理任务也要把异常取出来，别在事件循环里变成未处理异常。"""
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("停止直播源后台清理失败：{}", exc)

    async def emit(self, event: LiveEvent) -> None:
        self._count += 1
        self._last_event = event.to_dict()
        await self.handler(event)

    def status(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "running": self._running,
            "connected": self._connected,
            "startedAt": self._started_at,
            "events": self._count,
            "error": self._error,
            "lastEvent": self._last_event,
        }
