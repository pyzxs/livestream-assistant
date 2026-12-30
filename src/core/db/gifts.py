# -*- coding: UTF-8 -*-
"""礼物规则与礼物目录数据访问。"""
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
from src.core.db._core import _lock, _writer, connect, ensure_schema, meta_get, transaction



GIFT_LEARN_SQL = (
    "INSERT INTO gift_catalog (gift_id, name, updated_at) VALUES (?, ?, ?) "
    "ON CONFLICT(gift_id) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at"
)


def learn_gift(gift_id: int, name: str) -> bool:
    """学到一个「礼物 id ↔ 名称」：只入队，不阻塞采集。"""
    try:
        gid = int(gift_id or 0)
    except (TypeError, ValueError):
        return False
    name = str(name or "").strip()
    if gid <= 0 or not name or not ensure_schema():
        return False
    return _writer.submit(GIFT_LEARN_SQL, (gid, name, time.time()))


# ── 直播源礼物规则（配置 JSON → 独立表） ──
GIFT_RULES_FLAG = "gift_rules_table_v1"
GIFT_RULE_FIELDS = (
    "source", "name", "value", "match", "every", "cooldown", "max_repeat",
    "action_type", "text", "media", "video_frame", "video_trans",
    "cont_type", "cont_text", "cont_media", "cont_video_frame", "cont_video_trans",
    "follow_type", "follow_text", "follow_media", "follow_video_frame", "follow_video_trans",
    "icon", "enabled", "reply",
)


def gift_rules_ready() -> bool:
    """拆表迁移是否已经跑过（迁移后空表也合法，不能拿「0 行」判断未迁移）。"""
    try:
        return meta_get(GIFT_RULES_FLAG, "") == "1"
    except Exception:  # noqa: BLE001
        return False


def load_gift_rules() -> list[dict[str, Any]] | None:
    """读礼物规则；未迁移/库里读不到返回 None，让调用方回退 config JSON。"""
    if not gift_rules_ready():
        return None
    try:
        with connect() as conn:
            rows = conn.execute(
                "SELECT source,name,value,match,every,cooldown,max_repeat,"
                "action_type,text,media,video_frame,video_trans,"
                "cont_type,cont_text,cont_media,cont_video_frame,cont_video_trans,"
                "follow_type,follow_text,follow_media,follow_video_frame,follow_video_trans,"
                "icon,enabled,reply "
                "FROM gift_rules ORDER BY id"
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取礼物规则表失败：{}", exc)
        return None
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(zip(GIFT_RULE_FIELDS, row))
        item["value"] = int(item.get("value") or 0)
        item["every"] = max(1, int(item.get("every") or 1))
        item["cooldown"] = max(0.0, float(item.get("cooldown") or 0))
        item["max_repeat"] = max(1, int(item.get("max_repeat") or 20))
        item["enabled"] = bool(item.get("enabled"))
        out.append(item)
    return out


# gift_rules 的列顺序：INSERT 与 SELECT 共用一份，差量比较时才有可比性。
_GIFT_RULE_COLUMNS = (
    "source", "name", "value", "match", "every", "cooldown", "max_repeat",
    "action_type", "text", "media", "video_frame", "video_trans",
    "cont_type", "cont_text", "cont_media", "cont_video_frame", "cont_video_trans",
    "follow_type", "follow_text", "follow_media", "follow_video_frame", "follow_video_trans",
    "icon", "enabled", "reply", "created_at", "updated_at",
)
# 最后两列 created_at / updated_at 由写入时的 now 填；比差量时只比前面的数据列：
# 时间戳每次都会变，比它们等于「永远有差异」。
_GIFT_RULE_WRITE_COLUMNS = len(_GIFT_RULE_COLUMNS) - 2


def save_gift_rules(rules: Iterable[dict[str, Any]]) -> bool:
    """整表替换礼物规则（配置保存时调用）；一次事务，失败返回 False。"""
    now = time.time()
    rows: list[tuple] = []
    seen: set[tuple[str, str, str]] = set()
    for rule in rules:
        key = (str(rule.get("source") or ""), str(rule.get("name") or ""),
               str(rule.get("match") or "exact"))
        if key in seen:          # 老配置可能有重复 (source,name,match)：表上唯一，保留最后一条
            continue
        seen.add(key)
        values = [str(rule.get(key) or "") for key in GIFT_RULE_FIELDS]
        # 字段顺序和 GIFT_RULE_FIELDS 一致，只把数值/布尔列转回 SQLite 类型
        data = dict(zip(GIFT_RULE_FIELDS, values))
        # 转场没填按 none（直接切）写：老配置 / 只传部分字段的调用方也保持一致
        for key in ("video_trans", "cont_video_trans", "follow_video_trans"):
            data[key] = data[key] or "none"
        rows.append((
            str(data["source"]), str(data["name"]), int(rule.get("value") or 0),
            str(data["match"] or "exact"), max(1, int(rule.get("every") or 1)),
            max(0.0, float(rule.get("cooldown") or 0)),
            max(1, int(rule.get("max_repeat") or 20)),
            str(data["action_type"] or "text"), str(data["text"]), str(data["media"]),
            str(data["video_frame"]), str(data["video_trans"]),
            str(data["cont_type"]), str(data["cont_text"]), str(data["cont_media"]),
            str(data["cont_video_frame"]), str(data["cont_video_trans"]),
            str(data["follow_type"]), str(data["follow_text"]), str(data["follow_media"]),
            str(data["follow_video_frame"]), str(data["follow_video_trans"]),
            str(data["icon"]), 1 if rule.get("enabled") else 0, str(data["reply"]), now, now,
        ))
    try:
        with transaction() as conn:
            # 差量写：配置保存一天要跑几百次，而绝大多数保存跟礼物规则无关。
            # 原来无条件 DELETE 全表 + 重新插入 280 行（还要连带维护索引），
            # 现在先比一遍，没变就一次写都不做。
            old_rows = {
                (str(r["source"]), str(r["name"]), str(r["match"])):
                    tuple(r)[:_GIFT_RULE_WRITE_COLUMNS]
                for r in conn.execute(
                    f"SELECT {','.join(_GIFT_RULE_COLUMNS)} FROM gift_rules").fetchall()
            }
            incoming = {(r[0], r[1], r[3]): r for r in rows}   # (source, name, match)
            stale = [(s, n, m) for (s, n, m) in old_rows if (s, n, m) not in incoming]
            changed = [r for key, r in incoming.items()
                       if old_rows.get(key) is None
                       or old_rows[key] != tuple(r[:_GIFT_RULE_WRITE_COLUMNS])]
            if stale:
                conn.executemany(
                    "DELETE FROM gift_rules WHERE source=? AND name=? AND match=?", stale)
            if changed:
                # 列清单 / 占位符都从 _GIFT_RULE_COLUMNS 生成，加新字段不用再数问号
                insert_cols = ",".join(_GIFT_RULE_COLUMNS)
                placeholders = ",".join("?" for _ in _GIFT_RULE_COLUMNS)
                conn.executemany(
                    f"INSERT INTO gift_rules ({insert_cols}) VALUES ({placeholders}) "
                    "ON CONFLICT(source,name,match) DO UPDATE SET "
                    + ",".join(f"{c}=excluded.{c}" for c in _GIFT_RULE_COLUMNS
                               if c not in ("source", "name", "match", "created_at")),
                    changed)
            if stale or changed:
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (GIFT_RULES_FLAG, "1"))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("写入礼物规则表失败：{}", exc)
        return False


