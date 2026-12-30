# -*- coding: UTF-8 -*-
"""关键词规则数据访问。"""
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



def keyword_rows() -> list[dict[str, Any]]:
    if not ensure_schema():
        return []
    try:
        with _lock:
            rows = connect().execute(
                "SELECT keyword, mode, reply, audio, enabled, weight, created_at, updated_at "
                "FROM keywords ORDER BY keyword, mode"
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取关键词失败：{}", exc)
        return []
    return [_keyword_dict(r) for r in rows]


def _keyword_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "keyword": str(row["keyword"]),
        "mode": str(row["mode"] or "contains"),
        "reply": row["reply"] or "",
        "audio": row["audio"] or "",
        "enabled": bool(row["enabled"]),
        "weight": int(row["weight"] or 0),
        "created_at": float(row["created_at"] or 0),
        "updated_at": float(row["updated_at"] or 0),
    }


def keyword_get(keyword: str, mode: str) -> dict[str, Any] | None:
    if not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(
                "SELECT keyword, mode, reply, audio, enabled, weight, created_at, updated_at "
                "FROM keywords WHERE keyword = ? AND mode = ?",
                (keyword, mode),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取关键词失败（{}）：{}", keyword, exc)
        return None
    return _keyword_dict(row) if row is not None else None


def keyword_put(keyword: str, mode: str, reply: str, *, enabled: bool = True,
                weight: int = 3, overwrite: bool = True, audio: str = "") -> bool:
    if not ensure_schema():
        return False
    now = time.time()
    if overwrite:
        sql = ("INSERT INTO keywords (keyword, mode, reply, audio, enabled, weight, created_at, updated_at) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(keyword, mode) DO UPDATE SET "
               "reply = excluded.reply, audio = excluded.audio, enabled = excluded.enabled, "
               "weight = excluded.weight, updated_at = excluded.updated_at")
    else:
        sql = ("INSERT OR IGNORE INTO keywords (keyword, mode, reply, audio, enabled, weight, created_at, "
               "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)")
    params = (keyword, mode, str(reply or ""), str(audio or ""), 1 if enabled else 0,
              int(weight or 0), now, now)
    try:
        with transaction() as conn:
            conn.execute(sql, params)
        return True
    except sqlite3.Error as exc:
        logger.warning("写入关键词失败（{}）：{}", keyword, exc)
        return False


def keyword_delete(keyword: str, mode: str) -> bool:
    if not ensure_schema():
        return False
    try:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM keywords WHERE keyword = ? AND mode = ?", (keyword, mode))
            return bool(cur.rowcount)
    except sqlite3.Error as exc:
        logger.warning("删除关键词失败（{}）：{}", keyword, exc)
        return False


def keyword_rename(keyword: str, mode: str, new_keyword: str, new_mode: str) -> bool:
    if not ensure_schema():
        return False
    if new_keyword != keyword or new_mode != mode:
        if keyword_get(new_keyword, new_mode) is not None:
            raise FileExistsError(f"目标已存在：{new_keyword}")
    try:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE keywords SET keyword = ?, mode = ?, updated_at = ? "
                "WHERE keyword = ? AND mode = ?",
                (new_keyword, new_mode, time.time(), keyword, mode),
            )
            return bool(cur.rowcount)
    except sqlite3.Error as exc:
        logger.warning("重命名关键词失败（{}）：{}", keyword, exc)
        return False
