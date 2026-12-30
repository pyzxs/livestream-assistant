# -*- coding: UTF-8 -*-
"""数字人模块的无状态工具与缓存管理。

从 digital_human.py 拆出：预合成缓存键/文件查找、服务商端点签名、缓存目录统计与清理。
由 digital_human.py 显式导入并重导出，保持原有调用路径不变。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import VIDEO_CACHE_DIR

# 预合成的 mp4 一律放这里：绿幕窗口取流时 media_file 用 cache/ 前缀放行这个目录。
PRESET_DIR = VIDEO_CACHE_DIR
META_SUFFIX = ".json"
# 话术里的变量占位（{用户名} / {礼物名} / {当前时间} / {{聊天内容}} …）
VAR_RE = re.compile(r"\{[^{}\n]{1,32}\}")

def has_placeholder(text: str) -> bool:
    """这句话里有没有变量占位：有就不做预合成（每次渲染都不一样，录了也用不上）。"""
    return bool(VAR_RE.search(str(text or "")))


def preset_dir() -> Path:
    PRESET_DIR.mkdir(parents=True, exist_ok=True)
    return PRESET_DIR


def wav_duration(path: Path) -> float:
    """wav 时长（秒）；读不出来返回 0，调用方按 0 处理（不等待）。"""
    try:
        import soundfile as sf  # 延迟导入：只有这一处需要，别拖慢启动

        info = sf.info(str(path))
        if info.samplerate:
            return float(info.frames) / float(info.samplerate)
    except Exception as exc:  # noqa: BLE001
        logger.debug("读音频时长失败 {}：{}", path, exc)
    return 0.0


def preset_key(path: Path) -> str:
    """缓存键 = wav 文件名（不含扩展名）。

    2026-12 用户：「文件名和 wav 文件名一样」——音频缓存叫 <sha1>.wav，数字人缓存就叫
    <sha1>.mp4，一一对应，主播在缓存管理里一眼能对上。wav 名本身就是
    service|voice|speed|volume|text 的 sha1，同一句话同一音色必然同名。
    """
    try:
        return Path(path).stem
    except (TypeError, ValueError):
        return ""


def legacy_preset_key(path: Path) -> str:
    """旧版缓存键（wav 内容 md5）：只用于兼容升级前已经录好的片。"""
    digest = hashlib.md5()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def preset_mp4(path: Path | None) -> Path | None:
    """这条 wav 有没有现成的数字人片（预合成缓存；老片按内容 md5 兜底）。"""
    if path is None:
        return None
    keys = [preset_key(path), legacy_preset_key(path)]
    for key in keys:
        if not key:
            continue
        target = PRESET_DIR / (key + ".mp4")
        if target.is_file() and target.stat().st_size > 0:
            return target
    return None


def _service_endpoint(cfg: Any, key: str) -> tuple[str, str, str]:
    """某家服务商的「连哪个端点、长什么样、走哪条画面通道」签名：(server_url, avatar_id, stream)。

    只用来判断「界面改完之后旧会话还算不算数」：LiveTalking 的形象只在 /offer 那一刻
    定死，地址换了同理；传输类型（WebRTC ↔ MJPEG）更是两条完全不同的画面通道——
    一条 PeerConnection 的会话在 MJPEG 那边根本不存在，所以改了也必须把旧会话扔掉
    （见 cfg setter）。签名没变就别动会话。
    """
    conf = getattr(cfg, "digital_human", None)
    services = getattr(conf, "services", None)
    svc = None
    if hasattr(services, "get"):
        try:
            svc = services.get(str(key or "").strip())
        except Exception:  # noqa: BLE001 - 配置半截不该挡住保存
            svc = None
    return (str(getattr(svc, "server_url", "") or "").strip().rstrip("/"),
            str(getattr(svc, "avatar_id", "") or "").strip(),
            str(getattr(svc, "stream", "") or "").strip().lower())


def _service_keys(cfg: Any) -> list[str]:
    """配置里出现过的服务商键（老配置可能只有 live_talking）。"""
    conf = getattr(cfg, "digital_human", None)
    services = getattr(conf, "services", None)
    keys = list(services.keys()) if hasattr(services, "keys") else []
    return [str(k or "").strip() for k in keys if str(k or "").strip()]


# ── 缓存目录 ──
def explicit_record_dir(conf: Any) -> Path | None:
    """主播显式填的「录制目录」（LiveTalking 安装目录下的 data/record），没填/不存在就 None。

    填了就能直接读本机文件；没填也不影响——客户端会走 `GET /record/<会话id>` 把录像
    拉回来（LiveTalking 没有命令行参数能改录像位置，见 live_talking.fetch_record）。
    """
    raw = str(getattr(conf, "record_dir", "") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if path.is_file():
        path = path.parent
    return path if path.is_dir() else None


def record_dir_path(conf: Any) -> Path | None:
    """录像最终会落到哪个目录：填了就按填的，没填就是 data/cache/video（取回来的地方）。"""
    path = explicit_record_dir(conf)
    if path is not None:
        return path
    try:
        VIDEO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return VIDEO_CACHE_DIR


def record_dir_ok(conf: Any) -> bool:
    """能不能拿到录像：现在不填目录也能拿到（HTTP 取回），只看缓存目录能不能写。"""
    return record_dir_path(conf) is not None


def cache_stats(fresh: bool = False) -> dict[str, Any]:
    """数字人缓存片的条数 / 体积（10 秒 TTL，fresh=True 立刻重扫）。

    心跳（/status/light 每 3 秒）会读 cacheCount：缓存目录跑久了可能上千个 mp4，
    每次都 iterdir + 逐个 stat 就是每拍上千次磁盘 IO。这里缓存 CACHE_STATS_TTL 秒，
    刚增删完要立刻反映真实值的接口（预合成 / 删除 / 清空）传 fresh=True。
    """
    now = time.time()
    cached = _CACHE_STATS_CACHE
    # 目录也要比：测试会把 PRESET_DIR 指到各自的临时目录，只按时间缓存会串味
    if (not fresh and cached["value"] is not None
            and cached.get("dir") == str(PRESET_DIR)
            and (now - float(cached["at"] or 0.0)) < CACHE_STATS_TTL):
        return dict(cached["value"])
    files = _cache_files()
    total = 0
    for path in files:
        try:
            total += path.stat().st_size
        except OSError:
            continue
    value = {"count": len(files), "bytes": total, "dir": str(PRESET_DIR)}
    cached["at"] = now
    cached["value"] = value
    cached["dir"] = str(PRESET_DIR)
    return dict(value)


def cache_files() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in _cache_files():
        try:
            size = path.stat().st_size
            mtime = path.stat().st_mtime
        except OSError:
            continue
        meta = PRESET_DIR / (path.stem + META_SUFFIX)
        text = ""
        try:
            text = str(json.loads(meta.read_text(encoding="utf-8")).get("text") or "")
        except (OSError, ValueError):
            text = ""
        rows.append({"name": path.name, "size": size, "mtime": mtime, "text": text})
    rows.sort(key=lambda r: r["mtime"], reverse=True)
    return rows


def remove_cache(name: str) -> bool:
    """删一个缓存片（连带它的 meta）；名字只认裸文件名，防止拿去删别的目录。"""
    raw = str(name or "").strip()
    if not raw or Path(raw).name != raw or not raw.lower().endswith(".mp4"):
        return False
    target = PRESET_DIR / raw
    if not target.is_file():
        return False
    try:
        target.unlink()
    except OSError as exc:
        logger.warning("删除数字人缓存失败 {}：{}", target, exc)
        return False
    meta = PRESET_DIR / (target.stem + META_SUFFIX)
    try:
        if meta.is_file():
            meta.unlink()
    except OSError:
        pass
    return True


def clear_cache() -> int:
    count = 0
    for path in list(_cache_files()) + list(PRESET_DIR.glob("*" + META_SUFFIX)):
        try:
            path.unlink()
            if path.suffix.lower() == ".mp4":
                count += 1
        except OSError:
            continue
    return count


# 缓存片名字 = TTS 缓存 wav 的 sha1（40 位十六进制）。清缓存只认这个形状：
# 同一个目录里如果有人放了别的视频（手工考进去的素材、临时导出），别一起删。
_CACHE_KEY_RE = re.compile(r"^[0-9a-f]{40}\.mp4$")

# cache_stats() 的结果缓存（at + value）：心跳每 3 秒读一次条数，别每次都把上千个
# 缓存片 iterdir 一遍。10 秒 TTL；刚增删完要立刻反映真实值的接口传 fresh=True。
_CACHE_STATS_CACHE: dict[str, Any] = {"at": 0.0, "value": None, "dir": ""}
CACHE_STATS_TTL = 10.0


def _cache_files() -> list[Path]:
    if not PRESET_DIR.is_dir():
        return []
    return sorted(p for p in PRESET_DIR.iterdir()
                  if _CACHE_KEY_RE.match(p.name) and p.is_file())


async def _wait_file(path: Path, timeout: float, min_size: int = 1) -> bool:
    """等一个文件写完（ffmpeg mux 是异步收尾的，问一次多半还没落盘）。"""
    started = time.time()
    stable = 0
    last = -1
    while time.time() - started < timeout:
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            size = 0
        if size >= min_size:
            if size == last:
                stable += 1
                if stable >= 3:
                    return True
            else:
                stable = 0
                last = size
        await asyncio.sleep(0.25)
    try:
        return path.is_file() and path.stat().st_size >= min_size
    except OSError:
        return False
