# -*- coding: UTF-8 -*-
"""话术记录数据访问。"""
from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from loguru import logger

from src.core.config_groups import merge_groups, split_groups
from src.core.db._core import _lock, connect, ensure_schema, transaction



SCRIPT_RECORD_COLS = "name, service, voice, total, done, wav, updated_at"


def _script_record_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "name": str(row["name"]),
        "service": row["service"] or "",
        "voice": row["voice"] or "",
        "total": int(row["total"] or 0),
        "done": int(row["done"] or 0),
        "wav": row["wav"] or "",
        "updated_at": float(row["updated_at"] or 0),
    }


def script_record_rows() -> list[dict[str, Any]]:
    """所有话术文件的合成记录（按文件名字典序）。"""
    if not ensure_schema():
        return []
    try:
        with _lock:
            rows = connect().execute(
                f"SELECT {SCRIPT_RECORD_COLS} FROM script_records ORDER BY name"
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取话术合成记录失败：{}", exc)
        return []
    return [_script_record_dict(r) for r in rows]


def script_record_get(name: str) -> dict[str, Any] | None:
    if not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(
                f"SELECT {SCRIPT_RECORD_COLS} FROM script_records WHERE name = ?", (name,)
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取话术合成记录失败（{}）：{}", name, exc)
        return None
    return _script_record_dict(row) if row is not None else None


def script_record_put(name: str, *, service: str = "", voice: str = "", total: int = 0,
                      done: int = 0, wav: str = "") -> bool:
    """写入/覆盖一份话术文件的合成记录（每次合成成功后整条刷新，不累加）。"""
    if not ensure_schema():
        return False
    now = time.time()
    try:
        with transaction() as conn:
            conn.execute(
                "INSERT INTO script_records (name, service, voice, total, done, wav, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
                "service = excluded.service, voice = excluded.voice, total = excluded.total, "
                "done = excluded.done, wav = excluded.wav, updated_at = excluded.updated_at",
                (name, str(service or ""), str(voice or ""), int(total or 0), int(done or 0),
                 str(wav or ""), now),
            )
        return True
    except sqlite3.Error as exc:
        logger.warning("写入话术合成记录失败（{}）：{}", name, exc)
        return False


def script_record_delete(name: str) -> bool:
    if not ensure_schema():
        return False
    try:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM script_records WHERE name = ?", (name,))
            return bool(cur.rowcount)
    except sqlite3.Error as exc:
        logger.warning("删除话术合成记录失败（{}）：{}", name, exc)
        return False


def script_record_rename(name: str, new_name: str) -> bool:
    """话术文件重命名时把记录一起带走（目标已存在记录就覆盖它）。"""
    if not ensure_schema() or name == new_name:
        return False
    try:
        with transaction() as conn:
            conn.execute("DELETE FROM script_records WHERE name = ?", (new_name,))
            cur = conn.execute(
                "UPDATE script_records SET name = ? WHERE name = ?", (new_name, name)
            )
            return bool(cur.rowcount)
    except sqlite3.Error as exc:
        logger.warning("迁移话术合成记录失败（{} → {}）：{}", name, new_name, exc)
        return False
