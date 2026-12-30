# -*- coding: UTF-8 -*-
"""配置模型分片：基础工具（由 models 包统一导出）。"""
from __future__ import annotations

import os
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, field_validator, model_validator

from ..dh_providers import (
    DEFAULT_DIGITAL_HUMAN_PROVIDER,
    DH_STREAM_MODES,
    DIGITAL_HUMAN_PROVIDERS,
    DigitalHumanCustomProvider,
    _default_dh_services,
    dh_provider_meta,
)
from ..endpoints import DEFAULT_PORT, LEGACY_PORTS
from ..gift_catalog import DOUYIN_GIFTS
from ..providers import KEYWORD_MODES, PROVIDERS, PROVIDER_LABELS


def _join_lines(value: Any) -> Any:
    """多行文本框容错：前端可能传数组，统一收敛成换行分隔的字符串。"""
    if isinstance(value, (list, tuple)):
        return "\n".join(str(item) for item in value if str(item).strip())
    return value


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


