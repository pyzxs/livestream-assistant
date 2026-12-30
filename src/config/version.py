# -*- coding: UTF-8 -*-
"""版本号的唯一来源：项目根目录的 ``version`` 文件（单行，如 ``3.5.0``）。

为什么单独放一个文件：
- 以前版本号写在 ``settings.py`` 的 ``APP_VERSION`` 字面量里，安装包脚本（install.py）、
  exe 文件属性（build.py）各自用正则从那一行 Python 代码里抠值；
  只要那一行改成计算式，这些正则就静默取到空值。
- 现在只有 ``version`` 一个真源：应用 ``APP_VERSION``、安装包版本全部读它。

查找顺序（源码树 → PyInstaller 包内 → exe 同级），都找不到才用 ``FALLBACK_VERSION``：
漏带文件时应用还能起来，不会因为版本号读不到就崩（但打包脚本会直接拦下来，见 build.py）。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

VERSION_FILE_NAME = "version"
# 打包漏带 version 时的兜底值。源码树里一定有文件，正常永远走不到这里。
FALLBACK_VERSION = "1.0.0"
# 只认数字和点：1 / 3.5.0 / 3.5.0.1 都收；v 前缀、引号、BOM、空行、# 注释先剥掉
_VERSION_RE = re.compile(r"\d+(?:\.\d+)*")


def parse_version(text: str) -> str:
    """从文件内容里取版本号：第一条有效内容，去掉 v 前缀/引号，只留数字和点。

    返回空串表示这份内容里没有版本号（调用方继续找下一个候选位置）。
    """
    for line in str(text or "").lstrip("\ufeff").splitlines():
        line = line.strip().strip("\"'").strip()
        if not line or line.startswith("#"):
            continue
        if line[:1] in ("v", "V"):
            line = line[1:].strip()
        found = _VERSION_RE.match(line)
        if found:
            return found.group(0)
    return ""


def candidates() -> list[Path]:
    """可能放着 version 文件的位置，按优先级排。"""
    paths: list[Path] = []
    override = os.environ.get("LIVESTREAM_VERSION_FILE", "").strip()
    if override:
        paths.append(Path(override))
    # 源码树：src/config/version.py 上溯三层 = 项目根
    paths.append(Path(__file__).resolve().parents[2] / VERSION_FILE_NAME)
    # PyInstaller：build.py 的 --add-data version:. 落到 sys._MEIPASS
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        paths.append(Path(meipass) / VERSION_FILE_NAME)
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        paths.append(exe_dir / VERSION_FILE_NAME)
        paths.append(exe_dir / "_internal" / VERSION_FILE_NAME)
    return paths


def version_file() -> Path | None:
    """第一个真实存在、且里面写得出版本号的文件；都没有就是 None。"""
    for path in candidates():
        try:
            if path.is_file() and parse_version(path.read_text(encoding="utf-8")):
                return path
        except OSError:
            continue
    return None


def read_version(default: str = FALLBACK_VERSION) -> str:
    """读版本号；所有候选位置都读不到时返回 ``default``。"""
    for path in candidates():
        try:
            found = parse_version(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if found:
            return found
    return default