def gift_name(gift_id: int) -> str:
    """按礼物 id 反查名称；查不到返回空串。"""
    try:
        gid = int(gift_id or 0)
    except (TypeError, ValueError):
        return ""
    if gid <= 0 or not ensure_schema():
        return ""
    try:
        with _lock:
            row = connect().execute(
                "SELECT name FROM gift_catalog WHERE gift_id = ?", (gid,)
            ).fetchone()
    except sqlite3.Error:
        return ""
    return str(row["name"]) if row else ""


def gift_catalog(limit: int = 200) -> list[dict[str, Any]]:
    """学到的礼物字典，最近更新的在前。"""
    if not ensure_schema():
        return []
    try:
        with _lock:
            rows = connect().execute(
                "SELECT gift_id, name, updated_at FROM gift_catalog ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取礼物字典失败：{}", exc)
        return []
    return [{"gift_id": int(r["gift_id"]), "name": str(r["name"]), "updated_at": float(r["updated_at"] or 0)}
            for r in rows]


def gift_stats(days: int = 7, limit: int = 100) -> list[dict[str, Any]]:
    """最近 N 天收到的礼物，按总数量倒序（礼物名来自事件本身）。"""
    if not ensure_schema():
        return []
    try:
        days = max(1, int(days))
    except (TypeError, ValueError):
        days = 7
    since = time.time() - days * 86400
    try:
        with _lock:
            rows = connect().execute(
                "SELECT gift_name AS name, COUNT(*) AS times, "
                "COALESCE(SUM(gift_count), 0) AS total, COUNT(DISTINCT user) AS users "
                "FROM events WHERE kind = 'gift' AND ts >= ? AND gift_name <> '' "
                "GROUP BY gift_name ORDER BY total DESC, times DESC LIMIT ?",
                (since, max(1, int(limit))),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取礼物统计失败：{}", exc)
        return []
    return [{"name": str(r["name"]), "times": int(r["times"] or 0),
             "total": int(r["total"] or 0), "users": int(r["users"] or 0)} for r in rows]
