# -*- coding: UTF-8 -*-
"""数据库备份、替换、清空与统计。"""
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
from src.core.db._core import CONFIG_SECTIONS_FLAG, _lock, _unavailable, _writer, close_all, connect, db_path, ensure_schema, transaction
from src.core.db.migrate import MIGRATED_FLAG
from src.core.db.events import total_broadcasts, total_events



def backup_to(dest: str | Path) -> bool:
    """用 sqlite3 backup API 导出一致性快照（WAL 下也安全）。"""
    if not ensure_schema():
        return False
    _writer.flush(5.0)
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        try:
            target.unlink()
        except OSError:  # pragma: no cover
            pass
    try:
        with _lock:
            src = connect()
            out = sqlite3.connect(str(target))
            try:
                src.backup(out)
            finally:
                out.close()
        return True
    except (sqlite3.Error, OSError) as exc:
        logger.warning("导出本地数据库快照失败：{}", exc)
        return False


def replace_db_file(source: str | Path) -> bool:
    """用外部文件替换整库（还原备份用）：先关连接，再换文件并重建表。"""
    src = Path(source)
    if not src.exists():
        return False
    close_all()
    target = db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm"):
        extra = Path(str(target) + suffix)
        if extra.exists():
            try:
                extra.unlink()
            except OSError:  # pragma: no cover
                pass
    try:
        src.replace(target)
    except OSError as exc:
        logger.warning("替换本地数据库失败：{}", exc)
        return False
    global _unavailable
    _unavailable = False
    return ensure_schema()


def reset_content() -> None:
    """清空 config / library / keywords（老格式备份还原时用，事件历史保留）。"""
    if not ensure_schema():
        return
    try:
        with transaction() as conn:
            conn.execute("DELETE FROM config")
            conn.execute("DELETE FROM library")
            conn.execute("DELETE FROM keywords")
            # 老格式还原后要重新从解压出来的文件导入一次
            conn.execute("DELETE FROM meta WHERE key = ?", (MIGRATED_FLAG,))
            conn.execute("DELETE FROM meta WHERE key = ?", (CONFIG_SECTIONS_FLAG,))
    except sqlite3.Error as exc:  # pragma: no cover
        logger.warning("清空本地数据库内容失败：{}", exc)


def stats() -> dict[str, Any]:
    return {
        "path": str(db_path()),
        "available": not _unavailable,
        "writer": _writer.status(),
        "events": total_events(),
        "broadcasts": total_broadcasts(),
    }
