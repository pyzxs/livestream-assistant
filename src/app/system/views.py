# -*- coding: UTF-8 -*-
"""system 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from loguru import logger
from src.config import (
    APP_NAME,
    APP_VERSION,
    BACKUP_DIR,
    BROADCAST_DIR,
    DATA_DIR,
    KEYWORD_DIR,
    PROVIDERS,
    SCRIPT_DIR,
    VIDEO_DIR,
    VOICE_DIR,
    version_info,
)
from src.app.system.services import factory_service
from src.core.events import bus
from src.core.env_check import probe_environment
from src.core.proc import hidden_kwargs
from src.core.runtime import runtime

from src.core.errors import fail

open_router = APIRouter(tags=["open"])
router = APIRouter(tags=["app"])


# ── 打开素材目录 ──
_REVEAL_DIRS = {
    "broadcast": BROADCAST_DIR, "播报回复": BROADCAST_DIR,
    "script": SCRIPT_DIR, "话术": SCRIPT_DIR, "直播话术": SCRIPT_DIR,
    "keyword": KEYWORD_DIR, "关键词回复": KEYWORD_DIR,
    "voice": VOICE_DIR, "音色": VOICE_DIR,
    "video": VIDEO_DIR, "视频": VIDEO_DIR,
    "backup": BACKUP_DIR, "备份": BACKUP_DIR,
}


@open_router.post("/ui/switch")
async def ui_switch(payload: dict = Body(default={})) -> dict[str, Any]:
    """调试用：让已打开的界面切到指定标签页（无浏览器自动化时用于逐页核对界面）。"""
    tab = str(payload.get("tab") or "").strip()
    if not tab:
        raise HTTPException(status_code=400, detail="缺少标签页名")
    bus.publish({"type": "ui_tab", "tab": tab})
    return {"ok": True, "tab": tab}


@open_router.post("/ui-log")
async def ui_log(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """前端报错回传：把浏览器里的 JS 异常写进服务端日志，方便排查界面问题。"""
    level = str(payload.get("level") or "error").lower()
    message = str(payload.get("message") or "")[:2000]
    # 2026-11-29：ResizeObserver 的循环告警是浏览器良性噪音（界面看不出异常，
    # 浏览器自己会重试），前端已过滤；这里再兜一层，老前端 / 打包版也不会刷日志。
    if "ResizeObserver loop" in message:
        return {"ok": True, "ignored": True}
    stack = str(payload.get("stack") or "")[:4000]
    if level not in {"debug", "info", "warning", "error"}:
        level = "error"
    getattr(logger, level)("[前端] " + message + (("\n" + stack) if stack else ""))
    return {"ok": True}


@open_router.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "app": APP_NAME, "version": APP_VERSION, "ts": time.time()}


@open_router.get("/version")
async def version() -> dict[str, Any]:
    return {**version_info(), "build": "independent"}


@router.get("/providers")
async def providers() -> dict[str, Any]:
    return {key: {"label": val["label"], "base_url": val["base_url"], "models": val["models"],
                  "model": val["model"], "doc": val.get("doc", "")} for key, val in PROVIDERS.items()}


@router.get("/status")
async def status() -> dict[str, Any]:
    return runtime.status()


@router.get("/status/light")
async def status_light(wall: bool = Query(False), hidden: bool = Query(False)) -> dict[str, Any]:
    """全界面的统一心跳：一个请求拿齐「每隔几秒就要看」的所有状态。

    2026-12-05 用户（网络面板截图）：主界面 + 绿幕窗口原来各开三四个定时器
    （/status/light、/video/wall/state、/digital-human、/digital-human/view），
    同一份状态被翻来覆去地问。现在这些都并进这一条；数字人只带内存快照
    （snapshot() 不打网络探测），绿幕播放状态直接读内存，都不会因为界面轮询去打扰云端服务。
    """
    if wall:
        # 绿幕窗口就是这么打心跳的：队列视频据此知道窗口在不在，别对着没开的窗口空等 180 秒。
        # hidden=1：窗口被收起（Electron hide）时页面自己报——视频现在没有画面可显示，
        # 队列视频据此快速失败而不是等 180 秒（见 VideoSync.wall_visible）。
        runtime.video.note_wall_seen(hidden=hidden)
    # 只要 paused / queueSize / current（心跳每 3 秒一次），不要整份 status() 的队列快照 + history
    q = runtime.broadcaster.light_status()
    # 采集源状态只取一次：以前这一行调了三次 sources.status()，每次都重算整份源状态。
    src = runtime.sources.status()
    # video 只报 running（light_status），不要为了一个布尔值去算整份 status()：
    # 那份里还有 wall_state（画布图层 + 预热图 stat）、list_folders() 的目录扫描和规则表。
    return {
        "broadcasting": runtime.broadcasting,
        "broadcastMode": runtime.broadcaster.mode,
        "queuePaused": bool(q.get("paused")),
        "queueSize": q["queueSize"],
        "current": q["current"],
        # 丢弃计数（总线 / 播报 / 写库）：只带 dropped/failed，不带 published/queued，
        # 否则这两个值每拍都在变，前端「没变就不替换」的优化会失效。
        "drops": runtime.drop_stats(),
        "script": runtime.script.status(),
        "source": {"active": src.get("active", ""),
                   "running": src.get("running", False),
                   "events": src.get("events", 0)},
        "mic": runtime.mic.status(),
        "tts": runtime.tts.status(),
        "video": runtime.video.light_status(),
        # 绿幕窗口要的播放状态（放哪一段 / 循环 / 音量 / 背景 / 画布图层）。
        # 只有绿幕窗口会传 ?wall=1：主界面用不到，别让这份带图层的大对象每 3 秒跑一趟。
        # 算一次就够：以前 status() 内部已经算过一遍 wall_state，这里又算一遍（每拍两趟）。
        "wall": runtime.video.wall_state() if wall else {},
        # 数字人：启用 / 服务商 / 会话 / 15 秒缓存里的在线状态 / rtc 凭证 / 取景位置
        "digital": runtime.digital.snapshot(),
        "ts": time.time(),
    }


@router.get("/env")
async def env(force: bool = Query(False)) -> dict[str, Any]:
    """运行环境自检：受限令牌/沙箱、子进程管道、麦克风、自带运行时。

    网页采集起不来时先看这里：`issues` 为空说明环境没问题，否则每条都带
    `message`（结论）与 `hint`（怎么办）。默认走 60 秒缓存，`?force=1` 强制重测。
    `runtime` 段是「装完即用」的验收点：ffmpeg / ffplay / 内置 Chromium 的路径、
    是否随包自带、ffmpeg 版本——主播机没装 ffmpeg、没跑 playwright install 时，
    这三项也应当都在。
    """
    return await probe_environment(force=force)


@router.get("/logs")
async def logs(limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
    return {"logs": runtime.log_tail(limit)}


@router.delete("/logs")
async def clear_logs() -> dict[str, Any]:
    runtime.clear_logs()
    return {"ok": True}


@router.post("/reveal")
async def reveal(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """在资源管理器里打开素材/备份目录。"""
    kind = str(payload.get("kind") or "").strip()
    raw = str(payload.get("dir") or "").strip()
    # 音色目录可能是 data 之外的服务目录（IndexTTS 的 prompts/），按服务配置解析
    if kind.lower() in ("voice", "音色", "voicefiles"):
        from src.app.tts.services import voice_assets
        try:
            target = voice_assets.upload_dir(voice_assets.service_name(payload.get("service")))
        except ValueError as exc:
            raise fail(str(exc))
    else:
        target = _REVEAL_DIRS.get(kind.lower() if kind else "")
    if target is None and raw:
        candidate = (DATA_DIR / raw).resolve()
        if DATA_DIR.resolve() not in candidate.parents and candidate != DATA_DIR.resolve():
            raise fail("非法的目录")
        target = candidate
    if target is None:
        raise fail("未知的目录：%s" % (kind or raw or "空"))

    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)

    def _open(path: Path) -> None:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             **hidden_kwargs())

    try:
        await asyncio.to_thread(_open, target)
    except Exception as exc:
        raise fail("打开目录失败：%s" % exc)
    return {"ok": True, "path": str(target)}


@router.post("/factory-reset")
async def factory_reset(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """恢复出厂：设置与配置、关键词、播报与回复、礼物动作、素材库、缓存、直播场次全部清空，
    配置回到出厂默认。

    两件事一起做：
      1) 先把还在出声的东西停掉（轮播 / 播报队列 / 正在播放的那一段）——数据都要删了，
         不能让队列边删边念；
      2) 清库表（含直播场次 / 历史统计）+ 镜像目录（含素材库的图片视频）+ 缓存，再把整份
         配置换回出厂默认（克隆音色与浏览器登录态保留，见 factory_service 模块开头的说明）。

    `confirm` 必须是「恢复出厂设置」：这是不可撤销的破坏性操作，不能让误调的
    脚本 / curl 把主播本机的配置和话术清掉。
    """
    if str(payload.get("confirm") or "").strip() != factory_service.CONFIRM_TEXT:
        raise fail("恢复出厂要二次确认：请传 confirm=%s" % factory_service.CONFIRM_TEXT)
    # 停声音：停播会把轮播、任务、队列一起停；没在播就直接停轮播
    try:
        if runtime.broadcasting:
            await runtime.stop_broadcast()
        else:
            await runtime.stop_script()
    except Exception as exc:  # noqa: BLE001 - 停不下来也要继续清，界面会重新读状态
        logger.warning("恢复出厂：停止播报失败：{}", exc)
    try:
        await runtime.broadcaster.clear("恢复出厂")
    except Exception as exc:  # noqa: BLE001
        logger.warning("恢复出厂：清空播报队列失败：{}", exc)
    # 停采集：源还在跑的话，库刚清完它就把下一批弹幕 / 礼物写回 events，
    # 界面刷新后又能看到「场次 1 + 刚进来的弹幕」，等于没清干净。
    try:
        if runtime.sources.status().get("running"):
            await runtime.stop_source()
    except Exception as exc:  # noqa: BLE001 - 停不下来也要继续清
        logger.warning("恢复出厂：停止直播源失败：{}", exc)
    # 清库 / 文件（IO 重活丢线程池，别卡住事件循环）
    result = await asyncio.to_thread(factory_service.reset_all, runtime.cfg)
    # 场次表已经整表清空：内存里的当前场次也归零，别往已删的场次上继续记账
    try:
        runtime.sessions.reset()
    except Exception as exc:  # noqa: BLE001 - 内存状态清不掉不影响已经清完的数据
        logger.warning("恢复出厂：重置当前直播场次失败：{}", exc)
    # 内存里的配置也换掉：apply_config 会打到每个部件、写库并广播 config_updated
    runtime.apply_config(factory_service.default_config(runtime.cfg))
    return {"ok": True, "result": result}


routers = [open_router, router]
