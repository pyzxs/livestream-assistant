# -*- coding: UTF-8 -*-
"""场次报表与总览统计。"""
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
from src.core.db._core import DAILY_COLUMNS, _lock, connect, ensure_schema
from src.core.db.events import _day_start, day_of, session_get
from src.core.db.fans import _top_fans_query, _top_gifts_query, fan_count



def session_report(sid: int) -> dict[str, Any] | None:
    """单场直播复盘：时长、事件构成、5 分钟曲线、top 粉丝 / 礼物。"""
    session = session_get(sid)
    if not session:
        return None
    sid = int(session["id"])
    started = float(session["startedAt"] or 0)
    ended = float(session["endedAt"] or 0) or time.time()
    duration = max(0.0, ended - started)
    report: dict[str, Any] = {
        "session": session, "duration": duration, "kinds": {}, "broadcasts": {},
        "buckets": [], "topFans": [], "topGifts": [],
    }
    if not ensure_schema():
        return report
    try:
        with _lock:
            conn = connect()
            report["kinds"] = {str(r["kind"]): int(r["n"] or 0) for r in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM events WHERE session_id = ? GROUP BY kind",
                (sid,)).fetchall()}
            report["broadcasts"] = {str(r["kind"]): int(r["n"] or 0) for r in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM broadcasts WHERE session_id = ? GROUP BY kind",
                (sid,)).fetchall()}
            bucket_rows = conn.execute(
                "SELECT CAST((ts - ?) / 300 AS INTEGER) AS bucket, kind, COUNT(*) AS n "
                "FROM events WHERE session_id = ? GROUP BY bucket, kind ORDER BY bucket",
                (started, sid),
            ).fetchall()
            report["topFans"] = _top_fans_query(conn, " AND session_id = ?", (sid,))
            report["topGifts"] = _top_gifts_query(conn, " AND session_id = ?", (sid,))
    except sqlite3.Error as exc:
        logger.warning("生成场次复盘失败：{}", exc)
        return report
    buckets: dict[int, dict[str, Any]] = {}
    for r in bucket_rows:
        idx = max(0, int(r["bucket"] or 0))
        item = buckets.setdefault(idx, {
            "minute": idx * 5, "start": started + idx * 300,
            "chat": 0, "gift": 0, "like": 0, "other": 0, "total": 0,
        })
        n = int(r["n"] or 0)
        kind = str(r["kind"] or "")
        if kind in ("chat", "gift", "like"):
            item[kind] += n
        else:
            item["other"] += n
        item["total"] += n
    if not buckets:
        report["buckets"] = []
        return report
    # 输出 0..最后桶的连续序列（空桶补零）：以前只给「有事件的桶」，
    # 前端柱状图横轴会跳分钟，看起来像每根柱子都挨着。
    max_bucket = int(duration // 300) if duration > 0 else 0
    last_idx = max(max_bucket, max(buckets.keys()))
    report["buckets"] = [
        buckets.get(idx) or {
            "minute": idx * 5, "start": started + idx * 300,
            "chat": 0, "gift": 0, "like": 0, "other": 0, "total": 0,
        }
        for idx in range(last_idx + 1)
    ]
    return report


def report_overview(days: int = 7) -> dict[str, Any]:
    """近 N 天总览：每日趋势、累计指标、top 粉丝 / 礼物、场次数量与总时长。

    口径统一为「含今天的最近 N 个自然日」（本地时区）：daily 补齐中间没有记录的日期，
    totals / activeFans / topFans / topGifts / sessions 也都从同一个起始零点开始算，
    不再出现「每日趋势是自然日有记录行、顶部指标却是滚动 N*24 小时」两套数字对不上。
    """
    try:
        days = max(1, min(90, int(days)))
    except (TypeError, ValueError):
        days = 7
    now = time.time()
    day0 = _day_start(now)
    dates = [day_of(day0 + 43200 - i * 86400) for i in range(days - 1, -1, -1)]
    since = day0 - (days - 1) * 86400
    empty = {name: 0 for name in DAILY_COLUMNS}
    out: dict[str, Any] = {
        "days": days,
        "daily": [{"date": d, **empty} for d in dates],
        "totals": dict(empty),
        "topFans": [], "topGifts": [], "sessions": {"count": 0, "duration": 0.0},
        "fanTotal": fan_count(), "activeFans": 0,
    }
    if not ensure_schema():
        return out
    try:
        with _lock:
            conn = connect()
            rows_by_date = {
                str(r["date"]): r for r in conn.execute(
                    f"SELECT date, {', '.join(DAILY_COLUMNS)} FROM daily_stats "
                    "WHERE date >= ? AND date <= ?", (dates[0], dates[-1]),
                ).fetchall()
            }
            daily = [
                ({"date": d, **{name: int(rows_by_date[d][name] or 0) for name in DAILY_COLUMNS}}
                 if d in rows_by_date else {"date": d, **empty})
                for d in dates
            ]
            out["daily"] = daily
            out["totals"] = {name: sum(int(row[name] or 0) for row in daily) for name in DAILY_COLUMNS}
            row = conn.execute(
                "SELECT COUNT(DISTINCT CASE WHEN user_id <> '' THEN user_id ELSE user END) AS n "
                "FROM events WHERE ts >= ? AND user <> ''", (since,)).fetchone()
            out["activeFans"] = int(row["n"] or 0) if row else 0
            out["topFans"] = _top_fans_query(conn, " AND ts >= ?", (since,), limit=10)
            out["topGifts"] = _top_gifts_query(conn, " AND ts >= ?", (since,), limit=10)
            rows = conn.execute(
                "SELECT started_at, ended_at FROM live_sessions WHERE started_at >= ?", (since,)).fetchall()
            out["sessions"] = {
                "count": len(rows),
                "duration": sum(max(0.0, (float(r["ended_at"] or 0) or now) - float(r["started_at"] or 0))
                                for r in rows),
            }
    except sqlite3.Error as exc:
        logger.warning("生成复盘总览失败：{}", exc)
    return out
