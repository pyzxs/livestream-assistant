# -*- coding: UTF-8 -*-
"""观众档案数据访问。"""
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
from src.core.db.backup import stats



def _fan_row(row: Any) -> dict[str, Any]:
    raw_tags = str(row["tags"] or "").replace("，", ",").replace("、", ",")
    tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
    return {
        "key": str(row["fan_key"]),
        "userId": str(row["user_id"] or ""),
        "name": str(row["name"] or ""),
        "note": str(row["note"] or ""),
        "tags": tags,
        "tagsText": ", ".join(tags),
        "chatCount": int(row["chat_count"] or 0),
        "giftCount": int(row["gift_count"] or 0),
        "likeCount": int(row["like_count"] or 0),
        "socialCount": int(row["social_count"] or 0),
        "memberCount": int(row["member_count"] or 0),
        "fansclubCount": int(row["fansclub_count"] or 0),
        "firstSeen": float(row["first_seen"] or 0),
        "lastSeen": float(row["last_seen"] or 0),
        "lastMessage": str(row["last_message"] or ""),
    }


_FAN_SELECT = ("SELECT fan_key, user_id, name, note, tags, chat_count, gift_count, like_count, "
               "social_count, member_count, fansclub_count, first_seen, last_seen, last_message FROM fans")


