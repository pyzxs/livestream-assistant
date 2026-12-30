# -*- coding: UTF-8 -*-
"""配置模块入口：真正的实现都在 settings.py，这里只做统一出口。

历史代码大量使用 `from src.config import X`，所以本模块把 settings 的
全部公开名字原样再导出一遍（含少数需要跨模块复用的下划线帮助函数）。
"""
from __future__ import annotations

from src.config.settings import *  # noqa: F401,F403
from src.config.settings import (  # noqa: F401
    _as_int,
    _default_services,
    _join_lines,
)
