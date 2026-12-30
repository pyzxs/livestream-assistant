# -*- coding: UTF-8 -*-
"""backup 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
from typing import Any
from fastapi import APIRouter, Body, Depends
from src.app.backup.services import backup_service as backup_mod
from src.core.runtime import runtime

from src.core.errors import fail

router = APIRouter(tags=["app"])


@router.get("/backup")
async def backup_list() -> dict[str, Any]:
    return {"ok": True, "backups": backup_mod.list_backups()}


@router.post("/backup")
async def backup_create(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    try:
        info = await asyncio.to_thread(backup_mod.create_backup, payload.get("name") or None)
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    return {"ok": True, "backup": info, "backups": backup_mod.list_backups()}


@router.post("/backup/restore")
async def backup_restore(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        info = await asyncio.to_thread(backup_mod.restore_backup, str(payload.get("name") or ""))
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    runtime.reload_config()
    return {"ok": True, "result": info}


@router.delete("/backup/{name}")
async def backup_delete(name: str) -> dict[str, Any]:
    try:
        await asyncio.to_thread(backup_mod.delete_backup, name)
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    return {"ok": True, "backups": backup_mod.list_backups()}


routers = [router]