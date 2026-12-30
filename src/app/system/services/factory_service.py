# -*- coding: UTF-8 -*-
"""恢复出厂：把本机数据清回「刚装好」的样子。

用户原话（2026-12）：「把设置和配置、关键词、缓存、礼物配置的动作、播报和回复全部清理掉。
本地和内存的配置也清理掉」。同月又追加：「恢复出厂，清空素材中的各种素材、缓存的音频、
素材、清空直播场次」——所以素材库和直播历史也一起清。

清掉的东西
  · 库表：config（设置与配置）/ library（播报回复 + 直播话术）/ keywords（关键词回复）/
    gift_rules（礼物配置的动作）
  · 直播历史：live_sessions（场次）、events（场次里的弹幕）、broadcasts（播报记录）、
    daily_stats（每日统计）、script_records（话术合成记录）——场次清掉还留着弹幕与统计，
    界面上就是「删了场次、历史还在」的幽灵数据
  · 四个镜像目录：data/播报回复、data/直播话术（含每篇话术的素材子目录）、
    data/关键词回复、data/视频（素材库里的图片 / 视频：背景图、商品图、贴片、初始视频，
    以及老版本的 data/视频/数字人 录像）
  · 缓存：data/cache（audio 合成缓存 / video 数字人录像），以及老版本的 data/tts_cache
  · 备份：data/备份 里的整包备份（备份-<时间>.zip）——2026-12 用户看过 data 目录截图后
    又要求「同时也要清空磁盘上 data 中的上图圈起来的产生的文件数据」，所以备份也一起清
  · 配置镜像：data/config/*.json 与单文件时代的 config.json / config.json.bak（库被清空后
    load_config 会回落到这些文件，不一起删就会把旧配置「复活」）

刻意不动的东西（否则「恢复出厂」会变成「丢音色 / 丢登录状态」）
  · 服务端地址（config.server）
  · 克隆音色（data/tts）、浏览器 cookie（data/browser_profile、data/douyin_profile）
  · 商品清单本身保留，只把指向已删素材的商品图 / 商品视频字段清空（不清界面上全是裂图；
    填 http(s) 外链的照旧留着）

调用方（views.py）负责先把声音停掉：数据都要删了，不能让播报队列边删边念。
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import (
    BACKUP_DIR,
    BROADCAST_DIR,
    BACKUP_PATH,
    CACHE_DIR,
    CONFIG_DIR,
    CONFIG_PATH,
    DATA_DIR,
    KEYWORD_DIR,
    LEGACY_DH_CACHE_DIR,
    LEGACY_TTS_CACHE_DIR,
    SCRIPT_DIR,
    VIDEO_DIR,
    AppConfig,
    save_config,
)
from src.core import db

# 二次确认串：界面弹窗里让用户打的字，接口原样校验
CONFIRM_TEXT = "恢复出厂设置"

# 内容表：设置 / 播报回复 + 直播话术 / 关键词回复 / 礼物动作
CONTENT_TABLES = ("config", "library", "keywords", "gift_rules")

# 运行期历史（2026-12 用户：「清空直播场次」）：场次 + 场次里的弹幕 / 播报记录 +
# 每日统计 + 话术合成记录。只清 live_sessions 的话，统计页和播报记录还挂着老数据。
HISTORY_TABLES = ("live_sessions", "events", "broadcasts", "daily_stats", "script_records")

# 自增号也跟着从头开始：清完场次后的第一场是 1 号，和刚装好一样
AUTOINCREMENT_TABLES = ("live_sessions", "events", "broadcasts")

# 要清空的镜像目录（目录本身留着：界面上的「打开目录」还得能点）
LIBRARY_DIRS = (BROADCAST_DIR, SCRIPT_DIR, KEYWORD_DIR)

# 素材库里的图片 / 视频（data/视频：背景图、商品图、贴片、初始视频、数字人录像）。
# 界面「素材库」= 这里的图片视频 + data/播报回复、data/关键词回复 里的音频。
MEDIA_DIRS = (VIDEO_DIR,)

# 整包备份（data/备份/备份-<时间>.zip）：2026-12 用户要求连磁盘上这些产生的文件也清掉。
# 目录本身留着 —— 「打开备份目录」按钮还得能点，下一次备份自己会往里写。
BACKUP_DIRS = (BACKUP_DIR,)


def _purge(base: Path) -> int:
    """清空目录里的所有内容（目录本身保留），返回删掉的文件数。

    不用 shutil.rmtree 一把梭：目录层级可能很深（话术素材目录），
    自下而上删文件能给个别被占用的文件留出容错空间，也不会因为一个文件删不掉就整体失败。
    """
    if not base.exists() or not base.is_dir():
        return 0
    removed = 0
    # 先删文件、再删空目录（自下而上）
    targets = [p for p in base.rglob("*")]
    files = [p for p in targets if p.is_file() or p.is_symlink()]
    dirs = [p for p in targets if p.is_dir() and not p.is_symlink()]
    for path in files:
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            logger.warning("恢复出厂：删除文件 {} 失败：{}", path, exc)
    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass  # 目录里还有删不掉的东西 / 被占用，留着不影响恢复出厂
    return removed


def _drop_stale_config_files() -> int:
    """删掉配置镜像（data/config/*.json）与单文件时代的 config.json/.bak、写盘临时文件。"""
    removed = 0
    if CONFIG_DIR.is_dir():
        for path in list(CONFIG_DIR.glob("*.json")) + list(CONFIG_DIR.glob("*.tmp")):
            try:
                path.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("恢复出厂：删除 {} 失败：{}", path, exc)
    for path in (CONFIG_PATH, BACKUP_PATH):
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("恢复出厂：删除 {} 失败：{}", path, exc)
    for tmp in DATA_DIR.glob("config.*.tmp"):
        try:
            tmp.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _count_and_clear(conn: sqlite3.Connection, tables: tuple[str, ...]) -> dict[str, int]:
    """逐表数一遍再整表清空，返回 {表名: 清掉的行数}（表不存在按 0 算，不中断）。"""
    counts: dict[str, int] = {}
    for table in tables:
        try:
            row = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()
            counts[table] = int(row[0] or 0) if row else 0
        except sqlite3.Error:
            counts[table] = 0
            continue
        try:
            conn.execute("DELETE FROM %s" % table)
        except sqlite3.Error as exc:
            logger.warning("恢复出厂：清空数据表 {} 失败：{}", table, exc)
    return counts


def _blank_product_media(conn: sqlite3.Connection) -> int:
    """商品图 / 商品视频指向 data/视频 下的相对路径，素材清掉后这些字段就是死链。

    只清本地相对路径：http(s) 外链和 data: 内联图不归恢复出厂管。返回清空的字段数。
    """
    blanked = 0
    now = time.time()
    for column in ("image", "video"):
        before = conn.total_changes
        try:
            conn.execute(
                "UPDATE products SET %s = '', updated_at = ? "
                "WHERE %s <> '' AND %s NOT LIKE 'http%%' AND %s NOT LIKE 'data:%%'"
                % (column, column, column, column),
                (now,),
            )
        except sqlite3.Error as exc:
            logger.warning("恢复出厂：清空商品素材字段 {} 失败：{}", column, exc)
            continue
        blanked += conn.total_changes - before
    return blanked


def default_config(current: AppConfig | None = None) -> AppConfig:
    """出厂默认配置；服务端地址从当前配置里带过来。"""
    cfg = AppConfig()
    if current is not None:
        try:
            cfg.server = current.server.model_copy(deep=True)
        except Exception:  # pragma: no cover
            pass
    return cfg


def reset_all(current: AppConfig | None = None) -> dict[str, Any]:
    """执行恢复出厂，返回清掉的明细（给界面 / 日志看）。"""
    result: dict[str, Any] = {
        "tables": {}, "history": {}, "productMedia": 0, "libraryFiles": 0,
        "mediaFiles": 0, "cacheFiles": 0, "backupFiles": 0, "configFiles": 0, "errors": [],
    }

    # 1) 库：内容表 + 直播场次 / 历史 / 统计整表清空
    # 必须在删之前把后台批量写排空：队列里还压着 events / broadcasts 时直接 DELETE，
    # 排空后它们又会被写回刚清空的表（场次 1 还活着、历史凭空多几条）。
    if not db.flush(10.0):
        logger.warning("恢复出厂：清库前仍有未排空的写入，历史数据可能残留")
        result["errors"].append("清库前仍有未排空的写入，历史数据可能残留")
    if db.ensure_schema():
        try:
            with db.transaction() as conn:
                result["tables"] = _count_and_clear(conn, CONTENT_TABLES)
                result["history"] = _count_and_clear(conn, HISTORY_TABLES)
                # 场次清空后自增号也归零，第一场是 1 号（和刚装好一致）
                try:
                    marks = ", ".join("?" for _ in AUTOINCREMENT_TABLES)
                    conn.execute("DELETE FROM sqlite_sequence WHERE name IN (%s)" % marks,
                                 AUTOINCREMENT_TABLES)
                except sqlite3.Error:
                    pass  # 没有 sqlite_sequence（旧库 / 空库）不影响什么
                # 素材文件在第 3 步才删，这里先把指向它们的商品字段清空
                result["productMedia"] = _blank_product_media(conn)
        except sqlite3.Error as exc:
            logger.warning("恢复出厂：清空本地数据表失败：{}", exc)
            result["errors"].append("清空本地数据表失败：%s" % exc)
    else:
        result["errors"].append("本地数据库不可用，数据表没清")

    # 2) 镜像目录：播报回复 / 直播话术（含素材）/ 关键词回复
    for base in LIBRARY_DIRS:
        result["libraryFiles"] += _purge(base)

    # 3) 素材库 + 缓存 + 备份：图片视频、合成音频、数字人录像、老版本遗留目录、整包备份 zip
    for base in MEDIA_DIRS:
        result["mediaFiles"] += _purge(base)
    for base in (CACHE_DIR, LEGACY_TTS_CACHE_DIR, LEGACY_DH_CACHE_DIR):
        result["cacheFiles"] += _purge(base)
    for base in BACKUP_DIRS:
        result["backupFiles"] += _purge(base)
    for base in (CACHE_DIR / "audio", CACHE_DIR / "video"):
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("恢复出厂：重建缓存目录 {} 失败：{}", base, exc)
    # 目录本身留着：素材库 /「打开目录」/ 上传 / 下一次备份都还要往这里写（子目录按需再建）
    for base in LIBRARY_DIRS + MEDIA_DIRS + BACKUP_DIRS:
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("恢复出厂：重建素材目录 {} 失败：{}", base, exc)

    # 4) 配置：先删旧镜像，再把出厂默认写进库和 data/config/*.json
    result["configFiles"] = _drop_stale_config_files()
    cfg = default_config(current)
    save_config(cfg)
    result["reset"] = True
    logger.info(
        "恢复出厂完成：数据表 {}，历史 {}，素材文件 {} 个，图片视频 {} 个，缓存 {} 个，"
        "备份 {} 个，配置文件 {} 个",
        result["tables"], result["history"], result["libraryFiles"],
        result["mediaFiles"], result["cacheFiles"], result["backupFiles"], result["configFiles"],
    )
    return result
