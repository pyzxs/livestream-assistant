# -*- coding: UTF-8 -*-
"""子进程统一隐藏控制台窗口（Windows）。

打包版后端是 PyInstaller `--windowed` 出来的，自己没有控制台；它每起一个控制台子程序
（ffmpeg 转码、ffplay、ssh 端口映射、cmd 自检……），Windows 都会给这个子进程新分配一个
黑色控制台窗口——主播看到的就是「一出声/一播放就黑闪一下」。

所有 spawn 点统一从这里取参数，别再各写一份：

    subprocess.run([...], **hidden_kwargs())
    subprocess.Popen([...], **hidden_kwargs())
    await asyncio.create_subprocess_exec(..., **hidden_kwargs())

非 Windows 上返回空字典，调用点不用加平台判断。
"""
from __future__ import annotations

import os
import subprocess

IS_WIN = os.name == "nt"

# 不给子进程分配控制台。subprocess.CREATE_NO_WINDOW 只在 Windows 上存在，
# 这里写死同值常量（0x08000000），保证模块能被跨平台导入。
CREATE_NO_WINDOW = 0x08000000
SW_HIDE = 0


def _hidden_startupinfo() -> "subprocess.STARTUPINFO":
    """兜底：少数 GUI 子程序会自己弹首个窗口，显式要求以隐藏方式显示。

    只影响子进程的「创建时窗口」，不影响 ffplay 这类自己建窗的程序。
    """
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = SW_HIDE
    return info


def hidden_kwargs(extra_flags: int = 0, show_window: bool = False) -> dict:
    """给 subprocess.run / Popen / asyncio.create_subprocess_* 的关键字参数。

    extra_flags 用来叠加调用方自己的 creationflags（例如 Cookie 抓取要建新进程组）。

    show_window=True 专用给「要弹可见窗口」的 GUI 子程序（Chrome / Edge）：
    不再传 STARTUPINFO 的 SW_HIDE。Chromium 会把 STARTUPINFO 的 wShowWindow 应用到
    自己创建的首个窗口上，传了 SW_HIDE 时窗口虽然建出来，却一直处于隐藏/不绘制状态——
    线上表现就是点了「自动获取Cookie」或「网页采集·可见浏览器」后，弹出的 Chrome
    要么根本看不见，要么是个纯白空窗口（#f3f3f3 空窗底色），扫码完全没法用。
    Chrome 是 GUI 子系统程序，不走控制台，CREATE_NO_WINDOW 对它无害，所以这里只去掉
    startupinfo，creationflags 照旧保留。
    """
    if not IS_WIN:
        return {}
    kwargs = {
        "creationflags": CREATE_NO_WINDOW | int(extra_flags or 0),
    }
    if not show_window:
        kwargs["startupinfo"] = _hidden_startupinfo()
    return kwargs
