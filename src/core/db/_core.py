# -*- coding: UTF-8 -*-
"""本地数据仓库：客户端所有本地持久化都落在 data/livestream.db 这一个 SQLite 文件里。

设计要点（改动这里前先读一遍）：

* **唯一真源**。config（按业务域一段一行）/ 三套素材库（播报回复、直播话术、关键词回复）/
  收到的事件 / 播报记录 / 每日统计全在这一个库里。data/config/<业务域>.json 与各个 txt
  保留，但只是「导出 / 导入 / 人肉查看」用的镜像，写盘时顺手刷新，读的时候一律以库为准。
* **不加依赖**。只用标准库 sqlite3，避免给客户端塞新 wheels。
* **线程模型**。每线程一条连接（check_same_thread=False，WAL 允许并发读），
  所有写操作经模块级 RLock 串行化（SQLite 单写者，串行化比反复吃 BUSY 便宜）。
  高频数据（收到的事件、播报记录）不进事件循环：走后台单线程 + queue.Queue
  批量提交，每批一个事务，队列满了就丢并计数 —— 宁可少记几条也不卡播报。
* **坏库降级**。bootstrap() 打不开或已损坏时把坏文件改名隔离再重建空库；
  重建也失败就把 _unavailable 置 True，所有读写退化成空操作，客户端照常启动。
"""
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

DB_NAME = "livestream.db"

# 配置按业务域分节落盘的标记（空配置也合法，用它区分「没迁过」和「迁过但为空」）
CONFIG_SECTIONS_FLAG = "config_sections_v2"

WRITE_BATCH = 200          # 一批最多合并多少条写入
WRITE_WINDOW = 0.2         # 攒批最多等多久（秒）
QUEUE_LIMIT = 20000        # 待写队列上限，满了丢新条目

DAILY_COLUMNS = ("messages", "gifts", "likes", "follows", "members", "fansclub", "broadcasts")

# 事件类型 → 每日统计里的列。social 目前就是「关注」。
EVENT_DAILY_COLUMNS = {
    "chat": "messages",
    "gift": "gifts",
    "like": "likes",
    "social": "follows",
    "member": "members",
    "fansclub": "fansclub",
}

CONFIG_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS config (
    section    TEXT NOT NULL PRIMARY KEY,
    data       TEXT NOT NULL,
    updated_at REAL NOT NULL
)"""

# config 表 2026-12 起按业务域分节：一个 section 一行（general / ai / tts / ...，
# 见 core/config_groups.py）。旧库是 id=1 的一整份 JSON，由
# _migrate_config_sections() 在 init_schema 里拆开。
SCHEMA_SQL = CONFIG_TABLE_SQL + """;

CREATE TABLE IF NOT EXISTS library (
    kind       TEXT NOT NULL,
    name       TEXT NOT NULL,
    content    TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (kind, name)
);

