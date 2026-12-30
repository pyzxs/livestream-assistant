# -*- coding: UTF-8 -*-
"""商品数据访问。"""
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
from src.core.db._core import connect, ensure_schema, transaction



PRODUCT_FIELDS = (
    "name", "alias", "price", "original_price", "promo", "spec", "link_no",
    "selling_points", "faq", "stock_text", "notes", "image", "video",
    "active", "is_current", "sort",
)


def _product_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": str(row["name"] or ""),
        "alias": str(row["alias"] or ""),
        "price": float(row["price"] or 0),
        "original_price": float(row["original_price"] or 0),
        "promo": str(row["promo"] or ""),
        "spec": str(row["spec"] or ""),
        "link_no": int(row["link_no"] or 0),
        "selling_points": str(row["selling_points"] or ""),
        "faq": str(row["faq"] or ""),
        "stock_text": str(row["stock_text"] or ""),
        "notes": str(row["notes"] or ""),
        "image": str(row["image"] or ""),
        "video": str(row["video"] or ""),
        "active": bool(row["active"]),
        "is_current": bool(row["is_current"]),
        "sort": int(row["sort"] or 0),
        "created_at": float(row["created_at"] or 0),
        "updated_at": float(row["updated_at"] or 0),
    }


def product_rows(active_only: bool = False) -> list[dict[str, Any]]:
    """商品列表：按讲解顺序（sort）排，active_only 只给本场在卖的。"""
    if not ensure_schema():
        return []
    sql = "SELECT * FROM products"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY sort, id"
    try:
        rows = connect().execute(sql).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取商品列表失败：{}", exc)
        return []
    return [_product_dict(row) for row in rows]


def product_get(pid: int) -> dict[str, Any] | None:
    if not ensure_schema():
        return None
    try:
        row = connect().execute("SELECT * FROM products WHERE id = ?", (int(pid),)).fetchone()
    except (sqlite3.Error, TypeError, ValueError):
        return None
    return _product_dict(row) if row else None


def product_create(data: dict[str, Any]) -> dict[str, Any]:
    """新建商品。sort 缺省排到最后；is_current=True 时先把别行的标记清掉。"""
    if not ensure_schema():
        raise RuntimeError("本地数据库不可用")
    now = time.time()
    values = {key: data.get(key) for key in PRODUCT_FIELDS if key in data}
    values.setdefault("name", "")
    values.setdefault("active", True)
    values.setdefault("is_current", False)
    with transaction() as conn:
        if "sort" not in values or values.get("sort") is None:
            values["sort"] = int(conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM products").fetchone()[0])
        if values.get("is_current"):
            conn.execute("UPDATE products SET is_current = 0 WHERE is_current = 1")
        cols = ["name", "alias", "price", "original_price", "promo", "spec", "link_no",
                "selling_points", "faq", "stock_text", "notes", "image", "video",
                "active", "is_current", "sort", "created_at", "updated_at"]
        values.update(created_at=now, updated_at=now)
        placeholders = ", ".join("?" for _ in cols)
        cur = conn.execute(
            "INSERT INTO products (%s) VALUES (%s)" % (", ".join(cols), placeholders),
            tuple(values.get(col, "" if col not in ("price", "original_price", "link_no", "sort") else 0) for col in cols),
        )
        pid = int(cur.lastrowid)
    return product_get(pid) or {}


def product_update(pid: int, data: dict[str, Any]) -> dict[str, Any] | None:
    if not ensure_schema():
        return None
    values = {key: data.get(key) for key in PRODUCT_FIELDS if key in data}
    if not values:
        return product_get(pid)
    with transaction() as conn:
        if values.get("is_current"):
            conn.execute("UPDATE products SET is_current = 0 WHERE is_current = 1 AND id <> ?", (int(pid),))
        sets = ", ".join("%s = ?" % key for key in values)
        conn.execute(
            "UPDATE products SET %s, updated_at = ? WHERE id = ?" % sets,
            tuple(values[key] for key in values) + (time.time(), int(pid)),
        )
    return product_get(pid)


def product_delete(pid: int) -> bool:
    """删除；删掉的正好是「正在讲解」时，把下一件在卖的顶上去，回复不至于没商品可讲。"""
    if not ensure_schema():
        return False
    with transaction() as conn:
        row = conn.execute("SELECT is_current FROM products WHERE id = ?", (int(pid),)).fetchone()
        if row is None:
            return False
        cur = conn.execute("DELETE FROM products WHERE id = ?", (int(pid),))
        removed_current = bool(row["is_current"])
        if removed_current:
            nxt = conn.execute(
                "SELECT id FROM products WHERE active = 1 ORDER BY sort, id LIMIT 1"
            ).fetchone()
            if nxt is not None:
                conn.execute("UPDATE products SET is_current = 1 WHERE id = ?", (int(nxt["id"]),))
        return bool(cur.rowcount)


def product_set_current(pid: int) -> bool:
    """把某件标成「正在讲解」；pid=0 表示清空。"""
    if not ensure_schema():
        return False
    with transaction() as conn:
        conn.execute("UPDATE products SET is_current = 0 WHERE is_current = 1")
        if not pid:
            return True
        cur = conn.execute(
            "UPDATE products SET is_current = 1, updated_at = ? WHERE id = ?", (time.time(), int(pid))
        )
        return bool(cur.rowcount)


def product_reorder(ids: list[int]) -> bool:
    """按传入顺序重排讲解顺序（只改 sort，不认识的 id 跳过）。"""
    if not ensure_schema():
        return False
    with transaction() as conn:
        for index, pid in enumerate(ids, start=1):
            conn.execute("UPDATE products SET sort = ?, updated_at = ? WHERE id = ?",
                         (index, time.time(), int(pid)))
    return True
