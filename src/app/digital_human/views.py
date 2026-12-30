# -*- coding: UTF-8 -*-
"""digital_human 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from src.core.runtime import runtime
from src.core.errors import fail
from src.utils.avatar.base import AvatarError
from src.utils.tts.base import TTSError
from src.app.digital_human.services import digital_human as dh
from src.app.digital_human.services.local_record import UPLOAD_MAX
from src.app.digital_human.services.mjpeg_stream import MjpegStream

router = APIRouter(tags=["app"])

TEST_TEXT = "大家好，我是你的数字人主播。这是一句测试，用来确认声音和口型能对上。"

# ── 数字人克隆（LiveTalking 形象生成 API，2026-12） ──
# LiveTalking 的 /api/avatar 只认 multipart；客户端这边不引入 python-multipart，
# 所以界面用「原始字节 + query 参数」上传视频，后端边收边写临时文件再转成 multipart。
AVATAR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
AVATAR_MODELS = ("wav2lip", "musetalk")
AVATAR_VIDEO_MAX = 300 * 1024 * 1024
AVATAR_VIDEO_MIME = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}
# 生成参数（两代模型共用一份白名单；界面按模型显示对应的几项，空值不发）
AVATAR_PARAM_KEYS = ("img_size", "face_det_batch_size", "pads", "nosmooth",
                     "bbox_shift", "extra_margin", "parsing_mode", "version")


def _avatar_video_name(raw: Any) -> tuple[str, str]:
    """上传文件名只留 basename + 认得的扩展名（不让 ../ 进 multipart 的 filename）。"""
    name = Path(str(raw or "")).name
    suffix = Path(name).suffix.lower()
    if suffix not in AVATAR_VIDEO_MIME:
        suffix = ".mp4"
    return "avatar" + suffix, AVATAR_VIDEO_MIME[suffix]


def _avatar_params(request: Request) -> dict[str, str]:
    out: dict[str, str] = {}
    for key in AVATAR_PARAM_KEYS:
        value = str(request.query_params.get(key) or "").strip()
        if value:
            out[key] = value
    return out


def _avatar_payload(data: dict[str, Any]) -> dict[str, Any]:
    """把形象库 + 任务合并成界面直接用的一份：状态 / 进度以任务为准，缩略图走后端代理。

    缩略图不直接给 LiveTalking 的绝对地址：它是按「谁请求它」拼 host 的，远端 / 换端口都会歪；
    而且浏览器直连 8010 会被 CORS 挡（<img> 不受 CORS 限制，但远端 https 页面里混 http 会被拦）。
    """
    provider = str(data.get("provider") or "")
    # 同一个 avatar_id 可能被生成过多次：服务端按开始时间倒序下发，先到的才是最新那条
    # （直接 dict 推导会被后到的旧任务覆盖，界面上已经完成的新形象又变回「生成中」）。
    tasks: dict[str, dict[str, Any]] = {}
    for task in data.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        task_avatar = str(task.get("avatar_id") or "").strip()
        if task_avatar and task_avatar not in tasks:
            tasks[task_avatar] = task
    items: list[dict[str, Any]] = []
    for row in data.get("items") or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        avatar_id = str(item.get("avatar_id") or "").strip()
        if not avatar_id:
            continue
        task = tasks.get(avatar_id) or {}
        status = str(task.get("status") or item.get("status") or "").lower()
        item["status"] = status
        if task:
            item["taskId"] = str(task.get("task_id") or "")
            item["progress"] = int(task.get("progress") or 0)
            item["error"] = str(task.get("error") or "")
        else:
            item["taskId"] = ""
            item["progress"] = 100 if status == "completed" else 0
            item["error"] = str(item.get("error") or "")
        if status == "completed":
            item["progress"] = 100
        thumb = str(item.get("thumbnail") or "").strip()
        if thumb:
            stamp = str(item.get("updated_at") or item.get("created_at") or avatar_id)
            item["thumbnail"] = (
                "/api/digital-human/avatar/thumbnail?provider=" + quote(provider, safe="")
                + "&avatar_id=" + quote(avatar_id, safe="")
                + "&v=" + quote(stamp, safe=""))
        else:
            item["thumbnail"] = ""
        items.append(item)
    return {"provider": provider, "items": items, "tasks": data.get("tasks") or []}


@router.get("/digital-human")
async def digital_human_status(force: bool = False) -> dict[str, Any]:
    return {"ok": True, "status": await runtime.digital.status(force=force)}


@router.get("/digital-human/vidu/avatars")
async def vidu_avatars() -> dict[str, Any]:
    """读当前 Vidu 账号下的形象资产：界面“读取形象”用，避免把 character_id 当 avatar_id。"""
    if str(getattr(runtime.digital, "provider", "") or "") != "vidu":
        raise fail("当前数字人服务商不是 Vidu")
    from src.utils.avatar.vidu.provider import ViduAvatar

    adm = ViduAvatar(runtime.cfg, runtime.digital.service("vidu"))
    try:
        items = await adm.list_avatars()
    except AvatarError as exc:
        raise fail(str(exc))
    finally:
        try:
            await adm.close()
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "items": items}


@router.post("/digital-human/vidu/avatar")
async def vidu_avatar_create(request: Request, name: str = Query("")) -> dict[str, Any]:
    """上传一张形象图 → Vidu /live/v1/avatars 建资产 → 返回 avatar_id（界面直接填回）。"""
    if str(getattr(runtime.digital, "provider", "") or "") != "vidu":
        raise fail("当前数字人服务商不是 Vidu")
    body = await request.body()
    if not body:
        raise fail("形象图片是空的")
    mime = str(request.headers.get("content-type") or "image/png").split(";")[0].strip()
    from src.utils.avatar.vidu.provider import ViduAvatar

    adm = ViduAvatar(runtime.cfg, runtime.digital.service("vidu"))
    try:
        # name：界面上填的「数字人名称」，一起拿去建形象资产（Vidu 那边会回 name）
        item = await adm.create_avatar(body, mime=mime, name=str(name or "").strip())
    except AvatarError as exc:
        raise fail(str(exc))
    finally:
        try:
            await adm.close()
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, **item}


# ── 数字人克隆（LiveTalking 形象生成 API，2026-12） ──
@router.get("/digital-human/avatars")
async def digital_human_avatars(provider: str = Query("")) -> dict[str, Any]:
    """LiveTalking 形象库 + 生成任务（界面「数字人克隆」弹窗左栏）。"""
    try:
        data = await runtime.digital.avatars(provider)
    except AvatarError as exc:
        raise fail(str(exc))
    return {"ok": True, **_avatar_payload(data)}


@router.post("/digital-human/avatar")
async def digital_human_avatar_create(request: Request, provider: str = Query("")) -> dict[str, Any]:
    """上传一段形象视频 → 建一个数字人形象（原始字节上传，query 带形象 id / 模型 / 参数）。

    真正干活的是 LiveTalking 的 POST /api/avatar：它把视频存进自己的 data/tmp，起一个
    异步生成任务（GPU 上一次只跑一条），随后用 GET /api/avatar/task/<id> 查进度。
    这里先校验 id / 模型 / 大小，再边收边写临时文件转 multipart——视频可能上百 MB，
    不把整段读进内存、也不额外落一份明文文件。
    """
    key = str(provider or "").strip() or runtime.digital.provider
    try:
        key = runtime.digital.avatar_provider(key)
    except AvatarError as exc:
        raise fail(str(exc))
    q = request.query_params
    avatar_id = str(q.get("avatar_id") or "").strip()
    if not AVATAR_ID_RE.match(avatar_id):
        raise fail("形象 id 只能用字母 / 数字 / 下划线 / 减号，1~64 位（例如 xiaomei_01）")
    model = str(q.get("model") or "").strip().lower()
    if model not in AVATAR_MODELS:
        raise fail("生成模型要选 wav2lip 或 musetalk（要和 LiveTalking 启动时的 --model 一致）")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > AVATAR_VIDEO_MAX:
        raise fail("形象视频太大（%.0f MB），请控制在 %d MB 以内"
                   % (declared / 1048576.0, AVATAR_VIDEO_MAX // 1048576))
    filename, mime = _avatar_video_name(q.get("filename"))
    name = str(q.get("name") or "").strip() or avatar_id
    description = str(q.get("description") or "").strip()
    params = _avatar_params(request)
    spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    size = 0
    buffer = bytearray()
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            size += len(chunk)
            if size > AVATAR_VIDEO_MAX:
                raise fail("形象视频太大：上传超过 %d MB，请剪短一点再试"
                           % (AVATAR_VIDEO_MAX // 1048576))
            buffer.extend(chunk)
            # 大 IO 不进事件循环：攒够 1MB 交给线程写，
            # 也别每 64KB 就切一次线程——这里是最热的收包路径。
            if len(buffer) >= 1048576:
                await asyncio.to_thread(spool.write, bytes(buffer))
                buffer.clear()
        if size <= 0:
            raise fail("形象视频是空的：请重新选择文件")
        if buffer:
            await asyncio.to_thread(spool.write, bytes(buffer))
            buffer.clear()
        spool.seek(0)
        try:
            out = await runtime.digital.create_avatar(
                key, spool, filename, avatar_id=avatar_id, name=name,
                description=description, model=model, params=params, mime=mime)
        except AvatarError as exc:
            raise fail(str(exc))
    finally:
        spool.close()
    return {"ok": True, "provider": key, "avatarId": out.get("avatar_id") or avatar_id,
            "taskId": out.get("task_id") or "", "bytes": size}


@router.get("/digital-human/avatar/task")
async def digital_human_avatar_task(provider: str = Query(""), task_id: str = Query("")) -> dict[str, Any]:
    """查一条克隆任务的进度（pending → running → completed / failed）。"""
    tid = str(task_id or "").strip()
    if not tid:
        raise fail("缺少任务 id")
    try:
        key = runtime.digital.avatar_provider(provider)
        task = await runtime.digital.avatar_task(key, tid)
    except AvatarError as exc:
        raise fail(str(exc))
    return {"ok": True, "provider": key, "task": task}


@router.delete("/digital-human/avatar")
async def digital_human_avatar_delete(provider: str = Query(""), avatar_id: str = Query("")) -> dict[str, Any]:
    """删除一个形象（不可恢复：LiveTalking 会连 data/avatars/<id> 目录一起删）。"""
    aid = str(avatar_id or "").strip()
    if not AVATAR_ID_RE.match(aid):
        raise fail("要删除的形象 id 不合法")
    try:
        key = runtime.digital.avatar_provider(provider)
        await runtime.digital.delete_avatar(key, aid)
    except AvatarError as exc:
        raise fail(str(exc))
    return {"ok": True, "provider": key, "avatarId": aid}


@router.get("/digital-human/avatar/thumbnail")
async def digital_human_avatar_thumbnail(provider: str = Query(""),
                                         avatar_id: str = Query("")) -> Response:
    """形象缩略图代理（<img> 直接用）：LiveTalking 没有图时回 404，前端退回首字母占位。"""
    aid = str(avatar_id or "").strip()
    if not AVATAR_ID_RE.match(aid):
        return Response(status_code=404)
    try:
        body, mime = await runtime.digital.avatar_thumbnail(provider, aid)
    except AvatarError:
        return Response(status_code=404)
    if not body:
        return Response(status_code=404)
    return Response(content=body, media_type=mime or "image/jpeg",
                    headers={"Cache-Control": "no-store"})


@router.get("/digital-human/view")
async def digital_human_view() -> dict[str, Any]:
    """数字人在画布里的位置 / 缩放：绿幕窗口和预览都按它画。"""
    conf = runtime.cfg.digital_human
    return {"ok": True, "view": {
        "x": float(getattr(conf, "view_x", 0.0) or 0.0),
        "y": float(getattr(conf, "view_y", 0.0) or 0.0),
        "scale": float(getattr(conf, "view_scale", 1.0) or 1.0),
    }}


@router.post("/digital-human/view")
async def digital_human_view_save(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """预览里拖 / 缩放后写回（-100~100 百分比、缩放 0.2~3）。"""
    conf = runtime.cfg.digital_human

    def _num(key: str, lo: float, hi: float, fallback: float) -> float:
        try:
            value = float(payload.get(key, fallback))
        except (TypeError, ValueError):
            value = fallback
        return max(lo, min(hi, value))

    conf.view_x = _num("x", -100.0, 100.0, 0.0)
    conf.view_y = _num("y", -100.0, 100.0, 0.0)
    conf.view_scale = _num("scale", 0.2, 3.0, 1.0)
    from src.config.settings import save_config
    save_config(runtime.cfg)
    return {"ok": True, "view": {"x": conf.view_x, "y": conf.view_y, "scale": conf.view_scale}}


@router.post("/digital-human/probe")
async def digital_human_probe(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """重新探一次在不在线（界面上每个服务商的「检测」按钮）。

    body 可以带 `{"provider": "vidu"}` 指定探哪一家（不切当前服务商，只探）；
    不带就探当前这一家，跟老行为一致。
    """
    provider = str(payload.get("provider") or "").strip() or runtime.digital.provider
    # 不管「启用服务商」有没有打开，检测都要真探一次；否则关着的时候 status()
    # 会直接返回 online=false，界面就永远检测不通过（启用前先检测的死循环）。
    probed = await runtime.digital.probe(force=True, provider=provider)
    # probe_current=False：只探刚点的那一家，别顺手把「当前启用」那家也探一遍
    # （2026-12-05 用户：「点检测只检测选中的服务商，不要检测其它服务商」）。
    status = await runtime.digital.status(probe_current=False)
    status["probed"] = {"provider": provider, **probed}
    if provider == status.get("provider"):
        status["online"] = bool(probed.get("online"))
        status["onlineError"] = str(probed.get("error") or "")
    return {"ok": True, "status": status}


@router.post("/digital-human/session")
async def digital_human_session(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """绿幕窗口 WebRTC 连上后把会话 id 报回来：没有它，播报音频投不进去。

    报空 sessionid = 窗口 / 预览 iframe / 格子窗口关掉了。这时不只清本地池：
    LiveTalking 收不到浏览器的 pc.close()，必须我们代它 POST /close，否则那个会话的
    槽位一直占着（2026-12 用户现场：连满 5 个后日志刷 "Maximum session limit reached"）。
    body 里的 kind 指明是哪一路：main（默认）/ preview / channel；provider 是哪家。
    role（2026-12-12 方案 C）：同一个 kind 再分角色——preview 下 "canvas"（画布取景框）
    和 ""（数字人管理预览）各占一个槽，互不顶替；老前端不传 role 时行为不变。
    """
    sid = str(payload.get("sessionid") or "").strip()
    kind = str(payload.get("kind") or "").strip()
    provider = str(payload.get("provider") or "").strip()
    role = str(payload.get("role") or "").strip().lower()
    # release=true：我报的是「我要关掉的是这一条」，不是「这一路现在是这条」。
    # 两块预览 iframe 共用 preview:<provider> 一个槽，谁断开就按槽关会把别人的活会话关掉
    # （2026-12-12 用户现场：预览和取景框互相杀，LiveTalking 里一直 Creating session → closed）。
    # 让窗口把自己手里的 sid 一起带上来，服务层只关 id 对得上的那一条。
    release = bool(payload.get("release")) and bool(sid)
    if not sid or release:
        try:
            released = runtime.digital.release_session(kind=kind, provider=provider, sid=sid, role=role)
        except ValueError as exc:
            raise fail(str(exc))
        return {"ok": True, "sessionid": "", "released": released}
    if kind == "preview":
        return {"ok": True, "sessionid": runtime.digital.set_preview_session(provider, sid, role)}
    if kind == "channel":
        return {"ok": True, "sessionid": runtime.digital.set_channel_session(provider, sid)}
    return {"ok": True, "sessionid": runtime.digital.set_session(sid)}


@router.get("/digital-human/session-pool")
async def digital_human_session_pool() -> dict[str, Any]:
    """会话池一眼账（诊断用）：播报会话 + 各家预览会话、各自多久没用了。

    2026-12 用户：会话别反复创建，没过期就一直用——这里能看到池里现在有什么。
    """
    return {"ok": True, "pool": runtime.digital.session_pool()}


@router.get("/digital-human/heartbeat")
async def digital_human_heartbeat() -> dict[str, Any]:
    """视频播报期间前端定时探活：LiveTalking 会话丢了要能停队列，而不是每条都白等。"""
    try:
        return {"ok": True, **await runtime.digital.heartbeat()}
    except Exception as exc:  # noqa: BLE001
        # 心跳接口自己出错不等于会话死了：alive=None 让前台「未知就别停播」
        return {"ok": False, "alive": None, "session": "", "error": str(exc)}


@router.post("/digital-human/offer")
async def digital_human_offer(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """把绿幕窗口的 SDP 转给 LiveTalking（浏览器直连 8010 会被 CORS 拦）。

    回来顺手就记下会话 id，不用等窗口再报一次。
    """
    if not str(payload.get("sdp") or "").strip():
        raise fail("Offer 里没有 sdp")
    # 2026-11-29 用户：每个服务商要有自己的预览——预览 iframe 可以指定 provider，
    # 只跟这家建 WebRTC 会话，不影响当前启用中的那家、也不占播报会话。
    want = str(payload.get("provider") or "").strip() or runtime.digital.provider
    # 云端（Vidu）根本不走本机 WebRTC。以前这道判断只对「它就是当前服务商」生效：
    # 当前是 LiveTalking、预览别家 Vidu 时会掉进下面那条 LiveTalking 分支，拿云端地址
    # 去 POST 一份 SDP（2026-12-05 用户：点 Vidu 的「检测」冒出一串 /offer 400）。
    # 方案 C：预览位再按角色分槽（canvas=画布取景框 / preview=数字人管理预览 / wall=上播）
    role = str(payload.get("role") or "").strip().lower()
    meta_of = getattr(runtime.digital, "meta", None)
    kind = str((meta_of(want) if callable(meta_of) else {}).get("kind") or "local")
    if kind == "cloud":
        raise fail("这家服务商不走 WebRTC offer（画面由它自己推流）")
    if not runtime.digital.caps(want).get("live"):
        raise fail("这家是离线渲染服务商，没有实时画面可以预览")
    # 传输类型（2026-12 用户：「也增加一个传输类型下拉框，支持 mjpeg 和 webRTC」）。
    # 选成 MJPEG 时画面由 /api/digital-human/stream.mjpg 集中分发，根本没有 PeerConnection 可建。
    # 以前这里按「provider 是不是 live_talking」硬判，加了传输类型之后那条判据就错了：
    # live_talking 也能被选成 MJPEG（引擎带 --output mjpeg 启动），直播数字人也能被选回 WebRTC。
    # 所以统一按**通道**判：只要这家现在走 WebRTC，不管它叫什么名字都能建会话。
    if not runtime.digital.can_offer(want):
        raise fail("这家服务商的传输类型是 MJPEG（画面走 /api/digital-human/stream.mjpg），"
                   "不走 WebRTC offer：要用 PeerConnection 就在「系统设置 › 数字人管理」里把传输类型改成 WebRTC")
    if want != runtime.digital.provider:
        from src.utils.avatar.live_talking import LiveTalking  # noqa: PLC0415

        client = LiveTalking(runtime.cfg, runtime.digital.service(want))
        attach = getattr(client, "attach_registry", None)
        if callable(attach):
            attach(getattr(runtime, "registry", None), want)
        try:
            body = await client.offer({k: v for k, v in payload.items() if k != "provider"})
        except AvatarError as exc:
            raise fail(str(exc))
        # 预览会话也要记下来：「试一句」优先投到这个会话，声音从预览里出
        sid = str(body.get("sessionid") or "").strip()
        if sid and bool(payload.get("preview")):
            runtime.digital.set_preview_session(want, sid, role)
        elif sid:
            # 多通道（2026-12 用户：「能通过多个数字人通道播放」）：这一路是上播窗口连的，
            # 记到它自己的槽上，播报时也往这一路投音频（各自动嘴）。
            runtime.digital.set_channel_session(want, sid)
        return {"ok": True, **{k: v for k, v in body.items() if k in ("sdp", "type", "sessionid")}}
    try:
        body = await runtime.digital.client.offer({k: v for k, v in payload.items() if k != "provider"})
    except AvatarError as exc:
        raise fail(str(exc))
    # offer 成功 = 新会话已建立：顺手清掉上一次的「没有这个会话」错误，
    # 否则界面会一直挂着旧错误，明明已经连上还显示连不上。
    sid = str(body.get("sessionid") or "").strip()
    # 预览 iframe 只借 LiveTalking 看画面，不能把主窗口的播报会话顶掉
    if sid and not bool(payload.get("preview")):
        runtime.digital.set_session(sid)
    elif sid:
        # 记下预览会话：「试一句」投到这里，声音从预览 iframe 出，不用开绿幕窗口。
        # 如果当前还没有绿幕窗口的会话，预览这条就是唯一能出声的会话——直接当主会话用，
        # 否则 LiveTalking 会回「没有这个会话」（2026-11-29 用户现场）。
        runtime.digital.set_preview_session(want, sid, role)
        if want == runtime.digital.provider and not runtime.digital.session:
            runtime.digital.set_session(sid)
    return {"ok": True, **{k: v for k, v in body.items() if k in ("sdp", "type", "sessionid")}}


# ── 数字人画面（MJPEG，2026-12-12 方案 B）─────────────────────────────────
# 所有页面（绿幕窗口 / 数字人管理预览 / 画布取景框）都只拉这一条：一个请求、一份字节流，
# 不再各自建 PeerConnection。会话（sessionid）由本进程持有，/humanaudio 直接用它。
_STREAMS: dict[str, MjpegStream] = {}


def _mjpeg_stream(provider: str = "") -> MjpegStream:
    """一家一条：livestream_avatar 与 live_talking 可以同时在线，各要各的画面会话。"""
    name = str(provider or "").strip().lower() or str(runtime.digital.provider or "").strip().lower()
    stream = _STREAMS.get(name)
    if stream is None:
        stream = MjpegStream(runtime.cfg, runtime.digital, name)
        _STREAMS[name] = stream
    return stream


@router.get("/digital-human/stream.mjpg")
async def digital_human_stream_mjpg(profile: str = Query("main"),
                                    provider: str = Query("")) -> StreamingResponse:
    """数字人画面（multipart/x-mixed-replace）：<img src> 原生就能放，不需要 WebRTC。

    profile=main（上播窗口）| preview（管理页预览 / 画布取景框，引擎那边编得更省）。
    """
    import httpx

    profile = (profile or "main").strip().lower()
    if profile not in ("main", "preview"):
        profile = "main"
    name = (provider or "").strip().lower() or runtime.digital.provider
    if runtime.digital.stream(name) != "mjpeg":
        return fail("这家服务商不是 MJPEG 画面（老 WebRTC 路径），不能用这个接口")
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
    stream = _mjpeg_stream(name)

    async def gen():
        try:
            async for chunk in stream.relay(client, profile):
                yield chunk
        finally:
            await client.aclose()

    return StreamingResponse(
        gen(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )


@router.get("/digital-human/stream.pcm")
async def digital_human_stream_pcm(provider: str = Query("")) -> StreamingResponse:
    """数字人声音（16k/16bit 单声道 PCM 连续流），给绿幕页的 WebAudio 排程播放。

    MJPEG 只有画面没有音轨，声音必须单独走一条——这正是方案 B 与 WebRTC 的差别之一。
    """
    import httpx

    name = (provider or "").strip().lower() or runtime.digital.provider
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
    stream = _mjpeg_stream(name)

    async def gen():
        try:
            async for chunk in stream.relay_pcm(client):
                yield chunk
        finally:
            await client.aclose()

    return StreamingResponse(
        gen(),
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-Audio-Rate": "16000",
            "X-Audio-Format": "s16le-mono",
        },
    )


@router.get("/digital-human/stream/status")
async def digital_human_stream_status(provider: str = Query("")) -> dict[str, Any]:
    """画面流用哪种通道（界面 / 排障用）。

    2026-12-12 现场（绿幕页 400：这家服务商不走 WebRTC offer）：
    以前 mode 是「能不能真开出一条 MJPEG 会话」推出来的——引擎没启动时开不出来，
    于是报成 webrtc，绿幕页就回退去调 /offer，后端又拒绝，控制台一片 400。
    **通道是服务商的属性（stream 字段），不该随引擎此刻在不在而变**：
      · mode=webrtc —— 这家只支持 PeerConnection（老 live_talking / 云端）；
      · mode=mjpeg  —— 这家走集中分发；开不出会话时 online=false，界面显示「未连接」
                       并继续等它起来，不会再去调 /offer。
    """
    name = (provider or "").strip().lower() or str(runtime.digital.provider or "").strip().lower()
    if runtime.digital.stream(name) != "mjpeg":
        return {"ok": True, "provider": name, "stream": "webrtc", "session": "",
                "mode": "webrtc", "online": None, "error": ""}
    stream = _mjpeg_stream(name)
    sid = await stream.open()
    return {"ok": True, "provider": name, "stream": "mjpeg", "session": sid,
            "mode": "mjpeg", "online": bool(sid),
            "error": "" if sid else "引擎没响应（{}）".format(stream.last_error or "检查它是否已启动")}


# ── 数字人画面镜像（P1 单会话 + 镜像，2026-12）────────────────────────────
# WebRTC 模式下只有上播窗口（直播窗口主会话 / 多路格子）调 /offer 连引擎；数字人管理预览、
# 直播间取景框不再自己建会话，改从 /mirror.mjpg 看镜像。谁在上报帧、有没有人在看都记在
# runtime.digital.mirror（PreviewMirror）里，详见 services/preview_mirror.py。
MIRROR_FRAME_MAX = 2 * 1024 * 1024

# 试一句的 wav 登记表（P1 镜像：WebRTC 预览不再自己连会话，没有预览音轨，改由界面本地放这段
# wav；数字人照常动嘴，口型同步）。只留最近几条，过期自动清。
TEST_AUDIO: dict[str, tuple[str, float]] = {}
TEST_AUDIO_TTL = 900.0
TEST_AUDIO_MAX = 8


def _remember_test_audio(wav: str) -> str:
    path = str(wav or "").strip()
    if not path or not Path(path).is_file():
        return ""
    now = time.time()
    for key in [k for k, (_p, ts) in TEST_AUDIO.items() if now - ts > TEST_AUDIO_TTL]:
        TEST_AUDIO.pop(key, None)
    token = secrets.token_hex(12)
    TEST_AUDIO[token] = (path, now)
    while len(TEST_AUDIO) > TEST_AUDIO_MAX:
        oldest = min(TEST_AUDIO, key=lambda k: TEST_AUDIO[k][1])
        TEST_AUDIO.pop(oldest, None)
    return "/api/digital-human/test-audio?token=" + token


@router.get("/digital-human/test-audio")
async def digital_human_test_audio(token: str = Query("")) -> Response:
    """「试一句」合成出来的 wav（界面本地播放用；数字人那边同时照常对口型）。"""
    item = TEST_AUDIO.get(str(token or "").strip())
    if not item:
        raise fail("这段试听音频已经过期，再点一次「说这句」")
    try:
        data = Path(item[0]).read_bytes()
    except OSError:
        raise fail("试听音频文件不在了，再点一次「说这句」")
    return Response(content=data, media_type="audio/wav",
                    headers={"Cache-Control": "no-store"})


@router.post("/digital-human/mirror/frame")
async def digital_human_mirror_frame(request: Request, provider: str = Query(""),
                                     w: int = Query(0), h: int = Query(0)) -> dict[str, Any]:
    """上播窗口上报一帧缩小的 JPEG（raw body），镜像服务只留最新一帧。"""
    body = await request.body()
    if not body:
        raise fail("空画面")
    if len(body) > MIRROR_FRAME_MAX:
        raise fail("画面帧太大")
    name = (provider or "").strip().lower() or str(runtime.digital.provider or "").strip().lower()
    ok = runtime.digital.mirror.put_frame(name, body, w, h)
    if not ok:
        raise fail("不是有效的 JPEG 画面")
    return {"ok": True, "provider": name}


@router.get("/digital-human/mirror.mjpg")
async def digital_human_mirror_mjpg(request: Request, provider: str = Query("")) -> StreamingResponse:
    """镜像流（multipart/x-mixed-replace）：没帧就一直等，有新帧立刻推，静止时约 1.5s 重发。"""
    name = (provider or "").strip().lower() or str(runtime.digital.provider or "").strip().lower()
    mirror = runtime.digital.mirror

    async def gen():
        last_ts = 0.0
        last_sent = 0.0
        while True:
            if await request.is_disconnected():
                break
            frame = mirror.frame(name)
            now = time.time()
            if frame and (frame["ts"] != last_ts or (now - last_sent) >= 1.5):
                data = frame["data"]
                head = ("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                        % len(data)).encode("ascii")
                yield head + data + b"\r\n"
                last_ts = frame["ts"]
                last_sent = now
            await asyncio.sleep(0.1)

    return StreamingResponse(
        gen(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )


@router.get("/digital-human/mirror/status")
async def digital_human_mirror_status(provider: str = Query("")) -> dict[str, Any]:
    """镜像有没有画面 / 谁在看（预览页和检测流程靠它判断 hub 连上了没）。"""
    name = (provider or "").strip().lower() or str(runtime.digital.provider or "").strip().lower()
    info = runtime.digital.mirror.status(name)
    info["enabled"] = runtime.digital.enabled
    info["current"] = runtime.digital.provider
    info["stream"] = runtime.digital.stream(name)
    return info


@router.post("/digital-human/mirror/watch")
async def digital_human_mirror_watch(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """预览页登记/续约/释放一个镜像观看者。

    顺便当作「数字人管理正在看哪家」的请求：看别家时隐藏直播窗口会连到这一家，
    页面关掉（release 或心跳停止 12 秒后）自动撤回。
    """
    name = str(payload.get("provider") or "").strip().lower() or str(runtime.digital.provider or "").strip().lower()
    wid = str(payload.get("id") or "").strip()
    release = bool(payload.get("release"))
    alive = runtime.digital.mirror.watch(name, wid, release)
    if release:
        runtime.digital.release_preview_provider(name)
    elif name:
        # 哪怕是「当前服务商」也要登记：这样从别家切回当前家时，预览请求立刻撤回、
        # 隐藏直播窗口不必再等宽限期才切回来。
        runtime.digital.set_preview_provider(name)
    try:
        runtime.digital._publish()
    except Exception:
        pass
    return {"ok": True, "provider": name, "watching": alive,
            "watchers": runtime.digital.mirror.watchers(name),
            "previewProvider": runtime.digital.preview_provider}


@router.get("/digital-human/rtc")
async def digital_human_rtc() -> dict[str, Any]:
    """云端服务商的观看端入会凭证：绿幕窗口拿它进 RTC 频道。

    本机 LiveTalking 走 WebRTC offer（/digital-human/offer），这里返回空 rtc。
    """
    return {"ok": True, "provider": runtime.digital.provider, "rtc": runtime.digital.rtc}


@router.post("/digital-human/interrupt")
async def digital_human_interrupt() -> dict[str, Any]:
    await runtime.digital.interrupt()
    return {"ok": True, "status": await runtime.digital.status()}


@router.post("/digital-human/test")
async def digital_human_test(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """试一句：合成一段话直接投给数字人（不排队、不记账）。

    body 可带 provider 指定试哪一家（界面右栏选中的那家，可能还没启用）；
    不带就是当前启用的那家，跟老行为一致。
    """
    text = str(payload.get("text") or "").strip() or TEST_TEXT
    provider = str(payload.get("provider") or "").strip()
    try:
        result = await runtime.digital.test_speak(text, provider)
    except (AvatarError, TTSError) as exc:
        raise fail(str(exc))
    out = {"ok": True, **result}
    # 镜像预览没有 WebRTC 音轨可听：把这段 wav 登记成可下载地址，界面本地放（MJPEG 照旧走 PCM）。
    url = _remember_test_audio(str(result.get("wav") or ""))
    if url:
        out["audioUrl"] = url
    return out


# ── 预合成缓存 ──
@router.get("/digital-human/preset/texts")
async def digital_human_preset_texts() -> dict[str, Any]:
    """能预合成哪些句子：话术模板 + 话术轮播 + 实时话术 + 关键词回复。

    带变量的（{用户名}/{当前时间}…）不进清单——每次渲染都不一样，录了也命不中缓存；
    它们放在 skipped 里只用来提示「N 条带变量的话术不做预合成」。
    """
    plan = runtime.digital.preset_plan()
    items = plan.get("items") or []
    skipped = plan.get("skipped") or []
    return {"ok": True, "items": items, "skipped": len(skipped),
            "skippedTexts": [row["text"] for row in skipped][:20],
            "cacheCount": len(dh.cache_files())}


@router.post("/digital-human/preset")
async def digital_human_preset(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    text = str(payload.get("text") or "").strip()
    if not text:
        raise fail("要预合成的文本是空的")
    try:
        saved = await runtime.digital.build_preset(text)
    except (AvatarError, TTSError) as exc:
        raise fail(str(exc))
    return {"ok": True, **saved, "cache": dh.cache_stats(fresh=True)}


@router.post("/digital-human/preset/batch")
async def digital_human_preset_batch(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """批量预合成：payload 给了 texts 就按它来，没给就把所有固定话术都排上。"""
    texts = payload.get("texts")
    if not isinstance(texts, list) or not texts:
        texts = [row["text"] for row in runtime.digital.preset_texts()]
    result = await runtime.digital.start_batch([str(t) for t in texts])
    if not result.get("ok"):
        raise fail(str(result.get("error") or "启动失败"))
    return {"ok": True, **result}


@router.post("/digital-human/preset/stop")
async def digital_human_preset_stop() -> dict[str, Any]:
    stopped = runtime.digital.cancel_batch()
    return {"ok": True, "stopped": stopped}


def _cache_readiness() -> dict[str, Any]:
    """视频缓存为空时，界面要告诉主播「卡在哪一步」，而不是只写一句「没有记录」。

    2026-12 起默认「本地录制」：绿幕窗口把数字人画面录成 WebM，客户端拿原 wav 混音、
    按开口时刻裁掉片头待机——不再依赖服务商的 /record（云端 Vidu 根本没有录像接口）。
    所以现在的门槛是：启用了数字人 → 找得到 ffmpeg → 绿幕画面窗口连着（录制靠它出画面）
    → 开了「录制数字人视频缓存」（digital_human.auto_cache）或手动跑过预合成。

    record_source = provider 时才看「录制目录 / 能不能取回录像」（老路）。
    """
    conf = getattr(runtime.cfg, "digital_human", None)
    recorder = getattr(runtime.digital, "recorder", None)
    source = str(getattr(recorder, "source", "provider") or "provider")
    local_ready = bool(getattr(recorder, "available", lambda: False)())
    record_dir = str(getattr(conf, "record_dir", "") or "").strip()
    resolved = dh.record_dir_path(conf)   # 没填就落回 data/cache/video
    return {
        "enabled": bool(getattr(conf, "enabled", False)),
        "record_source": source,
        "local_ready": local_ready,
        "record_dir": str(resolved or record_dir or ""),
        "record_dir_custom": bool(record_dir),
        "record_dir_ok": resolved is not None,
        "auto_cache": bool(getattr(conf, "auto_cache", True)),
        "preset_enabled": bool(getattr(conf, "preset_enabled", True)),
        "provider": str(getattr(runtime.digital, "provider", "") or ""),
        "session": str(getattr(runtime.digital, "session", "") or ""),
    }


@router.post("/digital-human/record/ack")
async def digital_human_record_ack(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """绿幕窗口回报本地录制「起来了 / 起不来」。

    预合成拿到 token 后会等这条 ACK（3 秒）：窗口没开、页面不支持 MediaRecorder、
    数字人画面还没连上，都要立刻报出来，而不是等十几秒再说「没录像」。
    """
    token = str(payload.get("token") or "").strip()
    if not token:
        raise fail("缺少录制 token")
    runtime.digital.recorder.ack(
        token, bool(payload.get("ok")), str(payload.get("error") or ""))
    return {"ok": True}


@router.post("/digital-human/record/upload")
async def digital_human_record_upload(request: Request, token: str = Query("")) -> dict[str, Any]:
    """绿幕窗口把录好的 WebM 传回来：本地录制缓存的唯一入口。

    后台收尾会把它转成 <wav 名>.mp4（原 wav 混音、裁掉片头待机），所以这里只负责
    收字节 + 唤醒等待者，转码不在这条请求里做（不能卡住窗口的下一次录制）。
    """
    token = str(token or "").strip()
    if not token:
        raise fail("缺少录制 token")
    body = await request.body()
    if not body:
        raise fail("录像内容是空的")
    if len(body) > UPLOAD_MAX:
        raise fail("录像太大（%.1f MB），这一段不做缓存" % (len(body) / 1048576.0))
    if not await runtime.digital.recorder.deliver(token, body):
        raise fail("这段录像已经不需要了（这一句结束 / 被新的录制顶掉）")
    return {"ok": True, "bytes": len(body)}


@router.get("/digital-human/cache")
async def digital_human_cache() -> dict[str, Any]:
    return {"ok": True, "files": dh.cache_files(), "stats": dh.cache_stats(fresh=True),
            "ready": _cache_readiness()}


@router.delete("/digital-human/cache/file")
async def digital_human_cache_file(name: str = "") -> dict[str, Any]:
    if not dh.remove_cache(name):
        raise fail("删除失败：文件不存在或名字不合法")
    return {"ok": True, "files": dh.cache_files(), "stats": dh.cache_stats(fresh=True)}


@router.post("/digital-human/cache/clear")
async def digital_human_cache_clear() -> dict[str, Any]:
    cleared = dh.clear_cache()
    return {"ok": True, "cleared": cleared, "stats": dh.cache_stats(fresh=True)}


routers = [router]