-- mode 即需求里的 match 字段（contains / exact / regex），沿用配置模型里的叫法
CREATE TABLE IF NOT EXISTS keywords (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword    TEXT    NOT NULL,
    mode       TEXT    NOT NULL DEFAULT 'contains',
    reply      TEXT    NOT NULL DEFAULT '',
    audio      TEXT    NOT NULL DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 1,
    weight     INTEGER NOT NULL DEFAULT 3,
    created_at REAL    NOT NULL,
    updated_at REAL    NOT NULL,
    UNIQUE (keyword, mode)
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL    NOT NULL,
    kind       TEXT    NOT NULL,
    user       TEXT    NOT NULL DEFAULT '',
    user_id    TEXT    NOT NULL DEFAULT '',
    content    TEXT    NOT NULL DEFAULT '',
    gift_name  TEXT    NOT NULL DEFAULT '',
    gift_count INTEGER NOT NULL DEFAULT 0,
    source     TEXT    NOT NULL DEFAULT '',
    raw_json   TEXT    NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS gift_catalog (
    gift_id    INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL DEFAULT '',
    updated_at REAL    NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS broadcasts (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     REAL NOT NULL,
    text   TEXT NOT NULL DEFAULT '',
    kind   TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS daily_stats (
    date       TEXT    PRIMARY KEY,
    messages   INTEGER NOT NULL DEFAULT 0,
    gifts      INTEGER NOT NULL DEFAULT 0,
    likes      INTEGER NOT NULL DEFAULT 0,
    follows    INTEGER NOT NULL DEFAULT 0,
    members    INTEGER NOT NULL DEFAULT 0,
    fansclub   INTEGER NOT NULL DEFAULT 0,
    broadcasts INTEGER NOT NULL DEFAULT 0
);

-- 话术合成记录：某份话术文件最近一次批量合成用的服务/音色、成功条数与产物位置，
-- 只作界面展示与「该不该重合成」的依据，不影响播放（播放走 txt + TTS 缓存）。
CREATE TABLE IF NOT EXISTS script_records (
    name       TEXT    PRIMARY KEY,
    service    TEXT    NOT NULL DEFAULT '',
    voice      TEXT    NOT NULL DEFAULT '',
    total      INTEGER NOT NULL DEFAULT 0,
    done       INTEGER NOT NULL DEFAULT 0,
    wav        TEXT    NOT NULL DEFAULT '',
    updated_at REAL    NOT NULL
);

-- 带货商品（本场选品）：AI 回复、话术生成、演示弹幕都围着它转。
-- is_current 旧字段：早期标记「正在讲解」的那一件（只允许一行）。
-- 2026-12 起界面不再提供这个选择（商品就是一张有序清单），列保留只为兼容旧库，不做迁移。
CREATE TABLE IF NOT EXISTS products (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT    NOT NULL,
    alias          TEXT    NOT NULL DEFAULT '',
    price          REAL    NOT NULL DEFAULT 0,
    original_price REAL    NOT NULL DEFAULT 0,
    promo          TEXT    NOT NULL DEFAULT '',
    spec           TEXT    NOT NULL DEFAULT '',
    link_no        INTEGER NOT NULL DEFAULT 0,
    selling_points TEXT    NOT NULL DEFAULT '',
    faq            TEXT    NOT NULL DEFAULT '',
    stock_text     TEXT    NOT NULL DEFAULT '',
    notes          TEXT    NOT NULL DEFAULT '',
    -- 商品图 / 商品视频：相对 data/视频 的路径（背景/xxx.png、商品视频/xxx.mp4），也允许 http(s) 外链
    image          TEXT    NOT NULL DEFAULT '',
    video          TEXT    NOT NULL DEFAULT '',
    active         INTEGER NOT NULL DEFAULT 1,
    is_current     INTEGER NOT NULL DEFAULT 0,
    sort           INTEGER NOT NULL DEFAULT 0,
    created_at     REAL    NOT NULL,
    updated_at     REAL    NOT NULL
);

-- 迁移/引导的元信息（例如「老 txt 已经导入过一次」），避免删掉的条目在重启后被文件复活
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_events_ts        ON events (ts);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts   ON events (kind, ts);
CREATE INDEX IF NOT EXISTS idx_broadcasts_ts      ON broadcasts (ts);
CREATE INDEX IF NOT EXISTS idx_broadcasts_kind_ts ON broadcasts (kind, ts);
CREATE INDEX IF NOT EXISTS idx_products_sort      ON products (active, sort, id);
-- 注意：library(kind)、keywords(keyword)、gift_rules(source, name) 都不需要单独索引——
-- 它们分别是 PRIMARY KEY (kind, name)、UNIQUE (keyword, mode)、UNIQUE (source, name, match)
-- 的最左前缀，单列查询直接走那棵 B-tree。旧库上的多余索引在 init_schema() 里 DROP 掉。

-- 直播源礼物规则（2026-12 从 config JSON 拆出来）：
-- source/name/match 唯一；配置 JSON 仍保留一份作导出/兜底，运行期以这张表为准。
CREATE TABLE IF NOT EXISTS gift_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT    NOT NULL DEFAULT '',
    name        TEXT    NOT NULL,
    value       INTEGER NOT NULL DEFAULT 0,
    match       TEXT    NOT NULL DEFAULT 'exact',
    every       INTEGER NOT NULL DEFAULT 1,
    -- 冷却时间（秒；0 = 不限制）：和 config JSON 里的 GiftRule.cooldown 一一对应
    cooldown    REAL    NOT NULL DEFAULT 0,
    -- 最大连击上限：合成「连续动作 xN + 后续动作」时最多按这个数重复（默认 20）
    max_repeat  INTEGER NOT NULL DEFAULT 20,
    action_type TEXT    NOT NULL DEFAULT 'text',
    text        TEXT    NOT NULL DEFAULT '',
    media       TEXT    NOT NULL DEFAULT '',
    -- 视频动作在直播间怎么摆（空串 = 跟随全局 video_sync.video_frame）+ 入场转场（none = 直接切）
    video_frame TEXT    NOT NULL DEFAULT '',
    video_trans TEXT    NOT NULL DEFAULT 'none',
    cont_type   TEXT    NOT NULL DEFAULT '',
    cont_text   TEXT    NOT NULL DEFAULT '',
    cont_media  TEXT    NOT NULL DEFAULT '',
    cont_video_frame TEXT NOT NULL DEFAULT '',
    cont_video_trans TEXT NOT NULL DEFAULT 'none',
    -- 后续动作（2026-12）：接在动作 / 连续动作后面那一小段，空串 = 没配
    follow_type  TEXT   NOT NULL DEFAULT '',
    follow_text  TEXT   NOT NULL DEFAULT '',
    follow_media TEXT   NOT NULL DEFAULT '',
    follow_video_frame TEXT NOT NULL DEFAULT '',
    follow_video_trans TEXT NOT NULL DEFAULT 'none',
    icon        TEXT    NOT NULL DEFAULT '',
    enabled     INTEGER NOT NULL DEFAULT 0,
    reply       TEXT    NOT NULL DEFAULT '',
    created_at  REAL    NOT NULL DEFAULT 0,
    updated_at  REAL    NOT NULL DEFAULT 0,
    UNIQUE (source, name, match)
);

-- 直播场次（2026-11-29 用户）：一场直播从「开始监听 / 开始音频播报」起，
-- 到「停止监听且停播 / 退出程序」为止。events / broadcasts 用 session_id 归属到某一场，
-- 「清理本场数据」按它删弹幕、礼物、回复记录，不会误伤别的场次。
CREATE TABLE IF NOT EXISTS live_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  REAL    NOT NULL,
    ended_at    REAL    NOT NULL DEFAULT 0,
    source      TEXT    NOT NULL DEFAULT '',
    source_name TEXT    NOT NULL DEFAULT '',
    trigger     TEXT    NOT NULL DEFAULT 'auto',
    note        TEXT    NOT NULL DEFAULT '',
    ops         TEXT    NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_live_sessions_started ON live_sessions (started_at);

-- 粉丝档案（观众 CRM）：事件热路径顺手累加终身指标（events 只保留 90 天），
-- note / tags 由主播维护；AI 回复时把这份摘要带进系统提示词。fan_key = user_id 优先，否则昵称。
CREATE TABLE IF NOT EXISTS fans (
    fan_key        TEXT    PRIMARY KEY,
    user_id        TEXT    NOT NULL DEFAULT '',
    name           TEXT    NOT NULL DEFAULT '',
    note           TEXT    NOT NULL DEFAULT '',
    tags           TEXT    NOT NULL DEFAULT '',
    chat_count     INTEGER NOT NULL DEFAULT 0,
    gift_count     INTEGER NOT NULL DEFAULT 0,
    like_count     INTEGER NOT NULL DEFAULT 0,
    social_count   INTEGER NOT NULL DEFAULT 0,
    member_count   INTEGER NOT NULL DEFAULT 0,
    fansclub_count INTEGER NOT NULL DEFAULT 0,
    first_seen     REAL    NOT NULL DEFAULT 0,
    last_seen      REAL    NOT NULL DEFAULT 0,
    last_message   TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_fans_last_seen ON fans (last_seen);

"""

_lock = threading.RLock()
_local = threading.local()
_registry: set[sqlite3.Connection] = set()
_generation = 0
_schema_gen = -1
_path_override: str | Path | None = None
_unavailable = False


# ── 路径 / 连接 ──
def data_dir() -> Path:
    from src.config import DATA_DIR

    return Path(DATA_DIR)


def db_path() -> Path:
    if _path_override is not None:
        return Path(_path_override)
    return data_dir() / DB_NAME


def _key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:  # pragma: no cover - 极端路径
        return str(path)


def connect() -> sqlite3.Connection:
    """当前线程的连接；路径或 generation 变了就换一条新的。"""
    path = db_path()
    key = _key(path)
    conn = getattr(_local, "conn", None)
    if (conn is not None and getattr(_local, "key", None) == key
            and getattr(_local, "gen", None) == _generation):
        return conn
    if conn is not None:
        _drop(conn)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(str(path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        _registry.add(conn)
    _local.conn = conn
    _local.key = key
    _local.gen = _generation
    return conn


def _drop(conn: sqlite3.Connection) -> None:
    with _lock:
        _registry.discard(conn)
    try:
        conn.close()
    except sqlite3.Error:  # pragma: no cover
        pass


@contextmanager
def transaction():
    """with db.transaction() as conn: ... —— 持写锁、成功提交、失败回滚。"""
    with _lock:
        conn = connect()
        try:
            yield conn
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:  # pragma: no cover
                pass
            raise


# ── 配置表结构升级（旧库 id=1 一整份 JSON → 一段一行） ──
def _migrate_config_sections(conn: sqlite3.Connection) -> None:
    """把老库 config 表的单行 JSON 拆进各业务域行；已经是新结构就什么都不做。

    只在 init_schema() 里调用（拿的是建表那条连接，和建表同一个事务），
    拆完顺手写 meta 标记：空配置也是合法状态，不能拿「0 行」判断迁没迁过。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(config)").fetchall()}
    if "section" in cols:
        return
    raw: Any = None
    if {"id", "data"} <= cols:
        row = conn.execute("SELECT data FROM config WHERE id = 1").fetchone()
        if row is not None:
            try:
                raw = json.loads(row[0])
            except (TypeError, ValueError) as exc:
                logger.warning("旧配置单行不是合法 JSON，拆分时忽略：{}", exc)
    conn.execute("DROP TABLE IF EXISTS config")
    conn.execute(CONFIG_TABLE_SQL)
    now = time.time()
    parts = split_groups(raw) if isinstance(raw, dict) else {}
    for name, part in parts.items():
        conn.execute(
            "INSERT INTO config (section, data, updated_at) VALUES (?, ?, ?)",
            (name, json.dumps(part, ensure_ascii=False, default=str), now))
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET value = '1'", (CONFIG_SECTIONS_FLAG,))
    if parts:
        logger.info("配置已按业务域拆分：{} 段（config 表一段一行）", len(parts))


# ── 建表 ──
def init_schema() -> None:
    """建表 + 建索引（幂等）。不含任何数据迁移。"""
    global _schema_gen
    with _lock:
        conn = connect()
        conn.executescript(SCHEMA_SQL)
        # 回收历史上多建的三条前缀索引（被 UNIQUE/PRIMARY KEY 的 B-tree 完全覆盖，只增加写入成本）。
        for stale in ("idx_library_kind", "idx_keywords_keyword", "idx_gift_rules_source"):
            conn.execute(f"DROP INDEX IF EXISTS {stale}")
        # 老库的 config 表是「id=1 一整份 JSON」，先拆成一段一行。
        _migrate_config_sections(conn)
        # 老库补列：CREATE TABLE IF NOT EXISTS 不会给已有表加字段。
        # keywords.audio = 关键词命中后直接播的音频（相对 data 的路径），空表示只播文本。
        cols = {row[1] for row in conn.execute("PRAGMA table_info(keywords)").fetchall()}
        if "audio" not in cols:
            conn.execute("ALTER TABLE keywords ADD COLUMN audio TEXT NOT NULL DEFAULT ''")
        # 直播场次：老库的 events / broadcasts 补 session_id（老数据默认 0 = 未归属任何场次）
        for table in ("events", "broadcasts"):
            tcols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if "session_id" not in tcols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN session_id INTEGER NOT NULL DEFAULT 0")
        # 场次列表按 session_id 数弹幕 / 播报条数（session_rows 一行 4 个子查询）：
        # 没有这个索引，一场 4~8 小时的直播之后打开「直播场次」就是几十次全表扫描。
        # 必须放在上面的 ALTER 之后——老库没有 session_id 列时建索引会直接报错。
        for table in ("events", "broadcasts"):
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_session ON {table} (session_id)")
        # 商品图 / 商品视频（2026-12）：老 products 表补两列，空串 = 没上传
        pcols = {row[1] for row in conn.execute("PRAGMA table_info(products)").fetchall()}
        for col in ("image", "video"):
            if col not in pcols:
                conn.execute(f"ALTER TABLE products ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        # 礼物冷却（2026-12）：老 gift_rules 表补 cooldown，0 = 不限制（老映射行为不变）
        gcols = {row[1] for row in conn.execute("PRAGMA table_info(gift_rules)").fetchall()}
        if "cooldown" not in gcols:
            conn.execute("ALTER TABLE gift_rules ADD COLUMN cooldown REAL NOT NULL DEFAULT 0")
        # 礼物「后续动作」（2026-12）：老库补三列，空串 = 没配（老映射行为不变）
        for col in ("follow_type", "follow_text", "follow_media"):
            if col not in gcols:
                conn.execute(f"ALTER TABLE gift_rules ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        # 最大连击上限（2026-12）：老库补列，默认 20（和界面默认值一致）
        if "max_repeat" not in gcols:
            conn.execute("ALTER TABLE gift_rules ADD COLUMN max_repeat INTEGER NOT NULL DEFAULT 20")
        # 视频动作的显示方式 / 入场转场（2026-12-26）：老库补六列，空串 / none = 保持老行为
        for col, ddl in (
            ("video_frame", "TEXT NOT NULL DEFAULT ''"),
            ("video_trans", "TEXT NOT NULL DEFAULT 'none'"),
            ("cont_video_frame", "TEXT NOT NULL DEFAULT ''"),
            ("cont_video_trans", "TEXT NOT NULL DEFAULT 'none'"),
            ("follow_video_frame", "TEXT NOT NULL DEFAULT ''"),
            ("follow_video_trans", "TEXT NOT NULL DEFAULT 'none'"),
        ):
            if col not in gcols:
                conn.execute(f"ALTER TABLE gift_rules ADD COLUMN {col} {ddl}")
        try:
            conn.commit()
        except sqlite3.Error:  # pragma: no cover
            pass
    _schema_gen = _generation


def schema_ready() -> bool:
    return _schema_gen == _generation and _schema_gen >= 0


def ensure_schema() -> bool:
    """需要时才建表；库彻底坏了就置 _unavailable，后续读写全部空转。"""
    global _unavailable
    if _unavailable:
        return False
    if schema_ready():
        return True
    try:
        init_schema()
        return True
    except sqlite3.Error as exc:
        _unavailable = True
        logger.error("本地数据库不可用（{}）：{}", db_path(), exc)
        return False


def available() -> bool:
    return not _unavailable


# ── 后台批量写线程 ──
class _BatchWriter:
    def __init__(self) -> None:
        self._q: queue.Queue[tuple[str, tuple]] = queue.Queue(maxsize=QUEUE_LIMIT)
        self._guard = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._idle = threading.Event()
        self._idle.set()
        self.dropped = 0
        self.written = 0
        self.failed = 0

    def start(self) -> None:
        with self._guard:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._thread = threading.Thread(target=self._run, name="livestream-db-writer", daemon=True)
            self._thread.start()

    def submit(self, sql: str, params: tuple) -> bool:
        if _unavailable:
            return False
        self.start()
        try:
            self._q.put_nowait((sql, params))
            self._idle.clear()
            return True
        except queue.Full:
            with self._guard:
                self.dropped += 1
            return False

    def _collect(self) -> list[tuple[str, tuple]]:
        batch: list[tuple[str, tuple]] = []
        try:
            batch.append(self._q.get(timeout=1.0))
        except queue.Empty:
            return batch
        deadline = time.monotonic() + WRITE_WINDOW
        while len(batch) < WRITE_BATCH and time.monotonic() < deadline:
            try:
                batch.append(self._q.get_nowait())
            except queue.Empty:
                break
        return batch

    def _run(self) -> None:
        while True:
            batch = self._collect()
            if not batch:
                if self._stopping and self._q.unfinished_tasks == 0:
                    return
                continue
            try:
                self._write(batch)
            finally:
                for _ in batch:
                    try:
                        self._q.task_done()
                    except ValueError:  # pragma: no cover
                        break
                if self._q.unfinished_tasks == 0:
                    self._idle.set()

    def _write(self, batch: Iterable[tuple[str, tuple]]) -> None:
        items = list(batch)
        try:
            with transaction() as conn:
                for sql, params in items:
                    conn.execute(sql, params)
        except sqlite3.Error as exc:
            # 整批一个事务失败时，之前是整批丢掉：一条坏数据（约束冲突 / 字段超长）
            # 会把同一批另外 199 条正常事件（含礼物与播报记录）一起吞掉。
            # 现在退回逐条写，只有真正写不进去的那条才计 failed。
            logger.warning("批量写入失败（{} 条），改为逐条重试：{}", len(items), exc)
            ok = bad = 0
            for sql, params in items:
                try:
                    with transaction() as conn:
                        conn.execute(sql, params)
                    ok += 1
                except sqlite3.Error as one:
                    bad += 1
                    logger.warning("丢弃一条写入（{}）：{}", " ".join(sql.split())[:60], one)
            with self._guard:
                self.written += ok
                self.failed += bad
            return
        with self._guard:
            self.written += len(items)

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while self._q.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            # 等写库线程把队列排空（事件由 _run 在 task_done 后置位），不用 sleep 轮询
            self._idle.wait(min(remaining, 0.05))
        return True

    def stop(self, timeout: float = 3.0) -> None:
        self.flush(timeout)
        with self._guard:
            self._stopping = True
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def status(self) -> dict[str, Any]:
        return {
            "queued": self._q.unfinished_tasks,
            "dropped": self.dropped,
            "written": self.written,
            "failed": self.failed,
        }


_writer = _BatchWriter()


def writer_status() -> dict[str, Any]:
    """后台写库线程的队列/丢弃/失败计数（/status 用；不触发任何查询）。"""
    return _writer.status()


def flush(timeout: float = 5.0) -> bool:
    """等队列写完（测试 / 关停 / 备份前用）。"""
    return _writer.flush(timeout)


# ── 关闭 / 替换库文件 ──
def close_all() -> None:
    """关掉所有线程的连接（还原数据库文件前必须调用）。"""
    global _generation
    _writer.flush(2.0)
    with _lock:
        _generation += 1
        conns = list(_registry)
        _registry.clear()
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover
                pass
    _local.conn = None


def shutdown() -> None:
    _writer.stop(3.0)
    close_all()


# ── 配置（按业务域分节：一段一行） ──
def config_sections() -> dict[str, dict[str, Any]]:
    """读出全部配置段：{业务域: {顶层字段: 值}}；库不可用返回空字典。"""
    if not ensure_schema():
        return {}
    try:
        with _lock:
            rows = connect().execute(
                "SELECT section, data FROM config ORDER BY section").fetchall()
    except sqlite3.Error as exc:
        logger.warning("读取本地数据库配置失败：{}", exc)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            part = json.loads(row["data"])
        except (TypeError, ValueError) as exc:
            logger.warning("配置段 {} 不是合法 JSON，已忽略：{}", row["section"], exc)
            continue
        if isinstance(part, dict):
            out[str(row["section"])] = part
    return out


def config_updated_at() -> float:
    """配置最后一次写入的时间（各段 updated_at 取最大）；没有配置返回 0。"""
    if not ensure_schema():
        return 0.0
    try:
        with _lock:
            row = connect().execute("SELECT MAX(updated_at) FROM config").fetchone()
    except sqlite3.Error:
        return 0.0
    return float(row[0] or 0) if row else 0.0


def config_sections_ready() -> bool:
    """分节配置是否落过盘（空配置也合法，不能拿「0 行」判断）。"""
    try:
        return meta_get(CONFIG_SECTIONS_FLAG, "") == "1"
    except Exception:  # noqa: BLE001
        return False


def load_config_data() -> dict[str, Any] | None:
    """把各段合并回一份完整配置；库里从来没写过配置返回 None（调用方回退镜像）。"""
    if not ensure_schema():
        return None
    sections = config_sections()
    if not sections and not config_sections_ready():
        return None
    return merge_groups(sections)


def save_config_data(data: dict[str, Any]) -> bool:
    """按业务域写配置：只更新内容真的变了的段，其余段的时间戳保持不动。"""
    if not isinstance(data, dict) or not ensure_schema():
        return False
    groups = split_groups(data)
    current = config_sections()
    changed = {name: part for name, part in groups.items() if current.get(name) != part}
    removed = [name for name in current if name not in groups]
    if not changed and not removed and config_sections_ready():
        return True
    now = time.time()
    try:
        with transaction() as conn:
            for name, part in changed.items():
                conn.execute(
                    "INSERT INTO config (section, data, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(section) DO UPDATE SET data = excluded.data, "
                    "updated_at = excluded.updated_at",
                    (name, json.dumps(part, ensure_ascii=False, default=str), now))
            for name in removed:
                conn.execute("DELETE FROM config WHERE section = ?", (name,))
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'",
                (CONFIG_SECTIONS_FLAG,))
        return True
    except sqlite3.Error as exc:
        logger.warning("写入本地数据库配置失败：{}", exc)
        return False

def _meta_get(key: str, default: str = "") -> str:
    if not ensure_schema():
        return default
    try:
        with _lock:
            row = connect().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return str(row["value"]) if row else default


def _meta_set(key: str, value: str) -> None:
    try:
        with transaction() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
    except sqlite3.Error as exc:  # pragma: no cover
        logger.warning("写入本地元信息失败 {}：{}", key, exc)


def meta_get(key: str, default: str = "") -> str:
    """读本地库的一次性迁移标记（配置升级之类）；库不可用时返回默认值。"""
    return _meta_get(key, default)


def meta_set(key: str, value: str) -> None:
    """写一次性迁移标记。"""
    _meta_set(key, value)

