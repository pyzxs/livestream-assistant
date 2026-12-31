# -*- coding: UTF-8 -*-
"""video 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
import mimetypes
import re
from typing import Any
import httpx
from fastapi import APIRouter, Body, Depends, Query, Request
from loguru import logger
from fastapi.responses import FileResponse, StreamingResponse
from src.core.runtime import runtime
from src.core.uploads import read_upload
from src.app.video.services.video_sync import (
    background_file,
    create_folder,
    delete_video,
    list_folders,
    list_image_files,
    list_video_files,
    list_videos,
    media_file,
    resolve_video,
    save_background,
    save_video,
)

from src.core import warmup
from src.core.errors import fail

router = APIRouter(tags=["app"])

# 外链视频代理的共用客户端：以前每个请求 new 一个 AsyncClient，绿幕页在画布上
# 反复挂/卸外链视频时会一直建连接池 + 重新 TLS 握手。进程内复用一个即可，
# 退出时由 lifespan 调 aclose_proxy_client() 关掉。
_proxy_client: httpx.AsyncClient | None = None
# 单条代理的总字节上限：外链是主播自己填的，但不能让一个无限流把画面
# /网络一直占着（以前完全没有上限）。
PROXY_MAX_BYTES = 512 * 1024 * 1024
PROXY_CHUNK = 64 * 1024


def _proxy_http() -> httpx.AsyncClient:
    global _proxy_client
    if _proxy_client is None or _proxy_client.is_closed:
        # verify 传启动预热好的证书库：不然第一次代理外链要重建 SSL 上下文（~1 秒，堵循环）
        _proxy_client = httpx.AsyncClient(timeout=30, follow_redirects=True, verify=warmup.ssl_context())
    return _proxy_client


async def aclose_proxy_client() -> None:
    """关掉共用代理客户端（main.py 的 lifespan 退出时调用）。"""
    global _proxy_client
    client, _proxy_client = _proxy_client, None
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"关闭代理客户端失败（忽略）：{exc}")


@router.get("/video")
async def video_status() -> dict[str, Any]:
    return {"ok": True, "status": runtime.video.status()}


@router.get("/video/folders")
async def video_folders() -> dict[str, Any]:
    folders = list_folders()
    return {"ok": True, "folders": folders,
            "videos": {name: [p.name for p in list_videos(name)] for name in folders}}


@router.post("/video/folders")
async def video_create_folder(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """在 data/视频 下新建文件夹（界面「新建视频文件夹」），返回最新的文件夹与视频清单。"""
    name = str(payload.get("name") or "").strip()
    try:
        created = create_folder(name)
    except ValueError as exc:
        raise fail(str(exc))
    except OSError as exc:
        raise fail("新建文件夹失败：%s" % exc)
    folders = list_folders()
    return {"ok": True, "folder": created, "folders": folders,
            "videos": {n: [p.name for p in list_videos(n)] for n in folders}}


@router.post("/video/stop")
async def video_stop() -> dict[str, Any]:
    """收画面：绿幕窗口的 <video> 播完、界面点停止都走这里。"""
    await runtime.video.stop()
    return {"ok": True, "status": runtime.video.status()}


@router.post("/video/test")
async def video_test(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """音画同步测试播放：指定变量（规则）、文件夹，或文件夹里的某个文件。"""
    variable = str(payload.get("variable") or "").strip()
    folder = str(payload.get("folder") or "").strip()
    file_name = str(payload.get("file") or "").strip()
    rules = list(runtime.cfg.video_sync.rules or [])
    rule = None
    for item in rules:
        if variable and item.variable == variable:
            rule = item
            break
    if rule is None and rules and not folder:
        rule = rules[0]
    target = rule.folder if rule is not None else folder
    if not target:
        raise fail("还没有配置视频变量")
    if file_name:
        # 界面上「试播」具体某个文件：只播它，不按规则挑
        try:
            video = resolve_video(target, file_name)
        except ValueError as exc:
            raise fail(str(exc))
    else:
        videos = list_videos(target)
        if not videos:
            raise fail("视频文件夹为空：%s（把视频放进 data/视频/%s）" % (target, target))
        video = videos[0]
    played = await runtime.video.play(video, loop=False)
    status = runtime.video.status()
    if not played:
        # 播放器缺失/启动失败时 play() 返回 False，不能假装成功
        raise fail(status.get("error") or "播放器启动失败")
    return {"ok": True, "playing": video.name, "folder": target, "status": status}


# ── 绿幕播放窗口（外壳开的无边框子窗口，页面由 /wall 提供） ──


@router.get("/video/wall/state")
async def video_wall_state() -> dict[str, Any]:
    """窗口轮询兜底：现在放哪一段、循环、音量、底色（WS 断线时也不至于停格）。"""
    return {"ok": True, "state": runtime.video.wall_state()}


@router.get("/video/wall/layout")
async def video_wall_layout() -> dict[str, Any]:
    """固定虚拟舞台 + 槽位模板 + 绑定（按需补拉，WS 的 wall_layout 事件丢了也不怕）。"""
    return {"ok": True, "layout": runtime.video.wall_layout()}


@router.get("/video/wall/playback")
async def video_wall_playback() -> dict[str, Any]:
    """本地 cue 时间线要的播放计划 + 服务端时钟锚点（按需补拉）。"""
    return {"ok": True, "plan": runtime.video.wall_playback()}


@router.post("/video/wall/scene")
async def video_wall_scene(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """直播窗口悬浮工具栏切场景（‹ 上一场 / › 下一场）。

    **这不是 2026-12-03 下线的「窗口命令通道」**（暂停 / 重播 / 黑场 / 静音那几个
    POST /api/video/wall/<name> 仍然 404——窗口不该被脚本
    遥控「停一下、重放一遍」）。切场景的语义是**改配置**：和界面点场景、关键词 / 礼物动作里
    选场景走同一个 VideoSync.switch_scene（写库 + 广播 config_updated + scene_switch），
    所以窗口、主界面预览、之后的下一次轮询看到的都是同一份真源。
    """
    ref = str(payload.get("id") or payload.get("scene") or "").strip()
    if not ref:
        raise fail("缺少场景 id")
    sid = str(runtime.video.switch_scene(ref, source="直播窗口工具栏") or "")
    if not sid:
        raise fail("场景不存在：%s" % ref)
    return {"ok": True, "sceneId": sid, "state": runtime.video.wall_state()}


@router.post("/video/wall/frame")
async def video_wall_frame(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """直播窗口悬浮工具栏的「画面比率」滑条：把画面尺寸换成预设的像素值。

    和主界面「画面比率」下拉同一套预设（DigitalHumanView.vue 的 FRAME_PRESETS），
    后端只认像素宽高（滑条负责把预设换算成宽高），尺寸范围 / 写哪个配置段 / 场景 ratio
    全在 VideoSync.set_frame 里校；成功返回新画布尺寸与最新状态，窗口据此重摆图层并改窗口大小。
    """
    try:
        frame = runtime.video.set_frame(payload.get("width"), payload.get("height"))
    except ValueError as exc:
        raise fail(str(exc))
    return {"ok": True, "frame": frame, "state": runtime.video.wall_state()}


@router.get("/video/wall/media")
async def video_wall_media(name: str = Query("")) -> FileResponse:
    """窗口取流：按「相对 data/视频 的路径」回视频文件。

    用 FileResponse（Starlette 自带 Range → 206），<video> 的循环与拖动都靠它；
    路径必须落在 data/视频 里，越界/非视频/不存在一律 400。
    """
    try:
        target = media_file(name)
    except ValueError as exc:
        raise fail(str(exc))
    media_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    # 同名文件被重新上传覆盖时，浏览器要回源校验（304 很便宜），不能拿启发式缓存当新图用
    return FileResponse(str(target), media_type=media_type, headers={"Cache-Control": "no-cache"})


@router.get("/video/wall/background")
async def video_wall_background(name: str = Query("")) -> FileResponse:
    """绿幕窗口取背景图（只允许 data/视频 下的图片）。"""
    try:
        target = background_file(name)
    except ValueError as exc:
        raise fail(str(exc))
    media_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    # 图片素材（背景 / 商品图 / 画布图层）都可能同名重传；每次回源校验，避免画布 / 素材库
    # 长期拿着旧图（2026-12-23 用户：「上传图片素材，要等一会才能在直播间显示」）
    return FileResponse(str(target), media_type=media_type, headers={"Cache-Control": "no-cache"})


@router.post("/video/background")
async def video_background_upload(request: Request, name: str = Query(...)) -> dict[str, Any]:
    """上传绿幕窗口背景图：原始字节直传，落到 data/视频/背景/，返回相对路径。"""
    from src.app.video.services.video_sync import MAX_BACKGROUND_BYTES

    # 以前是 await request.body()：20MB 上限要等整张图进内存才拦得住
    body = await read_upload(request, MAX_BACKGROUND_BYTES, "背景图")
    try:
        saved = await asyncio.to_thread(save_background, name, body)
    except ValueError as exc:
        raise fail(str(exc))
    except OSError as exc:
        raise fail("保存背景图失败：%s" % exc)
    return {"ok": True, **saved}


# ── 素材库「图片」页：画布 / 素材库要列 data/视频 下的图片 ──
@router.get("/video/images")
async def video_images() -> dict[str, Any]:
    """列 data/视频 下的图片（背景图、商品图、贴片），给「直播间 › 素材库 › 图片」。"""
    items = await asyncio.to_thread(list_image_files)
    return {"ok": True, "images": items, "count": len(items)}


# ── 远程素材代理：画布 / 挂件要把外链视频画进 canvas 做绿幕抠图 ──
@router.get("/video/proxy")
async def video_proxy(url: str = Query("")) -> StreamingResponse:
    """把 http(s) 视频透传回本机。

    2026-12 用户：「视频设置抠图没效果」——外链视频直接塞进 <video> 再 drawImage 到 canvas，
    画布会被标成「被污染」（跨域），getImageData() 直接抛 SecurityError，抠像就静默失效。
    走这个同源代理之后能正常读像素；只放行 http(s)，大小/超时都有上限。
    """
    target = str(url or "").strip()
    if not re.match(r"^https?://", target, re.I):
        raise fail("只支持 http(s) 视频地址")
    client = _proxy_http()
    try:
        req = client.build_request("GET", target, headers={"User-Agent": "livestream-assistant"})
        resp = await client.send(req, stream=True)
    except Exception as exc:
        raise fail("远程视频打不开：%s" % exc)
    if resp.status_code >= 400:
        await resp.aclose()
        raise fail("远程视频返回 %s" % resp.status_code)
    media_type = resp.headers.get("content-type") or "video/mp4"

    async def body():
        total = 0
        try:
            async for chunk in resp.aiter_bytes(PROXY_CHUNK):
                total += len(chunk)
                if total > PROXY_MAX_BYTES:
                    logger.warning(
                        "外链视频超过 {} MB 上限，提前结束：{}",
                        PROXY_MAX_BYTES // (1024 * 1024),
                        target,
                    )
                    return
                yield chunk
        finally:
            await resp.aclose()

    headers = {}
    if resp.headers.get("content-length"):
        headers["Content-Length"] = resp.headers["content-length"]
    return StreamingResponse(body(), media_type=media_type, headers=headers)


# ── 视频文件管理（界面「上传视频 / 试播 / 删除」） ──
@router.get("/video/files")
async def video_files(folder: str = Query("")) -> dict[str, Any]:
    """某个视频文件夹里的文件清单（相对路径 + 体积 + 修改时间）。"""
    try:
        items = await asyncio.to_thread(list_video_files, folder)
    except ValueError as exc:
        raise fail(str(exc))
    return {"ok": True, "folder": folder, "videos": items}


@router.post("/video/upload")
async def video_upload(request: Request, folder: str = Query(...), name: str = Query(...)) -> dict[str, Any]:
    """上传视频：原始字节直传（前端 fetch body），落到 data/视频/<folder>/ 下。"""
    # 512MB 上限先按 Content-Length 拦一次，再边收边数：以前是收完整个文件才判
    from src.app.video.services.video_sync import MAX_VIDEO_BYTES

    body = await read_upload(request, MAX_VIDEO_BYTES, "视频")
    try:
        saved = await asyncio.to_thread(save_video, folder, name, body)
    except ValueError as exc:
        raise fail(str(exc))
    except OSError as exc:
        raise fail("保存视频失败：%s" % exc)
    items = await asyncio.to_thread(list_video_files, folder)
    return {"ok": True, "videos": items, **saved}


@router.delete("/video/file")
async def video_delete(folder: str = Query(...), name: str = Query(...)) -> dict[str, Any]:
    """删除视频文件夹里的一个文件。"""
    try:
        removed = await asyncio.to_thread(delete_video, folder, name)
    except ValueError as exc:
        raise fail(str(exc))
    except OSError as exc:
        raise fail("删除视频失败：%s" % exc)
    items = await asyncio.to_thread(list_video_files, folder)
    return {"ok": True, "name": removed, "videos": items}


routers = [router]
