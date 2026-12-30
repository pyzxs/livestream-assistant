# -*- coding: UTF-8 -*-
"""loguru 日志：控制台 + logs/app_YYYYMMDD.log 滚动文件。"""
from __future__ import annotations

import ctypes
import os
import sys

from loguru import logger

from src.config import ROOT

# 打包后跟着数据根走：<安装目录>\logs；开发时是 logs。
# app.log / crash.log 不在这里，它们在数据根（安装目录）根下，见 main.py。
LOG_DIR = ROOT / "logs"

# Windows 控制台模式位。QuickEdit 打开时，鼠标点中控制台进入“选择”会暂停输出；
# loguru 是同步写 sys.stderr 的，那一秒的写入会卡在事件循环里（2026-12-23 实测 207 秒，
# 界面显示「本地服务未连接 / 正在停止…」，但进程还活着）。日志初始化时做两件事：
#   1. 把本进程控制台的 QuickEdit 关掉，鼠标点中不再开始选择（代价：鼠标拖选不能直接
#      复制控制台文字；日志文件不受影响）；
#   2. stderr sink 加一个 filter：万一控制台仍处于“标记/选择”状态（手动 Mark 模式），
#      这一拍就不往控制台写，文件日志照常写，事件循环不被阻塞。
# 两步都只是同步检查，不使用 loguru 的 enqueue 队列（避免后台线程影响退出时序）。
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080
STD_INPUT_HANDLE = -10
STD_ERROR_HANDLE = -12
CONSOLE_SELECTION_IN_PROGRESS = 0x0001


class _ConsoleCoord(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class _ConsoleSmallRect(ctypes.Structure):
    _fields_ = [
        ("Left", ctypes.c_short), ("Top", ctypes.c_short),
        ("Right", ctypes.c_short), ("Bottom", ctypes.c_short),
    ]


class _ConsoleSelectionInfo(ctypes.Structure):
    _fields_ = [
        ("dwFlags", ctypes.c_uint32),
        ("dwSelectionAnchor", _ConsoleCoord),
        ("srSelection", _ConsoleSmallRect),
    ]


def _console_mode_without_quick_edit(mode: int) -> int:
    """清掉 QuickEdit 位并保留扩展标志（Windows 文档要求改 QuickEdit 时同时设扩展标志）。"""
    return (mode & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS


def _disable_console_quick_edit(kernel32: object | None = None) -> None:
    """关掉本进程控制台输入句柄上的 QuickEdit；不是控制台或权限不足就跳过。

    QuickEdit 是**输入模式**位（ENABLE_QUICK_EDIT_MODE），必须改 STD_INPUT_HANDLE；
    对 stdout/stderr 的输出模式位改它不会生效。kernel32 仅给单测注入替身用。
    """
    if os.name != "nt":
        return
    try:
        if kernel32 is None:
            kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.argtypes = [ctypes.c_uint32]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        handle = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        if not handle:
            return
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        if mode.value & ENABLE_QUICK_EDIT_MODE:
            kernel32.SetConsoleMode(handle, _console_mode_without_quick_edit(mode.value))
    except Exception:  # pragma: no cover - 不是控制台 / 权限不足都不能影响启动
        pass


def _console_selection_filter(selecting) -> object:
    """把一个“正在选择”的判定包成 loguru filter；选择中就不往该 sink 写。"""

    def _filter(_record) -> bool:
        try:
            return not selecting()
        except Exception:  # pragma: no cover - 探测失败就当没在选择，照常写
            return True

    return _filter


def _make_console_selection_filter(kernel32: object | None = None) -> object | None:
    """控制台被选中/标记时跳过 stderr sink，返回 loguru filter（非控制台返回 None）。"""
    if os.name != "nt":
        return None
    try:
        if kernel32 is None:
            kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.argtypes = [ctypes.c_uint32]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetConsoleSelectionInfo.argtypes = [ctypes.POINTER(_ConsoleSelectionInfo)]
        kernel32.GetConsoleSelectionInfo.restype = ctypes.c_int
        # stderr 不是控制台（打包版的 TeeWriter / 重定向）就不用过滤。
        error_handle = kernel32.GetStdHandle(STD_ERROR_HANDLE)
        error_mode = ctypes.c_uint32()
        if not error_handle or not kernel32.GetConsoleMode(error_handle, ctypes.byref(error_mode)):
            return None
        info = _ConsoleSelectionInfo()
        if not kernel32.GetConsoleSelectionInfo(ctypes.byref(info)):
            return None

        def selecting() -> bool:
            if not kernel32.GetConsoleSelectionInfo(ctypes.byref(info)):
                return False
            return bool(info.dwFlags & CONSOLE_SELECTION_IN_PROGRESS)

        return _console_selection_filter(selecting)
    except Exception:  # pragma: no cover - 没有控制台 / 旧系统缺 API：照常写日志
        return None


def setup_logging(level: str = "INFO") -> None:
    _disable_console_quick_edit()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(sys.stderr, level=level, filter=_make_console_selection_filter())
    logger.add(
        LOG_DIR / "app_{time:YYYYMMDD}.log",
        rotation="10 MB",
        retention=10,
        encoding="utf-8",
        level="DEBUG",
        enqueue=False,
    )