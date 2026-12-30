# -*- coding: UTF-8 -*-
"""素材库（播报回复 / 直播话术）数据访问。"""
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



def library_rows(kind: str) -> list[dict[str, Any]]:
    if not ensure_schema():
        return []
    try:
        with _lock:
            rows = connect().execute(
                "SELECT name, content, updated_at FROM library WHERE kind = ? ORDER BY name",
                (kind,),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取素材库失败（{}）：{}", kind, exc)
        return []
    return [{"name": str(r["name"]), "content": r["content"] or "",
             "updated_at": float(r["updated_at"] or 0)} for r in rows]


def library_get(kind: str, name: str) -> dict[str, Any] | None:
    if not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(
                "SELECT name, content, updated_at FROM library WHERE kind = ? AND name = ?",
                (kind, name),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取素材失败（{}/{}）：{}", kind, name, exc)
        return None
    if row is None:
        return None
    return {"name": str(row["name"]), "content": row["content"] or "",
            "updated_at": float(row["updated_at"] or 0)}


def library_put(kind: str, name: str, content: str, *, overwrite: bool = True) -> bool:
    """写一条素材。overwrite=False 时只在不存在时插入（迁移用）。"""
    if not ensure_schema():
        return False
    now = time.time()
    if overwrite:
        sql = ("INSERT INTO library (kind, name, content, updated_at) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(kind, name) DO UPDATE SET content = excluded.content, "
               "updated_at = excluded.updated_at")
        params: tuple = (kind, name, str(content or ""), now)
    else:
        sql = "INSERT OR IGNORE INTO library (kind, name, content, updated_at) VALUES (?, ?, ?, ?)"
        params = (kind, name, str(content or ""), now)
    try:
        with transaction() as conn:
            cur = conn.execute(sql, params)
            changed = cur.rowcount
    except sqlite3.Error as exc:
        logger.warning("写入素材失败（{}/{}）：{}", kind, name, exc)
        return False
    return bool(changed) or overwrite


def library_delete(kind: str, name: str) -> bool:
    if not ensure_schema():
        return False
    try:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM library WHERE kind = ? AND name = ?", (kind, name))
            return bool(cur.rowcount)
    except sqlite3.Error as exc:
        logger.warning("删除素材失败（{}/{}）：{}", kind, name, exc)
        return False


def library_rename(kind: str, name: str, new_name: str) -> bool:
    if not ensure_schema():
        return False
    if library_get(kind, new_name) is not None:
        raise FileExistsError(f"目标已存在：{new_name}")
    try:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE library SET name = ?, updated_at = ? WHERE kind = ? AND name = ?",
                (new_name, time.time(), kind, name),
            )
            return bool(cur.rowcount)
    except sqlite3.Error as exc:
        logger.warning("重命名素材失败（{}/{}）：{}", kind, name, exc)
        return False
