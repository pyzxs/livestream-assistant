# -*- coding: UTF-8 -*-
"""打包互斥锁：同一时间只允许一个 PyInstaller 构建。

为什么需要：PyInstaller 的 workpath 在 build 下。两个构建同时跑时，
后启动的那个会在 build.py 开头 / --clean 阶段把前一个的 workpath 删掉，
前一个随后创建 base_library.zip 就会报 FileNotFoundError（...\\build\\livestream-server\\base_library.zip）——
看起来像打包工具坏了，其实是被另一个进程清理了。

锁用操作系统的「独占文件锁」实现（Windows msvcrt.locking / POSIX fcntl.flock），
进程退出（包括崩溃）时由系统自动释放；锁文件本身留着也没关系。
"""
from __future__ import annotations

import os
from pathlib import Path

RELEASE_DIR = Path(__file__).resolve().parent   # release/
LOCK_PATH = RELEASE_DIR / "build" / ".build.lock"


def acquire_build_lock(label: str = "build"):
    """拿到锁返回文件句柄（调用方持有到构建结束），已被占用返回 None。"""
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_PATH, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            fh.write("0")
            fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()) + " " + str(label))
        fh.flush()
    except OSError:
        pass
    return fh


def release_build_lock(fh) -> None:
    if not fh:
        return
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        fh.close()
    except OSError:
        pass


def busy_hint() -> str:
    return (
        "另一个打包进程正在运行（release\\build\\.build.lock 被占用）。\n"
        "  1) 等它结束再重试；\n"
        "  2) 如果确认没有打包在跑（比如上次崩溃留下了残留进程），先结束残留的 python.exe / PyInstaller，再重试；\n"
        "  3) 只有在确认没有构建时才删除 release\\build\\.build.lock。"
    )
