# -*- coding: UTF-8 -*-
"""事件、播报记录、场次与统计的数据访问。"""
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
from src.core.db._core import DAILY_COLUMNS, EVENT_DAILY_COLUMNS, _lock, _writer, connect, ensure_schema, transaction



EVENT_SQL = ("INSERT INTO events (ts, kind, user, user_id, content, gift_name, gift_count, source, raw_json, session_id) "
             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
BROADCAST_SQL = "INSERT INTO broadcasts (ts, text, kind, source, session_id) VALUES (?, ?, ?, ?, ?)"

# 事件原文是否落库（默认关，见 record_event 里的说明）
_RAW_EVENT_JSON = str(os.environ.get("LIVESTREAM_RAW_EVENT_JSON", "")).strip().lower() in (
    "1", "true", "yes", "on")

# 当前直播场次 id（0 = 不在场次里）：record_event / record_broadcast 落库时带上，
# 「系统设置 › 直播场次 › 清理数据」就按它删本场产生的弹幕 / 回复，不误伤别的场次。
_session_id = 0


def set_session_id(sid: Any) -> None:
    global _session_id
    try:
        _session_id = max(0, int(sid or 0))
    except (TypeError, ValueError):
        _session_id = 0


def current_session_id() -> int:
    return _session_id


def _daily_sql(column: str) -> str:
    seeds = ",".join("1" if name == column else "0" for name in DAILY_COLUMNS)
    bumps = ",".join(f"{name} = {name} + {1 if name == column else 0}" for name in DAILY_COLUMNS)
    return (f"INSERT INTO daily_stats (date, {', '.join(DAILY_COLUMNS)}) VALUES (?, {seeds}) "
            f"ON CONFLICT(date) DO UPDATE SET {bumps}")


_DAILY_EVENT_SQL = {kind: _daily_sql(column) for kind, column in EVENT_DAILY_COLUMNS.items()}
_DAILY_BROADCAST_SQL = _daily_sql("broadcasts")

# 粉丝档案热路径累加：chat/gift/like/social/member/fansclub 六类事件按事件类型给对应列 +1。
FAN_EVENT_COLUMNS = {
    "chat": "chat_count",
    "gift": "gift_count",
    "like": "like_count",
    "social": "social_count",
    "member": "member_count",
    "fansclub": "fansclub_count",
}
FAN_COUNT_COLUMNS = tuple(FAN_EVENT_COLUMNS.values())


def _fan_upsert_sql(column: str) -> str:
    counts = ", ".join(FAN_COUNT_COLUMNS)
    seeds = ", ".join("1" if name == column else "0" for name in FAN_COUNT_COLUMNS)
    bumps = ", ".join(f"{name} = fans.{name} + excluded.{name}" for name in FAN_COUNT_COLUMNS)
    return (
        f"INSERT INTO fans (fan_key, user_id, name, first_seen, last_seen, last_message, {counts}) "
        f"VALUES (?, ?, ?, ?, ?, ?, {seeds}) "
        f"ON CONFLICT(fan_key) DO UPDATE SET "
        f"user_id = CASE WHEN excluded.user_id <> '' THEN excluded.user_id ELSE fans.user_id END, "
        f"name = CASE WHEN excluded.name <> '' THEN excluded.name ELSE fans.name END, "
        f"first_seen = MIN(fans.first_seen, excluded.first_seen), "
        f"last_seen = MAX(fans.last_seen, excluded.last_seen), "
        f"last_message = CASE WHEN excluded.last_message <> '' THEN excluded.last_message ELSE fans.last_message END, "
        f"{bumps}"
    )


_FAN_EVENT_SQL = {kind: _fan_upsert_sql(column) for kind, column in FAN_EVENT_COLUMNS.items()}


def day_of(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts if ts else time.time()))


