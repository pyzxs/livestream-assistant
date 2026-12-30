# -*- coding: UTF-8 -*-
"""接口层错误构造：把业务错误压成统一的 HTTPException。"""
from __future__ import annotations

from fastapi import HTTPException


def fail(message: str, code: int = 400) -> HTTPException:
    """构造统一错误；视图里直接 raise fail("...") 即可。"""
    return HTTPException(status_code=code, detail=str(message))
