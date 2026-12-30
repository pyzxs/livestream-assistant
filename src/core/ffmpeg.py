# -*- coding: UTF-8 -*-
"""ffmpeg / ffplay 的定位与自检。

打包版必须「装完即用」——不再让主播自己装 ffmpeg 或配 PATH，所以查找顺序是
包内自带优先（vendor\ffmpeg\），其次仓库内部件，最后才是系统 PATH。

落点约定（同一套路径在开发态和打包态都成立）：
    vendor\ffmpeg\ffmpeg.exe          开发态 = <项目根>/vendor/ffmpeg/
    <_internal>\vendor\ffmpeg\ffmpeg.exe     打包态 = sys._MEIPASS/vendor/ffmpeg/
因为 src/core/ffmpeg.py 的 parents[2] 在开发态是项目根、在 PyInstaller onedir
里是 _internal/，两边刚好都是「根目录」，所以只用一份相对路径即可。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from src.core.proc import hidden_kwargs

EXE_SUFFIX = ".exe" if os.name == "nt" else ""
VENDOR_SUBDIR = Path("vendor") / "ffmpeg"
_CACHE: dict[str, str] = {}


def _roots() -> list[Path]:
    """可能放 ffmpeg 的「根目录」，按优先级排列。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")  # onedir 下就是 _internal
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    # 开发态：src/core/ffmpeg.py -> parents[2] = 项目根
    roots.append(Path(__file__).resolve().parents[2])
    seen: set[str] = set()
    unique: list[Path] = []
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _candidates(name: str, env_name: str) -> list[str]:
    """一个可执行文件的候选路径（已按存在性过滤）。"""
    wanted = name + EXE_SUFFIX
    raw: list[str] = [os.getenv(env_name, "")]
    for root in _roots():
        raw += [
            str(root / wanted),
            str(root / VENDOR_SUBDIR / wanted),
            str(root / "bin" / wanted),
        ]
        # 打包态 exe 与 _internal 是同级目录，再补一层显式路径
        if (root / "_internal").is_dir():
            raw.append(str(root / "_internal" / VENDOR_SUBDIR / wanted))
    raw.append(shutil.which(name) or "")
    out: list[str] = []
    for item in raw:
        if item and Path(item).is_file():
            out.append(str(Path(item)))
    return out


def _find(name: str, env_name: str) -> str | None:
    """带缓存的查找：缓存命中但文件已被删（重装/清理）时自动重找。"""
    cached = _CACHE.get(name)
    if cached and Path(cached).is_file():
        return cached
    found = _candidates(name, env_name)
    if found:
        _CACHE[name] = found[0]
        return found[0]
    _CACHE.pop(name, None)
    return None


def clear_cache() -> None:
    """删掉缓存（设置页「重新检测」/ 测试用）。"""
    _CACHE.clear()


def find_ffmpeg() -> str | None:
    """自带 ffmpeg 的路径；找不到返回 None。"""
    return _find("ffmpeg", "FFMPEG_BINARY")


def find_ffplay() -> str | None:
    """自带 ffplay 的路径（音画同步的播放器）；找不到返回 None。"""
    return _find("ffplay", "FFPLAY_BINARY")


def is_bundled(exe: str | None) -> bool:
    """这个 ffmpeg/ffplay 是不是包内自带的（界面/日志用来区分「自带」和「另装」）。"""
    if not exe:
        return False
    try:
        path = Path(exe).resolve()
    except OSError:
        return False
    return path.parent.name.lower() == "ffmpeg" and path.parent.parent.name.lower() == "vendor"


def version(exe: str | None = None) -> str:
    """读 -version 的第一行，用于日志与设置页自检；失败返回空串。"""
    target = exe or find_ffmpeg()
    if not target:
        return ""
    try:
        proc = subprocess.run(
            [target, "-hide_banner", "-version"],
            capture_output=True,
            timeout=15,
            check=False,
            **hidden_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in (proc.stdout or b"").decode("utf-8", "ignore").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def describe() -> dict:
    """给 /status、设置页自检用的一份摘要。"""
    ffmpeg = find_ffmpeg()
    ffplay = find_ffplay()
    return {
        "ffmpeg": ffmpeg or "",
        "ffplay": ffplay or "",
        "ffmpegBundled": is_bundled(ffmpeg),
        "ffplayBundled": is_bundled(ffplay),
        "ffmpegVersion": version(ffmpeg),
        "ready": bool(ffmpeg),
    }