def _day_start(ts: float | None = None) -> float:
    """本地时间当天 00:00 的时间戳（复盘总览按自然日对齐用）。"""
    lt = time.localtime(ts if ts else time.time())
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def record_event(event: Any) -> bool:
    """把收到的事件写进 events（不阻塞事件循环：只入队）。"""
    if event is None or not ensure_schema():
        return False
    ts = float(getattr(event, "ts", 0) or time.time())
    kind = str(getattr(event, "kind", "") or "")
    # 上游原文（raw_json）全仓只写不读：recent_events / gift_stats / stats 都不取这一列。
    # events 是行数最多、增长最快的表，每行再背一份完整报文只会让库膨胀 2~5 倍，
    # 所以默认落 '{}'；排查抓包问题时用 LIVESTREAM_RAW_EVENT_JSON=1 打开。
    raw = getattr(event, "raw", None)
    raw_json = "{}"
    if raw and _RAW_EVENT_JSON:
        try:
            raw_json = json.dumps(raw, ensure_ascii=False, default=str)
        except (TypeError, ValueError):  # pragma: no cover
            raw_json = "{}"
    params = (
        ts,
        kind,
        str(getattr(event, "user", "") or ""),
        str(getattr(event, "user_id", "") or ""),
        str(getattr(event, "content", "") or ""),
        str(getattr(event, "gift_name", "") or ""),
        int(getattr(event, "gift_count", 0) or 0),
        str(getattr(event, "source", "") or ""),
        raw_json,
        _session_id,
    )
    ok = _writer.submit(EVENT_SQL, params)
    fan_sql = _FAN_EVENT_SQL.get(kind)
    fan_key = str(params[3] or "") or str(params[2] or "")
    if fan_sql is not None and fan_key:
        message = str(params[4] or "")[:200] if kind == "chat" else ""
        _writer.submit(fan_sql, (fan_key, str(params[3] or ""), str(params[2] or ""), ts, ts, message))
    daily = _DAILY_EVENT_SQL.get(kind)
    if daily is not None:
        _writer.submit(daily, (day_of(ts),))
    return ok


def record_broadcast(ts: float, text: str, kind: str, source: str = "local") -> bool:
    """记一条真正播出去的播报。"""
    if not ensure_schema():
        return False
    ts = float(ts or time.time())
    ok = _writer.submit(BROADCAST_SQL, (ts, str(text or ""), str(kind or ""), str(source or ""), _session_id))
    _writer.submit(_DAILY_BROADCAST_SQL, (day_of(ts),))
    return ok


def _session_row(row: Any) -> dict[str, Any]:
    """把 live_sessions 的一行转成界面直接能用的 dict（ops 是 JSON 数组）。"""
    try:
        ops = json.loads(str(row["ops"] or "[]"))
    except (ValueError, TypeError):
        ops = []
    if not isinstance(ops, list):
        ops = []
    return {
        "id": int(row["id"]),
        "startedAt": float(row["started_at"] or 0),
        "endedAt": float(row["ended_at"] or 0),
        "source": str(row["source"] or ""),
        "sourceName": str(row["source_name"] or ""),
        "trigger": str(row["trigger"] or "auto"),
        "note": str(row["note"] or ""),
        "ops": [o for o in ops if isinstance(o, dict)][-50:],
        "events": int(row["event_count"] or 0) if "event_count" in row.keys() else 0,
        "chats": int(row["chat_count"] or 0) if "chat_count" in row.keys() else 0,
        "gifts": int(row["gift_count"] or 0) if "gift_count" in row.keys() else 0,
        "broadcasts": int(row["broadcast_count"] or 0) if "broadcast_count" in row.keys() else 0,
        "live": float(row["ended_at"] or 0) <= 0,
    }


_SESSION_SELECT = """
    SELECT s.*,
           (SELECT COUNT(*) FROM events e WHERE e.session_id = s.id) AS event_count,
           (SELECT COUNT(*) FROM events e WHERE e.session_id = s.id AND e.kind = 'chat') AS chat_count,
           (SELECT COUNT(*) FROM events e WHERE e.session_id = s.id AND e.kind = 'gift') AS gift_count,
           (SELECT COUNT(*) FROM broadcasts b WHERE b.session_id = s.id) AS broadcast_count
      FROM live_sessions s
"""


def session_active() -> dict[str, Any] | None:
    """当前「进行中」的场次（同时只会有一场）。"""
    if not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(_SESSION_SELECT + " WHERE s.ended_at <= 0 ORDER BY s.id DESC LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取当前直播场次失败：{}", exc)
        return None
    return _session_row(row) if row else None


