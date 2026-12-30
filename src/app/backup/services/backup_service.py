# -*- coding: UTF-8 -*-
"""配置、素材与本地数据库的备份 / 恢复。

备份是一个 zip：livestream.db 的一致快照（sqlite3 backup API 导出，不会抓到写一半的状态）
+ data/config/*.json 配置镜像 + 三个素材库的 txt 导出，不含 tts_cache（缓存随时可重建，体积还大）。
恢复兼容两种包：
  * 新格式（含 livestream.db）—— 整库替换，历史事件/播报/统计一起回来；
  * 旧格式（只有配置 + txt，配置可能是一个 config.json 或一组 config/*.json）——
    清空配置与素材三表后按文件重新入库，运行期历史（events/broadcasts/daily_stats）保留。
恢复时先把当前状态再备份一份，误点也能退回来；还原完按库把配置镜像重写一遍。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import BACKUP_DIR, CONFIG_DIR, CONFIG_PATH, DATA_DIR, refresh_config_mirror
from src.core import db

INCLUDE_DIRS = ("播报回复", "直播话术", "关键词回复")
STAMP = "%Y%m%d-%H%M%S"
DB_ARCNAME = "livestream.db"


def ensure_dir() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return BACKUP_DIR


def _zip_name() -> str:
    return f"备份-{time.strftime(STAMP)}.zip"


def _snapshot_db() -> Path | None:
    """把库导成临时文件；库不可用时返回 None（备份退化成纯文件包）。"""
    fd, name = tempfile.mkstemp(dir=str(DATA_DIR), prefix="livestream.", suffix=".snapshot.db")
    os.close(fd)
    path = Path(name)
    try:
        if db.backup_to(path):
            return path
    except Exception as exc:
        logger.warning("数据库快照失败，本次备份不含 livestream.db：{}", exc)
    path.unlink(missing_ok=True)
    return None


def _safe_name(raw: str) -> str:
    """备份名净化：挡住路径片段，替换 Windows 非法字符。

    备份名是外部输入（前端输入框 / API）：含 "/" "\" 一律拒绝，
    否则 create_backup 会把 zip 写到备份目录之外（实测 "../x" 能写到 data/ 下）。
    """
    text = str(raw or "").strip()
    if "/" in text or "\\" in text:
        raise ValueError("备份名称不合法：不能包含路径分隔符")
    safe = text
    for ch in '<>:"|?*':
        safe = safe.replace(ch, "_")
    safe = safe.strip(" .")
    if not safe or safe in {".", ".."}:
        raise ValueError("备份名称不合法：不能为空")
    return safe


def create_backup(name: str | None = None) -> dict[str, Any]:
    ensure_dir()
    filename = _safe_name(name) if str(name or "").strip() else _zip_name()
    if not filename.lower().endswith(".zip"):
        filename += ".zip"
    base = ensure_dir().resolve()
    target = (base / filename).resolve()
    if target.parent != base:
        raise ValueError("备份名称不合法：不能包含路径")
    if target.exists():
        target.unlink()
    count = 0
    has_db = False
    db.flush(3.0)
    snapshot = _snapshot_db()
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            if snapshot is not None and snapshot.exists():
                zf.write(snapshot, arcname=DB_ARCNAME)
                count += 1
                has_db = True
            if CONFIG_DIR.is_dir():
                for path in sorted(CONFIG_DIR.glob("*.json")):
                    zf.write(path, arcname="config/%s" % path.name)
                    count += 1
            if CONFIG_PATH.exists():      # 还没迁到分文件的老安装
                zf.write(CONFIG_PATH, arcname="config.json")
                count += 1
            for folder in INCLUDE_DIRS:
                base = DATA_DIR / folder
                if not base.exists():
                    continue
                for path in sorted(base.rglob("*.txt")):
                    zf.write(path, arcname=str(path.relative_to(DATA_DIR)))
                    count += 1
    finally:
        if snapshot is not None:
            snapshot.unlink(missing_ok=True)
    size = target.stat().st_size
    logger.info("已创建备份 {}（{} 个文件，含数据库：{}，{:.1f} KB）", filename, count,
                "是" if has_db else "否", size / 1024)
    return {"name": filename, "files": count, "size": size, "time": time.time(), "has_db": has_db}


def _zip_has_db(path: Path) -> bool:
    """包内是否带 livestream.db（新格式）/ 只有 config.json+txt（旧格式）。"""
    try:
        with zipfile.ZipFile(path) as zf:
            return any(m.replace("\\", "/").endswith(DB_ARCNAME) for m in zf.namelist())
    except (OSError, zipfile.BadZipFile) as exc:
        logger.warning("备份 {} 无法读取：{}", path.name, exc)
        return False


def list_backups() -> list[dict[str, Any]]:
    ensure_dir()
    items: list[dict[str, Any]] = []
    for path in sorted(BACKUP_DIR.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        stat = path.stat()
        items.append({
            "name": path.name,
            "size": stat.st_size,
            "mtime": stat.st_mtime,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
            "has_db": _zip_has_db(path),
        })
    return items


def _safe_resolve(name: str) -> Path:
    base = ensure_dir().resolve()
    path = (base / name).resolve()
    if base not in path.parents and path != base:
        raise ValueError("非法的备份路径")
    if not path.exists():
        raise FileNotFoundError(f"备份不存在：{name}")
    return path


def _restore_db(zf: zipfile.ZipFile, member: str) -> bool:
    fd, name = tempfile.mkstemp(dir=str(DATA_DIR), prefix="livestream.", suffix=".restore.db")
    os.close(fd)
    tmp = Path(name)
    try:
        with zf.open(member) as fh, open(tmp, "wb") as out:
            shutil.copyfileobj(fh, out)
        if not db.replace_db_file(tmp):
            raise RuntimeError("数据库文件替换失败")
        db.migrate_from_files()
        return True
    finally:
        tmp.unlink(missing_ok=True)


def restore_backup(name: str) -> dict[str, Any]:
    source = _safe_resolve(name)
    safety = create_backup()
    restored = 0
    fmt = "legacy"
    db.flush(3.0)
    with zipfile.ZipFile(source) as zf:
        members = [m for m in zf.namelist() if not m.endswith("/")]
        db_member = next((m for m in members if m.replace("\\", "/").endswith(DB_ARCNAME)), None)
        for member in members:
            if member == db_member:
                continue
            target = (DATA_DIR / member).resolve()
            if DATA_DIR.resolve() not in target.parents:
                logger.warning("跳过越权条目 {}", member)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as fh, open(target, "wb") as out:
                shutil.copyfileobj(fh, out)
            restored += 1
        if db_member is not None:
            fmt = "db"
            if _restore_db(zf, db_member):
                restored += 1
        else:
            # 旧格式包：库里没有配置/素材，先把这三张表清空再按文件重新入库，
            # events/broadcasts/daily_stats 这些运行期历史保持不动。
            db.reset_content()
            imported = db.migrate_from_files()
            logger.info("旧格式备份已重新入库：配置 {} 行、素材 {} 行、关键词 {} 条",
                        imported.get("config", 0), imported.get("library", 0), imported.get("keywords", 0))
    # 老格式包里可能没有 config/*.json（只有一个 config.json），按库补一份分域镜像
    try:
        refresh_config_mirror()
    except Exception as exc:  # 镜像没刷好不影响库已经恢复的事实
        logger.warning("还原后重写配置镜像失败：{}", exc)
    logger.info("已从 {} 恢复 {} 个文件（格式：{}，恢复前已自动备份 {}）", name, restored, fmt, safety["name"])
    return {"name": name, "restored": restored, "safety": safety["name"], "format": fmt}


def delete_backup(name: str) -> bool:
    path = _safe_resolve(name)
    path.unlink()
    logger.info("已删除备份 {}", name)
    return True
