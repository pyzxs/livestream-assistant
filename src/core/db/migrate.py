# -*- coding: UTF-8 -*-
"""一次性迁移标记、旧文件导入与空库引导。"""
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
from src.core.db._core import _meta_get, _meta_set, close_all, db_path, ensure_schema, init_schema, load_config_data, save_config_data
from src.core.db.keywords import keyword_get, keyword_put
from src.core.db.library import library_put



def _strip_txt(name: str) -> str:
    cleaned = str(name or "").strip()
    while True:
        lowered = cleaned.lower()
        if lowered.endswith(".txt") and len(cleaned) > 4:
            cleaned = cleaned[:-4].strip().strip(".")
            continue
        break
    return cleaned

MIGRATED_FLAG = "files_migrated"


def _read_config_files_payload() -> dict[str, Any] | None:
    """读 data/config/*.json 镜像（已经拆段的安装、或只带配置文件的备份包）。"""
    try:
        from src.config import read_config_files
    except Exception as exc:  # pragma: no cover - 导入失败按「没有」处理
        logger.warning("读取配置镜像失败：{}", exc)
        return None
    try:
        return read_config_files()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 data/config/*.json 失败：{}", exc)
        return None


def migrate_from_files() -> dict[str, int]:
    """把老格式（config.json + 三个素材目录的 txt）搬进库。

    只在「库还是新的」时导一次：config 看库里有没有配置行；素材/关键词看 meta 里的
    一次性标记（否则用户删掉的条目会被残留 txt 在下次启动复活）。导入不覆盖库内已有
    数据，原文件也不删，继续作为导出载体。
    """
    imported = {"config": 0, "library": 0, "keywords": 0}
    if not ensure_schema():
        return imported

    if load_config_data() is None:
        raw = _read_config_files_payload()
        if raw is None:
            # 再往前是单文件镜像时代（2026-12 之前）：config.json 还在就导一次
            from src.config import CONFIG_PATH

            if Path(CONFIG_PATH).exists():
                try:
                    raw = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    logger.warning("旧配置读取失败，跳过导入：{}", exc)
                    raw = None
        if isinstance(raw, dict) and raw and save_config_data(raw):
            imported["config"] = 1

    if _meta_get(MIGRATED_FLAG) == "1":
        logger.info(
            "本地数据已入库（{}）：配置 {} 行、素材 0 行、关键词 0 条（老文件已导入过，跳过）",
            db_path(), imported["config"],
        )
        return imported

    from src.app.library.services.library_service import LIBRARIES, parse_keyword_name

    for kind, base in LIBRARIES.items():
        base = Path(base)
        if not base.exists():
            continue
        for path in sorted(base.glob("*.txt")):
            name = _strip_txt(path.name)
            if not name:
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except OSError as exc:
                logger.warning("素材读取失败 {}：{}", path, exc)
                continue
            if kind == "keyword":
                keyword, mode = parse_keyword_name(name)
                if not keyword:
                    continue
                if keyword_get(keyword, mode) is None and keyword_put(
                        keyword, mode, text, overwrite=False):
                    imported["keywords"] += 1
            elif library_put(kind, name, text, overwrite=False):
                imported["library"] += 1

    _meta_set(MIGRATED_FLAG, "1")
    logger.info(
        "本地数据已入库（{}）：配置 {} 行、素材 {} 行、关键词 {} 条",
        db_path(), imported["config"], imported["library"], imported["keywords"],
    )
    return imported


def _quarantine() -> None:
    """把坏库挪走（挪不动就清空）：目的是让下一次 init_schema() 能从空库起来。

    Windows 上 sqlite 的失败句柄有时会短暂占着文件，rename 会报 WinError 32，
    此时退化成「删掉 -wal/-shm + 把主库截断成 0 字节」—— 内容本来就不可读，清空没有额外损失。
    """
    path = db_path()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for suffix in ("-wal", "-shm"):
        side = Path(str(path) + suffix)
        if side.exists():
            try:
                side.unlink()
            except OSError:  # pragma: no cover
                pass
    if not path.exists():
        return
    target = Path(f"{path}.corrupt-{stamp}")
    for _ in range(3):
        try:
            path.replace(target)
            logger.error("损坏的本地数据库已隔离到 {}", target)
            return
        except OSError:
            threading.Event().wait(0.15)
    try:
        with open(path, "wb"):
            pass
        logger.error("损坏的本地数据库无法改名，已清空为 0 字节以便重建：{}", path)
    except OSError as exc:  # pragma: no cover
        logger.error("隔离损坏数据库失败 {}：{}", path, exc)


def bootstrap() -> dict[str, Any]:
    """启动阶段调用：建表 → 坏了就隔离重建 → 从老文件迁移。绝不抛异常。"""
    global _unavailable
    try:
        init_schema()
    except (sqlite3.Error, OSError) as exc:
        logger.error("本地数据库打开失败（{}）：{}", db_path(), exc)
        _unavailable = True
        close_all()
        _quarantine()
        _unavailable = False
        try:
            init_schema()
        except (sqlite3.Error, OSError) as exc2:
            _unavailable = True
            logger.error("重建本地数据库失败，本次运行不使用历史数据：{}", exc2)
            return {"ok": False, "path": str(db_path()), "error": str(exc2),
                    "imported": {"config": 0, "library": 0, "keywords": 0}}
        logger.warning("已用空库继续运行：{}", db_path())
    try:
        imported = migrate_from_files()
    except Exception as exc:  # 迁移失败也不能拦启动
        logger.exception("本地数据迁移失败（继续用库内已有数据）：{}", exc)
        imported = {"config": 0, "library": 0, "keywords": 0}
    return {"ok": True, "path": str(db_path()), "imported": imported}