def session_get(sid: int) -> dict[str, Any] | None:
    if not ensure_schema():
        return None
    try:
        with _lock:
            row = connect().execute(_SESSION_SELECT + " WHERE s.id = ?", (int(sid),)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取直播场次失败：{}", exc)
        return None
    return _session_row(row) if row else None


def session_list(limit: int = 60, offset: int = 0) -> list[dict[str, Any]]:
    if not ensure_schema():
        return []
    try:
        limit = max(1, min(500, int(limit)))
    except (TypeError, ValueError):
        limit = 60
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    try:
        with _lock:
            rows = connect().execute(
                _SESSION_SELECT + " ORDER BY s.started_at DESC, s.id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取直播场次列表失败：{}", exc)
        return []
    return [_session_row(r) for r in rows]


def session_count() -> int:
    """场次总数（分页用）。"""
    if not ensure_schema():
        return 0
    try:
        with _lock:
            row = connect().execute("SELECT COUNT(*) FROM live_sessions").fetchone()
    except sqlite3.Error as exc:
        logger.warning("读取直播场次总数失败：{}", exc)
        return 0
    return int(row[0] or 0) if row else 0


def session_clear_ended() -> dict[str, int]:
    """一键清空：删掉所有已结束场次及其弹幕/礼物/播报，保留进行中的那一场。"""
    if not ensure_schema():
        return {"sessions": 0, "events": 0, "broadcasts": 0}
    try:
        with transaction() as conn:
            ids = [int(r[0]) for r in conn.execute(
                "SELECT id FROM live_sessions WHERE ended_at > 0").fetchall()]
            if not ids:
                return {"sessions": 0, "events": 0, "broadcasts": 0}
            marks = ",".join("?" for _ in ids)
            ev = conn.execute(f"DELETE FROM events WHERE session_id IN ({marks})", ids).rowcount
            bc = conn.execute(f"DELETE FROM broadcasts WHERE session_id IN ({marks})", ids).rowcount
            ss = conn.execute(f"DELETE FROM live_sessions WHERE id IN ({marks})", ids).rowcount
    except sqlite3.Error as exc:
        logger.warning("一键清空直播场次失败：{}", exc)
        return {"sessions": 0, "events": 0, "broadcasts": 0}
    logger.info("一键清空直播场次：{} 场，弹幕/礼物 {} 条，播报 {} 条", ss, ev, bc)
    return {"sessions": int(ss or 0), "events": int(ev or 0), "broadcasts": int(bc or 0)}


HISTORY_KEEP_DAYS = 90


def prune_history(keep_days: int = HISTORY_KEEP_DAYS) -> dict[str, int]:
    """按时间淘汰 events / broadcasts（启动时跑一次），并把受影响的 daily_stats 重算。

    以前只有「按场次清」三条路径（session_clear_ended / session_purge / session_delete），
    而开播前、库不可用期间落的事件 session_id 全是 0，永远清不掉 —— events 是唯一随直播
    时长无界增长的表，库文件只涨不缩，整库备份 zip 也跟着变大。
    """
    out = {"events": 0, "broadcasts": 0, "days": 0}
    if not ensure_schema():
        return out
    try:
        days = int(keep_days)
    except (TypeError, ValueError):
        days = HISTORY_KEEP_DAYS
    if days <= 0:
        return out
    cutoff = time.time() - days * 86400
    cutoff_day = day_of(cutoff)
    try:
        with transaction() as conn:
            out["events"] = int(conn.execute(
                "DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount or 0)
            out["broadcasts"] = int(conn.execute(
                "DELETE FROM broadcasts WHERE ts < ?", (cutoff,)).rowcount or 0)
            if out["events"] or out["broadcasts"]:
                stale_days = [str(r[0]) for r in conn.execute(
                    "SELECT date FROM daily_stats WHERE date < ?", (cutoff_day,)).fetchall()]
                _rebuild_daily(conn, stale_days)
                out["days"] = len(stale_days)
    except sqlite3.Error as exc:
        logger.warning("清理历史数据失败：{}", exc)
        return {"events": 0, "broadcasts": 0, "days": 0}
    if out["events"] or out["broadcasts"]:
        logger.info("历史数据保留 {} 天：清掉弹幕/礼物 {} 条、播报 {} 条，重算 {} 天统计",
                    days, out["events"], out["broadcasts"], out["days"])
        # 删了大量行之后文件不会自己缩：超过 5000 行就顺手 VACUUM 一次（启动阶段，代价可接受）
        if (out["events"] + out["broadcasts"]) >= 5000:
            try:
                with _lock:
                    connect().execute("VACUUM")
                logger.info("已 VACUUM 收缩数据库文件")
            except sqlite3.Error as exc:  # pragma: no cover - 收缩失败不影响功能
                logger.warning("VACUUM 失败（不影响使用）：{}", exc)
    return out


def session_start(source: str = "", source_name: str = "", trigger: str = "auto",
                  started_at: float | None = None) -> int:
    """新开一场直播，返回场次 id（库不可用时返回 0，调用方当没这回事）。"""
    if not ensure_schema():
        return 0
    ts = float(started_at or time.time())
    try:
        with transaction() as conn:
            cur = conn.execute(
                "INSERT INTO live_sessions (started_at, source, source_name, trigger) VALUES (?, ?, ?, ?)",
                (ts, str(source or ""), str(source_name or ""), str(trigger or "auto")),
            )
            sid = int(cur.lastrowid or 0)
    except sqlite3.Error as exc:
        logger.warning("写入直播场次失败：{}", exc)
        return 0
    logger.info("直播场次开始 #{}（{}）", sid, source_name or source or "本地")
    return sid


def session_set_source(sid: int, source: str, source_name: str = "") -> bool:
    """开场时只开了播报（类型=本地），后来又接了直播源：把类型补成平台名。"""
    if not ensure_schema() or int(sid or 0) <= 0:
        return False
    try:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE live_sessions SET source = ?, source_name = ? "
                "WHERE id = ? AND (source = '' OR source = 'local')",
                (str(source or ""), str(source_name or ""), int(sid)),
            )
            return int(cur.rowcount or 0) > 0
    except sqlite3.Error as exc:
        logger.warning("更新直播场次类型失败：{}", exc)
        return False


def session_close(sid: int, ended_at: float | None = None, note: str = "") -> bool:
    if not ensure_schema() or int(sid or 0) <= 0:
        return False
    ts = float(ended_at if ended_at is not None else time.time())
    try:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE live_sessions SET ended_at = ?, note = ? WHERE id = ? AND ended_at <= 0",
                (ts, str(note or ""), int(sid)),
            )
            changed = int(cur.rowcount or 0) > 0
    except sqlite3.Error as exc:
        logger.warning("结束直播场次失败：{}", exc)
        return False
    if changed:
        logger.info("直播场次结束 #{}：{}", sid, note or "")
    return changed


def session_close_open(note: str = "程序重启，自动结束上一场") -> int:
    """启动收尾：上次没正常退出（崩溃 / 强杀）留下的场次补一个结束时间。

    结束时间取「这一场最后一条事件 / 播报」而不是启动的这一刻——否则昨晚崩的场次
    会被记成一直播到今天开机，时长变成十几个小时。没有任何数据就按开始时间算。
    """
    if not ensure_schema():
        return 0
    try:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE live_sessions SET ended_at = MAX("
                "  started_at,"
                "  COALESCE((SELECT MAX(ts) FROM events WHERE session_id = live_sessions.id), 0),"
                "  COALESCE((SELECT MAX(ts) FROM broadcasts WHERE session_id = live_sessions.id), 0)"
                "), note = ? WHERE ended_at <= 0",
                (str(note or ""),),
            )
            return int(cur.rowcount or 0)
    except sqlite3.Error as exc:
        logger.warning("收尾未结束的直播场次失败：{}", exc)
        return 0


def session_append_op(sid: int, action: str, detail: str = "") -> bool:
    """往场次里记一条操作（开始/停止播报、打开/关闭视频画面、清理数据……）。"""
    if not ensure_schema() or int(sid or 0) <= 0:
        return False
    item = {"ts": time.time(), "action": str(action or ""), "detail": str(detail or "")}
    try:
        with transaction() as conn:
            row = conn.execute("SELECT ops FROM live_sessions WHERE id = ?", (int(sid),)).fetchone()
            if not row:
                return False
            try:
                ops = json.loads(str(row["ops"] or "[]"))
            except (ValueError, TypeError):
                ops = []
            if not isinstance(ops, list):
                ops = []
            ops.append(item)
            conn.execute(
                "UPDATE live_sessions SET ops = ? WHERE id = ?",
                (json.dumps(ops[-100:], ensure_ascii=False), int(sid)),
            )
    except sqlite3.Error as exc:
        logger.warning("记录场次操作失败：{}", exc)
        return False
    return True


def _rebuild_daily(conn: sqlite3.Connection, dates: set[str]) -> None:
    """按 events / broadcasts 重算某几天的 daily_stats（清理场次后不让统计留着幽灵数据）。"""
    upsert = (
        f"INSERT INTO daily_stats (date, {', '.join(DAILY_COLUMNS)}) "
        f"VALUES (?, {', '.join('?' for _ in DAILY_COLUMNS)}) "
        "ON CONFLICT(date) DO UPDATE SET " + ", ".join(f"{c} = excluded.{c}" for c in DAILY_COLUMNS)
    )
    for day in dates:
        if not day:
            continue
        try:
            start = datetime.strptime(day, "%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        # 用 ts 的半开区间而不是 strftime()：列上套函数会让 idx_events_ts / idx_broadcasts_ts
        # 完全失效，按天循环时每次全表扫，清半年历史能把写事务锁住好几分钟。
        ts_from = int(start.timestamp())
        ts_to = int((start + timedelta(days=1)).timestamp())
        counts = {c: 0 for c in DAILY_COLUMNS}
        rows = conn.execute(
            "SELECT kind, COUNT(*) AS n FROM events "
            "WHERE ts >= ? AND ts < ? GROUP BY kind",
            (ts_from, ts_to),
        ).fetchall()
        for r in rows:
            col = EVENT_DAILY_COLUMNS.get(str(r["kind"]))
            if col:
                counts[col] += int(r["n"] or 0)
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM broadcasts WHERE ts >= ? AND ts < ?",
            (ts_from, ts_to),
        ).fetchone()
        counts["broadcasts"] = int(row["n"] or 0) if row else 0
        conn.execute(upsert, (day, *[counts[c] for c in DAILY_COLUMNS]))


def session_purge(sid: int) -> dict[str, int]:
    """清掉这一场产生的弹幕 / 礼物 / 回复记录（场次本身保留，计数归零）。"""
    if not ensure_schema() or int(sid or 0) <= 0:
        return {"events": 0, "broadcasts": 0}
    sid = int(sid)
    try:
        with transaction() as conn:
            days = {
                str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT strftime('%Y-%m-%d', ts, 'unixepoch', 'localtime') FROM ("
                    "SELECT ts FROM events WHERE session_id = ? UNION ALL "
                    "SELECT ts FROM broadcasts WHERE session_id = ?)",
                    (sid, sid),
                ).fetchall() if r and r[0]
            }
            ev = int(conn.execute("DELETE FROM events WHERE session_id = ?", (sid,)).rowcount or 0)
            bc = int(conn.execute("DELETE FROM broadcasts WHERE session_id = ?", (sid,)).rowcount or 0)
            _rebuild_daily(conn, days)
    except sqlite3.Error as exc:
        logger.warning("清理直播场次数据失败：{}", exc)
        return {"events": 0, "broadcasts": 0}
    logger.info("清理直播场次 #{} 的数据：弹幕/礼物 {} 条、播报 {} 条", sid, ev, bc)
    return {"events": ev, "broadcasts": bc}


def session_delete(sid: int, purge: bool = True) -> bool:
    """删掉一场的记录；purge=True 时连这一场产生的数据一起清掉。"""
    if not ensure_schema() or int(sid or 0) <= 0:
        return False
    sid = int(sid)
    if purge:
        session_purge(sid)
    try:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM live_sessions WHERE id = ?", (sid,))
            return int(cur.rowcount or 0) > 0
    except sqlite3.Error as exc:
        logger.warning("删除直播场次失败：{}", exc)
        return False


def event_counts() -> dict[str, int]:
    if not ensure_schema():
        return {}
    try:
        with _lock:
            rows = connect().execute(
                "SELECT kind, COUNT(*) AS n FROM events GROUP BY kind ORDER BY kind"
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("统计事件失败：{}", exc)
        return {}
    return {str(r["kind"]): int(r["n"]) for r in rows}


def broadcast_counts() -> dict[str, int]:
    if not ensure_schema():
        return {}
    try:
        with _lock:
            rows = connect().execute(
                "SELECT kind, COUNT(*) AS n FROM broadcasts GROUP BY kind ORDER BY kind"
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("统计播报失败：{}", exc)
        return {}
    return {str(r["kind"]): int(r["n"]) for r in rows}


def counts() -> dict[str, int]:
    """事件 + 播报按类别合并（沿用老口径：counts['gift'] = 收到礼物数 + 礼物答谢播报数）。"""
    merged: dict[str, int] = {}
    for source in (event_counts(), broadcast_counts()):
        for key, value in source.items():
            merged[key] = merged.get(key, 0) + value
    return merged


def total_events() -> int:
    return sum(event_counts().values())


def total_broadcasts() -> int:
    return sum(broadcast_counts().values())


def daily_stats(days: int = 30) -> list[dict[str, Any]]:
    if not ensure_schema():
        return []
    try:
        with _lock:
            rows = connect().execute(
                f"SELECT date, {', '.join(DAILY_COLUMNS)} FROM daily_stats ORDER BY date DESC LIMIT ?",
                (max(1, int(days)),),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取每日统计失败：{}", exc)
        return []
    return [{"date": str(r["date"]), **{name: int(r[name] or 0) for name in DAILY_COLUMNS}}
            for r in rows]


def recent_events(limit: int = 100) -> list[dict[str, Any]]:
    if not ensure_schema():
        return []
    try:
        with _lock:
            rows = connect().execute(
                "SELECT ts, kind, user, content FROM events ORDER BY id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取事件历史失败：{}", exc)
        return []
    return [{"ts": float(r["ts"]), "kind": str(r["kind"]), "user": str(r["user"]),
             "content": str(r["content"])} for r in rows]
