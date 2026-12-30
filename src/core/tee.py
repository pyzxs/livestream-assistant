# -*- coding: UTF-8 -*-
"""多路输出流：同时写 Electron 的管道和日志文件，并暴露可继承的 ``fileno()``。

打包版后端是 PyInstaller ``--windowed`` 出来的，没有控制台（``sys.__stderr__`` 是 None），
``main.py`` 用本类把 stdout/stderr 同时接到数据根（打包版 = 安装目录）下的 ``app.log``。

**``fileno()`` 是必需品，不是装饰**：Playwright 起 node.exe 时拿
``sys.stderr.fileno()`` 当子进程的 stderr（``playwright/_impl/transport.py`` 的
``stderr=_get_stderr_fileno()``）。拿不到 fileno 就退回 ``stderr=None``，让 CPython 去
复制本进程继承来的 ``STD_ERROR_HANDLE``；在受限环境里（沙箱 / 容器 / 受限令牌，或窗口
模式下那个句柄根本复制不了），这一步抛 ``[WinError 50] 不支持该请求``，node.exe 一个都
拉不起来——症状就是「抖音采集一直重试：浏览器内核起不来」，而环境自检却说「通过」
（自检原来显式传了 ``stderr=PIPE``，走的不是这条分支）。

有 fileno 时交给子进程的是本进程自己打开的日志文件句柄，复制它不存在任何问题。

**但只写 ``fileno()`` 还不够**：Playwright 先用 ``hasattr(sys.stderr, "closed")`` 判断
这个对象是不是真文件，缺这个属性就直接返回 ``None``，根本不会调用 ``fileno()``——所以
本类还补了 ``closed`` / ``encoding`` 等文件对象属性（见类注释）。
"""
from __future__ import annotations

import io
from typing import Any


class TeeWriter:
    """把写操作分发给多个目标；``fileno()`` 返回第一个真正可用的文件描述符。"""

    # ``closed`` 不是装饰：Playwright 的 ``_get_stderr_fileno()`` 先看
    # ``hasattr(sys.stderr, "closed")``（pythonw / PyInstaller 的 NullWriter 没有这个
    # 属性，它们就是靠这个判断「这不是个真文件」），没有就直接返回 ``None``、
    # **连 fileno() 都不会调**，于是又退回到复制继承来的 STD_ERROR_HANDLE。
    # 线上打包版正是这样报 [WinError 50] 的，所以这几个文件对象属性必须补齐。
    closed = False
    encoding = "utf-8"
    errors = "replace"
    mode = "w"
    name = "<tee>"

    def __init__(self, *targets: Any) -> None:
        self.targets = [t for t in targets if t is not None]

    def write(self, s: str) -> None:
        for target in self.targets:
            try:
                target.write(s)
                target.flush()
            except Exception:  # noqa: BLE001 - 日志写失败不许影响业务
                pass

    def flush(self) -> None:
        for target in self.targets:
            try:
                target.flush()
            except Exception:  # noqa: BLE001
                pass

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        """给 Playwright 这类要拿 fd 交给子进程的库用（见模块注释）。"""
        for target in self.targets:
            try:
                return int(target.fileno())
            except Exception:  # noqa: BLE001 - 目标没有真实句柄就试下一个
                continue
        raise io.UnsupportedOperation("TeeWriter 没有可用的文件描述符")