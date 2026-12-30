# -*- coding: UTF-8 -*-
"""audio 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
import re
import shutil
import time
from pathlib import Path
from typing import Any
from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from src.config import DATA_DIR
from src.app.tts.services import voice_assets
from src.core.events import Outbound
from src.core.runtime import runtime
from src.core.utils import audio_stem
from src.utils.audio.mic import resolve_input_device
from src.utils.audio.recorder import MIN_SECONDS, QUIET_PEAK, RecorderError

from src.core.uploads import read_upload
from src.core.errors import fail

router = APIRouter(tags=["app"])

# 素材库只认这些音频扩展名：列表、试听共用一份，避免把 db/json 之类塞给播放器
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg"}
MAX_UPLOAD_BYTES = 64 * 1024 * 1024   # 单个素材上传上限，防止一次塞进整个视频文件
# 素材库里的视频：和 video_sync.VIDEO_EXTS 保持一致（那边认的格式，这里才列得出来）
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv"}
# 音频素材散在这两个目录（历史原因：播报回复 / 关键词回复各一个库），
# 界面早就不分了——「素材库」一次把所有音频都列出来，这里就是那两个来源。
MEDIA_AUDIO_DIRS = ("播报回复", "关键词回复")
# 素材库只认这三个根目录（相对 data）：别的地方的文件不归素材库管，也不许从这里删
MEDIA_ROOTS = MEDIA_AUDIO_DIRS + ("视频",)
# 试听可以多看一个根：轮播池里的「音频素材行」（@audio:分组/x.wav）文件就落在 data/直播话术 下，
# 它不归素材库管（不许上传 / 删除），但必须能试听——否则点那一行的播放图标只会 400。
PREVIEW_ROOTS = MEDIA_ROOTS + ("直播话术",)
MAX_VIDEO_UPLOAD_BYTES = 512 * 1024 * 1024   # 视频上限放宽到 512MB（音频仍是 64MB）


def _as_text(value: Any) -> str:
    """FastAPI 查询参数在「直接调用函数」时拿到的还是 Query 对象（测试就这么调），按空串算。"""
    return value.strip() if isinstance(value, str) else ""


@router.get("/devices")
async def devices() -> dict[str, Any]:
    return runtime.devices()


@router.get("/audio/mic")
async def mic_level() -> dict[str, Any]:
    """麦克风电平（中控那条电平条用）：只回监视器状态，别的一概不算。

    为什么要单独开一个：电平条得按 200ms 的节奏刷，而 /status/light 是 2.5 秒一次、
    还要顺带算 broadcaster/source/tts/video 一整串状态。高频只取一个数字，
    就别让主播的机器每 200ms 去算一遍那些用不上的东西。
    """
    return {"ok": True, **runtime.mic.status()}


@router.post("/audio/stop")
async def audio_stop() -> dict[str, Any]:
    return await runtime.stop_audio()


@router.get("/media/files")
async def media_files() -> dict[str, Any]:
    """素材库（只有一个）：所有音频 + 所有视频，一次列完。

    为什么不再按目录分：主播眼里「播报回复」「关键词回复」是同一批素材，
    分开列等于让他记两套目录。音频来自 data/播报回复 与 data/关键词回复，
    视频来自 data/视频（含一层子目录，比如「礼物/礼物-玫瑰花.mp4」）。
    每项都带 rel（相对 data 的 posix 路径）：试听 / 插队列 / 删除 / 关键词规则挂素材全用它。
    """
    root = DATA_DIR.resolve()
    items: list[dict[str, Any]] = []

    def add(path: Path, kind: str, group: str) -> None:
        exts = VIDEO_EXTS if kind == "video" else AUDIO_EXTS
        if not (path.is_file() and path.suffix.lower() in exts):
            return
        try:
            rel = path.resolve().relative_to(root).as_posix()
        except ValueError:
            return
        stat = path.stat()
        items.append({
            "name": path.name,
            "rel": rel,
            "kind": kind,
            "group": group,
            "size": stat.st_size,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
        })

    for name in MEDIA_AUDIO_DIRS:
        base = DATA_DIR / name
        if not base.is_dir():
            continue
        for path in sorted(base.iterdir()):
            add(path, "audio", "")
    video_root = DATA_DIR / "视频"
    if video_root.is_dir():
        for entry in sorted(video_root.iterdir(), key=lambda p: (p.is_dir(), p.name)):
            if entry.is_dir():
                for sub in sorted(entry.iterdir()):
                    add(sub, "video", entry.name)
            else:
                add(entry, "video", "")
    audio = sum(1 for x in items if x["kind"] == "audio")
    video = len(items) - audio
    return {"ok": True, "files": items, "counts": {"audio": audio, "video": video, "total": len(items)}}


@router.get("/audio/files")
async def audio_files(dir: str = Query(""), recursive: int = Query(0)) -> dict[str, Any]:
    """列素材目录里的音频。

    recursive=1 时连子目录一起列：话术素材是 `data/直播话术/<话术文件名>/xxx.wav` 这种两层结构，
    「音频素材」tab 要看整个库，就得一次列完。返回的 `rel` 是相对 dir 的路径（含子目录），
    试听 / 插队列 / 删除都用它；`group` 是子目录名（话术文件名），根目录里的散文件为空串。
    """
    base = (DATA_DIR / dir).resolve() if dir else DATA_DIR
    if DATA_DIR.resolve() not in base.parents and base != DATA_DIR.resolve():
        raise fail("非法的目录")
    if not base.exists():
        return {"ok": True, "files": [], "dir": dir}
    files: list[dict[str, Any]] = []

    def add(path: Path, group: str) -> None:
        if not (path.is_file() and path.suffix.lower() in AUDIO_EXTS):
            return
        stat = path.stat()
        files.append({
            "name": path.name,
            "group": group,
            "rel": path.name if not group else group + "/" + path.name,
            "size": stat.st_size,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
        })

    if recursive:
        for entry in sorted(base.iterdir(), key=lambda p: (p.is_dir(), p.name)):
            if entry.is_dir():
                for sub in sorted(entry.iterdir()):
                    add(sub, entry.name)
            else:
                add(entry, "")
    else:
        for path in sorted(base.iterdir()):
            add(path, "")
    return {"ok": True, "dir": dir, "files": files}


def _resolve_media(rel: str, roots: tuple[str, ...] = MEDIA_ROOTS) -> tuple[Path | None, str]:
    """素材库里的一个文件（音频或视频）：name 是相对 data 的路径，锁在 roots 这几个根目录之内。"""
    raw = str(rel or "").replace("\\", "/").strip()
    if not raw:
        return None, "文件名为空"
    root = DATA_DIR.resolve()
    target = (DATA_DIR / raw).resolve()
    if target == root or root not in target.parents:
        return None, "非法的文件路径"
    try:
        parts = target.relative_to(root).parts
    except ValueError:
        return None, "非法的文件路径"
    if not parts or parts[0] not in roots:
        return None, "非法的文件路径"
    if not target.is_file() and parts[0] == "直播话术" and len(parts) == 2:
        # 兼容旧轮播池只存文件名：在「直播话术/<分组>/」里找唯一同名文件
        matches = [p for p in (DATA_DIR / "直播话术").glob("*/" + target.name) if p.is_file()]
        if len(matches) == 1:
            target = matches[0]
    if not target.is_file():
        return None, "文件不存在"
    suffix = target.suffix.lower()
    if suffix not in AUDIO_EXTS and suffix not in VIDEO_EXTS:
        return None, "不支持的素材格式：%s" % (suffix or "无扩展名")
    return target, ""


@router.post("/media/preview/stop")
async def media_preview_stop() -> dict[str, Any]:
    """只停掉「试听」用的本机播放，不碰播报队列 / 轮播 / 数字人。"""
    runtime.player.stop()
    return {"ok": True, "stopped": True}


@router.post("/media/preview")
async def media_preview(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """素材库的「试听 / 放一下」：音频交给播报器出声，视频直接放进绿幕窗口。

    视频只有一条路能看见——音画同步的播放器窗口；没启用就明确报错，
    不要静默什么都不发生（那是这个面板以前最容易被当成「坏了」的地方）。
    """
    target, err = _resolve_media(payload.get("name"), PREVIEW_ROOTS)
    if target is None:
        raise fail(err)
    preview_only = bool(payload.get("preview_only"))
    if target.suffix.lower() in VIDEO_EXTS:
        try:
            # 试听放一遍就收：循环的话窗口会一直被这段素材占着，回到场景还得手动停
            ok = await runtime.video.play(target, loop=False)
            reason = str((runtime.video.status() or {}).get("error") or "") if not ok else ""
        except Exception as exc:  # 播放器没配好、ffplay 缺失……
            ok, reason = False, str(exc)
        if not ok:
            raise fail("视频没能放出来：" + (reason or "先在「音画同步」里启用播放器"))
        return {"ok": True, "kind": "video", "name": target.name, "queued": False}
    if preview_only:
        # 只试听：直接交给本机播放器，不进播报队列、不启动播报、不影响正在播的队列逻辑
        try:
            await runtime.player.play(target, device=getattr(runtime.cfg.audio, "output_device", None), volume=1.0)
        except Exception as exc:  # noqa: BLE001
            raise fail("试听失败：" + str(exc))
        return {"ok": True, "kind": "audio", "name": target.name, "queued": False, "preview": True}
    ok = await runtime.broadcaster.enqueue(Outbound(
        category="file", text=target.stem, source="file",
        meta={"path": str(target), "name": target.name},
    ), force=True)
    if not ok:
        raise fail("播放失败：播报队列已满，或素材无法解码（详见客户端日志）")
    return {"ok": True, "kind": "audio", "name": target.name, "queued": bool(runtime.broadcaster.running)}


@router.post("/media/upload")
async def media_upload(request: Request, name: str = Query(...)) -> dict[str, Any]:
    """上传素材：按后缀自动归位——音频进 data/播报回复，视频进 data/视频。"""
    safe = Path(str(name)).name
    if not safe:
        raise fail("文件名不能为空")
    suffix = Path(safe).suffix.lower()
    if suffix in AUDIO_EXTS:
        base, limit = DATA_DIR / "播报回复", MAX_UPLOAD_BYTES
    elif suffix in VIDEO_EXTS:
        base, limit = DATA_DIR / "视频", MAX_VIDEO_UPLOAD_BYTES
    else:
        raise fail("不支持的素材格式：{}（音频 {}；视频 {}）".format(
            suffix or "无扩展名", "、".join(sorted(AUDIO_EXTS)), "、".join(sorted(VIDEO_EXTS))))
    # 先看声明的长度再边收边数：别等整个文件进内存才说「太大」
    body = await read_upload(request, limit, "素材")
    if not body:
        raise fail("文件内容为空")
    base.mkdir(parents=True, exist_ok=True)
    target = base / safe
    await asyncio.to_thread(target.write_bytes, body)
    return {"ok": True, "name": safe, "size": len(body),
            "rel": target.resolve().relative_to(DATA_DIR.resolve()).as_posix()}


@router.delete("/media/file")
async def media_delete(name: str = Query(...)) -> dict[str, Any]:
    """删除素材库里的一个文件（音频或视频）。"""
    target, err = _resolve_media(name)
    if target is None:
        raise fail(err)
    await asyncio.to_thread(target.unlink)
    return {"ok": True, "name": target.name}


def _resolve_audio(name: str) -> tuple[Path | None, str]:
    """把「播报回复/xxx.mp3」这种相对路径锁进 data 目录；返回 (路径, 错误原因)。"""
    raw = str(name or "").strip()
    if not raw:
        return None, "文件名为空"
    target = (DATA_DIR / raw).resolve()
    if DATA_DIR.resolve() not in target.parents:
        return None, "非法的文件路径"
    if not target.is_file():
        return None, "文件不存在"
    if target.suffix.lower() not in AUDIO_EXTS:
        # 目录里的 db/json 之类不是音频：给可读错误，别让播放器在后台报解码失败
        return None, "不支持的音频格式：%s" % (target.suffix or "无扩展名")
    return target, ""


def _resolve_voice_target(name: str, dir_value: str, service: str = "") -> Path:
    """音色目录里的一个文件：dir 过 voice_assets 白名单，name 只取文件名（挡 ../../）。"""
    try:
        base = voice_assets.resolve(dir_value, voice_assets.service_name(service))
    except ValueError as exc:
        raise fail(str(exc))
    safe = Path(str(name or "")).name
    if not safe:
        raise fail("文件名为空")
    target = (base / safe).resolve()
    if base not in target.parents:
        raise fail("非法的文件路径")
    if not target.is_file():
        raise fail("文件不存在")
    if target.suffix.lower() not in AUDIO_EXTS:
        raise fail("不支持的音频格式：%s" % (target.suffix or "无扩展名"))
    return target


@router.post("/audio/play")
async def audio_play(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    # 带 dir = 音色文件（可能在 data 之外的服务音色目录里）；不带 = 素材库里相对 data 的文件
    if str(payload.get("dir") or "").strip():
        target = _resolve_voice_target(payload.get("name"), payload.get("dir"), payload.get("service"))
        err = ""
    else:
        target, err = _resolve_audio(payload.get("name"))
    if target is None:
        raise fail(err)
    if bool(payload.get("preview_only")):
        try:
            await runtime.player.play(target, device=getattr(runtime.cfg.audio, "output_device", None), volume=1.0)
        except Exception as exc:  # noqa: BLE001
            raise fail("试听失败：" + str(exc))
        return {"ok": True, "queued": False, "preview": True, "name": target.name}
    ok = await runtime.broadcaster.enqueue(Outbound(
        category="file", text=target.stem, source="file",
        meta={"path": str(target), "name": target.name},
    ), force=True)
    if not ok:
        raise fail("播放失败：播报队列已满，或素材无法解码（详见客户端日志）")
    # 播报进行中 → 进队列排队；播报已停止 → Broadcaster 用 play_now 立刻出声
    return {"ok": True, "queued": bool(runtime.broadcaster.running), "name": target.name}


# 一次最多插多少条：防止误点「全选」把整库塞进队列（队列本身也才 200 条上限）
MAX_ENQUEUE = 50


@router.post("/audio/enqueue")
async def audio_enqueue(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """把勾选的素材按顺序插进**播报队列**（批量版试听，但落点是排队而不是抢播）。

    与 /audio/play 的区别：这里传 hold=True —— 播报中排在后面依次出声；
    播报没开始就先在队列里排着，点「开始播报」后照顺序播，不会一口气立刻全放出来。
    names 里的顺序就是排队顺序；坏文件跳过并回原因，不让一条坏了整批失败。
    """
    raw = payload.get("names")
    names = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else []
    single = str(payload.get("name") or "").strip()
    if single:
        names.append(single)
    names = [n.strip() for n in names if str(n).strip()]
    if not names:
        raise fail("先勾选要插入队列的音频")
    if len(names) > MAX_ENQUEUE:
        raise fail("一次最多插入 %d 条，请分批勾选" % MAX_ENQUEUE)
    inserted: list[str] = []
    skipped: list[dict[str, str]] = []
    for name in names:
        target, err = _resolve_audio(name)
        if target is None:
            skipped.append({"name": name, "error": err})
            continue
        ok = await runtime.broadcaster.enqueue(Outbound(
            category="file", text=target.stem, source="file",
            meta={"path": str(target), "name": target.name},
        ), hold=True)
        if ok:
            inserted.append(target.name)
        else:
            skipped.append({"name": target.name, "error": "队列已满，或该类型播报被暂停"})
    running = bool(runtime.broadcaster.running)
    if not inserted:
        reason = skipped[0]["error"] if skipped else "没有可插入的音频"
        raise fail("插入队列失败：" + reason)
    return {
        "ok": True,
        "inserted": len(inserted),
        "names": inserted,
        "skipped": skipped,
        "running": running,
        "queueSize": runtime.broadcaster.status().get("queueSize", 0),
    }


@router.get("/audio/voicefiles")
async def audio_voice_files(service: str = Query("")) -> dict[str, Any]:
    """某个 TTS 服务的音色文件。

    IndexTTS 系列：**服务参数里配的音色目录优先**（它只认服务端 prompts/ 下的文件名），
    data/音色/<service> 兜底、老文件也一起列出来；其它服务仍只看 data/音色/<service>。
    返回的每个文件都带自己的 dir，界面删除 / 试听时原样带回来即可。
    """
    try:
        name = voice_assets.service_name(_as_text(service))
    except ValueError as exc:
        raise fail(str(exc))
    primary = voice_assets.upload_dir(name)
    # 目录不存在就先建出来（老行为：点开面板就能看到 upload 落点）
    primary.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []
    for base in voice_assets.list_dirs(name):
        if not base.is_dir():
            continue
        for path in sorted(base.glob("*.wav")):
            stat = path.stat()
            files.append({
                "name": path.name,
                "size": stat.st_size,
                "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
                "dir": voice_assets.display(base),
            })
    return {
        "ok": True,
        "service": name,
        "dir": voice_assets.display(primary),
        "files": files,
    }


# ── 录制声音（克隆音色的参考音频；用户 2026-12 要求每个服务商都能录） ──
# 录在后端而不是页面里用 getUserMedia：本机已经有 sounddevice，录出来直接是 wav，
# 用的还是「系统设置 › 音频设备」里那块输入设备（和音频回避同一块麦）。
def _record_base(service: str, dir_value: str) -> Path:
    """录音落点 = 面板上「音色目录」那一格（与上传同一套白名单，非法目录立刻 400）。"""
    try:
        return voice_assets.resolve(dir_value, voice_assets.service_name(service))
    except ValueError as exc:
        raise fail(str(exc)) from exc


def _record_target(base: Path, raw: str) -> Path:
    """录音文件名：去非法字符、补 .wav、重名加 -2/-3（不覆盖上一次录的同一句）。"""
    stem = re.sub(r"\.wav$", "", audio_stem(raw, ""), flags=re.I).strip()
    if not stem:
        stem = "录音音色-" + time.strftime("%Y%m%d-%H%M%S")
    root = base.resolve()
    target = (root / (stem + ".wav")).resolve()
    if root not in target.parents:
        raise fail("非法的文件路径")
    n = 2
    while target.exists():
        target = (root / ("%s-%d.wav" % (stem, n))).resolve()
        n += 1
    return target


@router.get("/audio/record")
async def audio_record_status() -> dict[str, Any]:
    """录音状态：界面按 250ms 轮询它画计时 / 电平条。"""
    return {"ok": True, **runtime.recorder.status()}


@router.post("/audio/record/start")
async def audio_record_start(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """开始录音。落点先校验一遍：别让主播录完十几秒才发现音色目录非法。"""
    _record_base(_as_text(payload.get("service")), _as_text(payload.get("dir")))
    # 音频回避的麦克风监视器占着同一块声卡：先让它让开，录完由 rearm_mic() 放回去。
    runtime.mic.stop()
    setting = getattr(getattr(runtime.cfg, "audio", None), "input_device", "default")

    def _open() -> dict[str, Any]:
        return runtime.recorder.start(resolve_input_device(setting))

    try:
        status = await asyncio.to_thread(_open)
    except RecorderError as exc:
        runtime.rearm_mic()
        raise fail(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 枚举设备时的意外错误也要给可读答复
        runtime.rearm_mic()
        raise fail("打不开麦克风：%s" % exc) from exc
    return {"ok": True, **status}


@router.post("/audio/record/stop")
async def audio_record_stop() -> dict[str, Any]:
    """停止采集：音频留在后端内存里，界面随后可以「试听 / 重录 / 保存」。"""
    try:
        status = await asyncio.to_thread(runtime.recorder.stop)
    except RecorderError as exc:
        raise fail(str(exc)) from exc
    finally:
        runtime.rearm_mic()
    if float(status.get("seconds") or 0) < MIN_SECONDS:
        # 太短的片段克隆引擎用不上：直接丢掉，别留在缓冲区里骗主播以为能保存
        await asyncio.to_thread(runtime.recorder.cancel)
        raise fail("没录到声音（不到 %.1f 秒），检查麦克风后再录一次" % MIN_SECONDS)
    return {"ok": True, **status}


@router.get("/audio/record/preview")
async def audio_record_preview() -> Response:
    """还没保存的这一段（试听）：把内存里的 PCM 直接写成 wav 字节，不落盘。"""
    try:
        data = await asyncio.to_thread(runtime.recorder.preview_bytes)
    except RecorderError as exc:
        raise fail(str(exc)) from exc
    return Response(content=data, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/audio/record/save")
async def audio_record_save(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """把停止后留在缓冲区里的这段录音写成 wav，落进这个服务商的音色目录。"""
    base = _record_base(_as_text(payload.get("service")), _as_text(payload.get("dir")))
    status = runtime.recorder.status()
    peak = float(status.get("peak") or -100)
    device_name = str(status.get("deviceName") or "")
    target = _record_target(base, _as_text(payload.get("name")))
    try:
        base.mkdir(parents=True, exist_ok=True)
        seconds = await asyncio.to_thread(runtime.recorder.save, target)
    except RecorderError as exc:
        raise fail(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise fail("写入音色目录失败：%s" % exc) from exc
    finally:
        runtime.rearm_mic()
    warning = ""
    if peak < QUIET_PEAK:
        warning = "录音音量很低（峰值 %.0f dB），确认麦克风没静音、离话筒别太远" % peak
    stat = target.stat()
    return {
        "ok": True,
        "name": target.name,
        "dir": voice_assets.display(base),
        "seconds": round(float(seconds), 1),
        "size": stat.st_size,
        "deviceName": device_name,
        "warning": warning,
    }


@router.post("/audio/record/cancel")
async def audio_record_cancel() -> dict[str, Any]:
    """放弃这一段（关了录制窗 / 程序退出）：关流、丢帧，不落盘。"""
    await asyncio.to_thread(runtime.recorder.cancel)
    runtime.rearm_mic()
    return {"ok": True, **runtime.recorder.status()}


@router.get("/audio/voicefile")
async def audio_voice_file(name: str = Query(...), dir: str = Query(""),
                           service: str = Query("")) -> FileResponse:
    """音色目录里的一个 wav 字节（录完要转传到云端时用得上）。"""
    target = _resolve_voice_target(_as_text(name), _as_text(dir), _as_text(service))
    return FileResponse(str(target), media_type="audio/wav", filename=target.name)


@router.delete("/audio/file")
async def audio_delete(name: str = Query(...), dir: str = Query(""), service: str = Query("")) -> dict[str, Any]:
    """删除音色/素材目录下的一个音频文件。

    dir 走 voice_assets.resolve：data 目录照旧；服务的音色目录（可能在 data 之外）也允许。
    """
    try:
        base = voice_assets.resolve(_as_text(dir), voice_assets.service_name(_as_text(service)))
    except ValueError as exc:
        raise fail(str(exc))
    # name 允许带子目录（话术素材在 直播话术/<文件名>/ 下面），仍然锁死在 dir 之内
    rel = str(name or "").replace("\\", "/").strip()
    target = (base / rel).resolve()
    if target == base or base not in target.parents:
        raise fail("非法的文件路径")
    if not target.is_file():
        raise fail("文件不存在")
    await asyncio.to_thread(target.unlink)
    return {"ok": True, "name": target.name}


@router.post("/audio/upload")
async def audio_upload(request: Request, name: str = Query(...), dir: str = Query(""),
                       service: str = Query("")) -> dict[str, Any]:
    """上传音频：原始字节直传（前端 fetch body），省掉 multipart 依赖。

    传了 service 且没传 dir 时：IndexTTS 落它配置的音色目录，其它服务仍是 data/tts/<service>；
    传了 dir 则按 voice_assets.resolve 校验：data 目录，或（仅 IndexTTS）配置的音色目录。
    """
    raw_dir = _as_text(dir)
    raw_service = _as_text(service)
    if raw_dir or raw_service:
        try:
            base = voice_assets.resolve(raw_dir, voice_assets.service_name(raw_service))
        except ValueError as exc:
            raise fail(str(exc))
    else:
        base = DATA_DIR.resolve()
    safe = Path(str(name)).name
    if not safe:
        raise fail("文件名不能为空")
    suffix = Path(safe).suffix.lower()
    if suffix not in AUDIO_EXTS:
        raise fail("不支持的音频格式：{}（支持 {}）".format(
            suffix or "无扩展名", "、".join(sorted(AUDIO_EXTS))))
    body = await request.body()
    if not body:
        raise fail("文件内容为空")
    if len(body) > MAX_UPLOAD_BYTES:
        raise fail("文件太大：{:.1f} MB，上限 {} MB".format(
            len(body) / 1024 / 1024, MAX_UPLOAD_BYTES // 1024 // 1024))
    try:
        base.mkdir(parents=True, exist_ok=True)
        target = base / safe
        await asyncio.to_thread(target.write_bytes, body)
    except PermissionError:
        # 配置的 prompts 目录没写权限（IndexTTS 服务目录常被安装到 Program Files / 只读盘）：
        # 改落 data/tts/<service>，IndexTTS 会用绝对路径 voice_path 读它。
        fallback = voice_assets.fallback_dir(voice_assets.service_name(raw_service))
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            target = fallback / safe
            await asyncio.to_thread(target.write_bytes, body)
            base = fallback
        except OSError as exc:
            raise fail("音色目录没有写权限，退回 data/tts 也失败：%s" % exc)
    except OSError as exc:
        raise fail("写入音色目录失败：%s" % exc)
    return {"ok": True, "name": safe, "size": len(body), "dir": voice_assets.display(base)}


# ── 文本 → 克隆音频，直接存进回复音频素材库 ──
# 文件名规则和话术素材共用一套（src/core/utils.audio_stem）：去掉非法字符、压空白、限长。
def _audio_stem(raw: str, fallback: str = "克隆音频") -> str:
    """把一段文本变成合法的 wav 文件名（不含扩展名）。"""
    return audio_stem(raw, fallback)


@router.post("/audio/clone")
async def audio_clone(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """用当前克隆音色把一段文本合成成 wav，直接落进素材库（默认「播报回复」目录）。

    文件名默认取文本内容（同名视为重新生成，直接覆盖），也可以传 name 指定。
    与试听同一条合成链路：严格模式，指定的克隆引擎不可用就如实报错，不偷偷换 Edge。
    """
    text = str(payload.get("text") or "").strip()
    if not text:
        raise fail("请先输入要合成的文本")
    if len(text) > 500:
        raise fail("文本太长：一次最多 500 字，长句请分几条生成")
    dir_name = str(payload.get("dir") or "播报回复").strip() or "播报回复"
    base = (DATA_DIR / dir_name).resolve()
    if base != DATA_DIR.resolve() and DATA_DIR.resolve() not in base.parents:
        raise fail("非法的目录")
    stem = _audio_stem(str(payload.get("name") or text))
    result = await runtime.tts.preview(text, allow_fallback=False)
    if not result.get("ok") or not result.get("wav"):
        raise fail(str(result.get("error") or "克隆音频合成失败"))
    base.mkdir(parents=True, exist_ok=True)
    target = (base / (stem + ".wav")).resolve()
    if base not in target.parents:
        raise fail("非法的文件路径")
    replaced = target.exists()
    await asyncio.to_thread(shutil.copyfile, str(result["wav"]), str(target))
    stat = target.stat()
    return {
        "ok": True,
        "name": target.name,
        "replaced": replaced,
        "file": {
            "name": target.name,
            "size": stat.st_size,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
        },
        "service": result.get("service") or "",
        "voice": result.get("voice") or "",
        "degraded": bool(result.get("degraded")),
        "note": str(result.get("note") or ""),
    }


routers = [router]