def fan_get(key: str) -> dict[str, Any] | None:
    key = str(key or "").strip()
    if not key or not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(_FAN_SELECT + " WHERE fan_key = ?", (key,)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取粉丝档案失败：{}", exc)
        return None
    return _fan_row(row) if row else None


def fan_find(name: str) -> dict[str, Any] | None:
    """按昵称（或 user_id）找档案：回复链路只拿得到昵称的时候用。"""
    name = str(name or "").strip()
    if not name or not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(
                _FAN_SELECT + " WHERE fan_key = ? OR name = ? ORDER BY last_seen DESC LIMIT 1",
                (name, name),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("按昵称查找粉丝档案失败：{}", exc)
        return None
    return _fan_row(row) if row else None


def fan_list(query: str = "", sort: str = "last", limit: int = 50,
             offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    """粉丝档案列表（按最近活跃 / 发言 / 礼物 / 活跃度排序）+ 总数（分页用）。"""
    if not ensure_schema():
        return [], 0
    try:
        limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        limit = 50
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    order = {
        "last": "last_seen DESC",
        "first": "first_seen ASC",
        "chat": "chat_count DESC, last_seen DESC",
        "gift": "gift_count DESC, last_seen DESC",
        "active": "(chat_count + gift_count * 3 + like_count) DESC, last_seen DESC",
    }.get(str(sort or "last"), "last_seen DESC")
    q = str(query or "").strip()
    where = ""
    params: list[Any] = []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where = (" WHERE (name LIKE ? ESCAPE '\\' OR fan_key LIKE ? ESCAPE '\\' "
                 "OR note LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')")
        params = [like, like, like, like]
    try:
        with _lock:
            conn = connect()
            total = int((conn.execute("SELECT COUNT(*) FROM fans" + where, params).fetchone() or [0])[0] or 0)
            rows = conn.execute(
                _FAN_SELECT + where + f" ORDER BY {order} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取粉丝列表失败：{}", exc)
        return [], 0
    return [_fan_row(r) for r in rows], total


def fan_count() -> int:
    if not ensure_schema():
        return 0
    try:
        with _lock:
            row = connect().execute("SELECT COUNT(*) FROM fans").fetchone()
    except sqlite3.Error:
        return 0
    return int(row[0] or 0) if row else 0


def _tags_text(tags: Any) -> str:
    if isinstance(tags, (list, tuple)):
        items = [str(t).strip() for t in tags]
    else:
        raw = str(tags or "")
        for sep in ("，", "、", ";", "；", " "):
            raw = raw.replace(sep, ",")
        items = [t.strip() for t in raw.split(",")]
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return ", ".join(seen[:20])


def fan_update(key: str, note: Any = None, tags: Any = None) -> dict[str, Any] | None:
    """更新主播维护的备注 / 标签（None = 不改这一项）。"""
    key = str(key or "").strip()
    if not key or not ensure_schema():
        return None
    fields: list[str] = []
    params: list[Any] = []
    if note is not None:
        fields.append("note = ?")
        params.append(str(note or "").strip()[:500])
    if tags is not None:
        fields.append("tags = ?")
        params.append(_tags_text(tags)[:300])
    if fields:
        try:
            with transaction() as conn:
                conn.execute("UPDATE fans SET " + ", ".join(fields) + " WHERE fan_key = ?",
                             (*params, key))
        except sqlite3.Error as exc:
            logger.warning("更新粉丝档案失败：{}", exc)
            return None
    return fan_get(key)


def fan_delete(key: str) -> bool:
    key = str(key or "").strip()
    if not key or not ensure_schema():
        return False
    try:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM fans WHERE fan_key = ?", (key,))
            return int(cur.rowcount or 0) > 0
    except sqlite3.Error as exc:
        logger.warning("删除粉丝档案失败：{}", exc)
        return False


def fan_recent_events(fan: dict[str, Any], limit: int = 30) -> list[dict[str, Any]]:
    if not fan or not ensure_schema():
        return []
    try:
        limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        limit = 30
    name = str(fan.get("name") or "")
    key = str(fan.get("key") or "")
    try:
        with _lock:
            rows = connect().execute(
                "SELECT ts, kind, user, content, gift_name, gift_count FROM events "
                "WHERE (user_id <> '' AND user_id = ?) OR (user <> '' AND user = ?) "
                "ORDER BY ts DESC LIMIT ?",
                (key, name or key, limit),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取粉丝最近事件失败：{}", exc)
        return []
    return [{"ts": float(r["ts"]), "kind": str(r["kind"]), "user": str(r["user"]),
             "content": str(r["content"] or ""), "giftName": str(r["gift_name"] or ""),
             "giftCount": int(r["gift_count"] or 0)} for r in rows]


def fan_context(name: str) -> str:
    """给 AI 回复用的观众档案摘要（纯文本）；没有档案返回空串。"""
    fan = fan_find(name)
    if not fan:
        return ""
    parts = [f"昵称：{fan['name'] or name}"]
    if fan["tags"]:
        parts.append("标签：" + "、".join(fan["tags"][:10]))
    if fan["note"]:
        parts.append("主播备注：" + fan["note"][:200])
    stats: list[str] = []
    if fan["chatCount"]:
        stats.append(f"累计发言 {fan['chatCount']} 条")
    if fan["giftCount"]:
        stats.append(f"送过 {fan['giftCount']} 次礼物")
    if fan["socialCount"]:
        stats.append("已关注")
    if fan["fansclubCount"]:
        stats.append("已加入粉丝团")
    if fan["memberCount"] >= 2:
        stats.append(f"进过直播间 {fan['memberCount']} 次")
    if stats:
        parts.append("；".join(stats))
    if fan["lastSeen"]:
        parts.append("最近活跃：" + time.strftime("%m-%d %H:%M", time.localtime(fan["lastSeen"])))
    return "；".join(parts)


def _top_gifts_query(conn: sqlite3.Connection, where: str, params: tuple[Any, ...],
                     limit: int = 10) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT gift_name AS name, COUNT(*) AS times, COALESCE(SUM(gift_count), 0) AS total "
        "FROM events WHERE kind = 'gift' AND gift_name <> ''" + where +
        " GROUP BY gift_name ORDER BY total DESC, times DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return [{"name": str(r["name"]), "times": int(r["times"] or 0),
             "total": int(r["total"] or 0)} for r in rows]


def _fan_note_lookup(conn: sqlite3.Connection, name: str, user_id: str) -> tuple[str, list[str]]:
    try:
        row = conn.execute(
            "SELECT note, tags FROM fans WHERE (fan_key = ? AND ? <> '') OR (name = ? AND ? <> '') "
            "OR fan_key = ? OR name = ? ORDER BY last_seen DESC LIMIT 1",
            (user_id or name, user_id, name, name, user_id or name, name),
        ).fetchone()
    except sqlite3.Error:
        return "", []
    if not row:
        return "", []
    raw = str(row["tags"] or "").replace("，", ",").replace("、", ",")
    tags = [t.strip() for t in raw.split(",") if t.strip()]
    return str(row["note"] or ""), tags


def _top_fans_query(conn: sqlite3.Connection, where: str, params: tuple[Any, ...],
                    limit: int = 10) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT user, MAX(user_id) AS user_id, "
        "SUM(CASE WHEN kind = 'chat' THEN 1 ELSE 0 END) AS chats, "
        "SUM(CASE WHEN kind = 'gift' THEN 1 ELSE 0 END) AS gifts, "
        "COALESCE(SUM(CASE WHEN kind = 'gift' THEN gift_count ELSE 0 END), 0) AS gift_total, "
        "COUNT(*) AS total FROM events WHERE user <> '' AND kind IN ('chat', 'gift')" + where +
        " GROUP BY user ORDER BY (chats + gifts * 3) DESC, gift_total DESC, total DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        name = str(r["user"])
        uid = str(r["user_id"] or "")
        note, tags = _fan_note_lookup(conn, name, uid)
        out.append({
            "user": name, "userId": uid,
            "chats": int(r["chats"] or 0), "gifts": int(r["gifts"] or 0),
            "giftTotal": int(r["gift_total"] or 0), "total": int(r["total"] or 0),
            "note": note, "tags": tags,
        })
    return out
