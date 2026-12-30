# -*- coding: UTF-8 -*-
"""tts 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import FileResponse
from src.config import DATA_DIR, VOICE_DIR, save_config
from src.core.events import Outbound
from src.core.runtime import runtime

from src.config import is_custom_service
from src.core.errors import fail
from src.core.uploads import read_upload
from src.utils.tts.base import TTSError
from src.utils.tts.manager import CACHE_DIR

router = APIRouter(tags=["app"])


@router.get("/voices")
async def voices(service: str = Query("")) -> dict[str, Any]:
    return {"ok": True, "service": service or runtime.tts.service(), "voices": await _voice_list(service)}


@router.post("/tts/voice/upload")
async def tts_voice_upload(
    request: Request,
    name: str = Query("", description="上传的 wav 文件名"),
    service: str = Query("", description="服务商 key，目前只支持 siliconflow_tts"),
    text: str = Query("", description="这段录音里说的话（硅基流动必填）"),
    customName: str = Query("", description="音色名，留空取文件名"),
) -> dict[str, Any]:
    """把本机 wav 传到云端换一个复刻音色（目前只有硅基流动有这条路）。

    跟 /audio/upload 的区别：那个只是把文件写进本机「音色目录」，云端引擎根本读不到
    本机文件；这个走服务商的「上传参考音频」接口（POST /uploads/audio/voice），
    成功后把返回的 uri 记进该服务的音色候选（extra.voice_list），刷新音色列表就能选，
    合成时原样当 voice 发回去。
    """
    key = str(service or "").strip() or runtime.tts.service()
    engine_name = runtime.tts.normalize(key) or key
    if engine_name != "siliconflow_tts":
        raise fail("目前只有硅基流动支持把音色传到云端；其它服务商请直接把 wav 放进音色目录")
    # 参考音频不该有几百 MB：给个 64MB 上限，超了立刻拒绝，别整段进内存
    blob = await read_upload(request, 64 * 1024 * 1024, "参考音频")
    if not blob:
        raise fail("没有收到音频数据")
    filename = Path(str(name or "")).name or "voice.wav"
    spoken = str(text or "").strip()
    custom = str(customName or "").strip()
    params = runtime.tts.service_params(engine_name)
    engine = runtime.tts.engine(engine_name)
    upload = getattr(engine, "upload_voice", None)
    if not callable(upload):
        raise fail("当前语音引擎不支持把音色传到云端")
    try:
        info = await upload(params, blob, filename, custom, spoken)
    except TTSError as exc:
        raise fail(str(exc)) from exc
    uri = str(info.get("uri") or "").strip()
    if not uri:
        raise fail("云端没有返回音色 uri，请稍后重试")
    voice_name = str(info.get("name") or custom or Path(filename).stem or "voice")
    conf = runtime.tts.service_conf(engine_name)
    items = [x.strip() for x in str(conf.extra.get("voice_list") or "").replace("，", ",").split(",") if x.strip()]
    if uri not in items:
        items.append(uri)
        conf.extra["voice_list"] = ",".join(items)
        save_config(runtime.cfg)
    return {
        "ok": True,
        "uri": uri,
        "name": voice_name,
        "model": info.get("model"),
        "voices": await _voice_list(engine_name),
    }


@router.post("/tts/preview")
async def tts_preview(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """试听：严格按请求的引擎合成，失败就返回可读错误，不静默换成 Edge。

    默认也会在本机扬声器播一遍（play=1）；关掉后只返回音频地址，
    界面可以用返回的 audioUrl 自己播放 / 下载。
    """
    result = await runtime.tts.preview(
        str(payload.get("text") or "你好，这是音色试听。"),
        service=str(payload.get("service") or "") or None,
        voice=str(payload.get("voice") or "") or None,
        allow_fallback=bool(payload.get("allowFallback")),
        url=str(payload.get("url") or ""),
    )
    if result.get("ok") and result.get("wav") and payload.get("play", True):
        # 出声一律走播报队列（铁律 3）：试听用 play_now 插队播，不会改「播报中/已停止」状态
        item = Outbound(category="test", text=str(payload.get("text") or "音色试听"),
                        source="preview", meta={"wav": str(result["wav"])})
        played = await runtime.broadcaster.play_now(item)
        result["played"] = played
        if not played:
            result["playError"] = "本机扬声器播放失败，详情见「运行日志」"
    return _with_audio(result)


@router.post("/tts/clone")
async def tts_clone(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """阿里语音音色复刻：直接用本机 wav（自动转 Base64 Data URI），不需要公网地址。

    成功后把音色 ID 写回该服务配置（extra.clone_voice_id），界面下次合成会自动用它；
    默认再合成一句试听，避免「看着成功其实念不出声」。
    """
    service = str(payload.get("service") or "aliyun").strip() or "aliyun"
    if service not in ("aliyun", "ali_tts"):
        raise fail("目前只有阿里语音支持在界面里一键复刻音色")
    audio_file = str(payload.get("audioFile") or payload.get("clone_audio_file") or "").strip()
    audio_url = str(payload.get("audioUrl") or payload.get("clone_audio_url") or "").strip()
    if not (audio_file or audio_url):
        raise fail("请先选一条已上传的音色文件（或在服务参数里填参考音频URL）")
    name = str(payload.get("name") or "").strip() or Path(audio_file or audio_url).stem or "voice"
    params = runtime.tts.service_params(service)
    engine = runtime.tts.engine(service)
    clone = getattr(engine, "clone", None)
    if not callable(clone):
        raise fail("当前语音引擎不支持音色复刻，请切换服务为阿里语音")
    try:
        info = await clone(name, params, audio_url=audio_url, audio_file=audio_file)
    except TTSError as exc:
        raise fail(str(exc)) from exc
    voice_id = str(info.get("voice_id") or "")
    if not voice_id:
        raise fail("阿里语音没有返回音色 ID，请检查 API Key 与模型是否属于同一个地域")
    conf = runtime.tts.service_conf(service)
    conf.extra["clone_voice_id"] = voice_id
    conf.clone_name = name
    save_config(runtime.cfg)
    result: dict[str, Any] = {
        "ok": True, "voiceId": voice_id, "name": name, "prefix": info.get("prefix"),
        "source": info.get("source"), "model": info.get("model"),
    }
    if payload.get("preview", True):
        listen = str(payload.get("previewText") or "你好，这是复刻音色试听。").strip()
        heard = await runtime.tts.preview(listen, service=service, voice=voice_id, allow_fallback=False)
        result["preview"] = _with_audio(heard)
    return result


@router.get("/tts/audio")
async def tts_audio(name: str = Query(..., description="试听文件文件名（tts_cache 下的 wav）")) -> FileResponse:
    """把试听产物交给浏览器播放 / 下载（只读缓存目录里的 wav）。"""
    safe = Path(str(name or "")).name
    if not safe or not safe.lower().endswith(".wav"):
        raise fail("只提供 wav 试听文件")
    path = CACHE_DIR / safe
    if not path.is_file():
        raise fail("试听文件不存在（可能刚被「清空 TTS 缓存」删掉了）")
    return FileResponse(str(path), media_type="audio/wav", filename=safe)


@router.post("/tts/cache/clear")
async def tts_cache_clear() -> dict[str, Any]:
    return {"ok": True, "cleared": runtime.tts.clear_cache()}


def _with_audio(result: dict[str, Any]) -> dict[str, Any]:
    """试听结果统一补上浏览器可直接用的音频地址（播放 / 下载都靠它）。"""
    wav = str(result.get("wav") or "")
    if wav:
        name = Path(wav).name
        result["file"] = name
        result["audioUrl"] = f"/api/tts/audio?name={name}"
    return result


# 各服务音色列表认哪些后缀：ChatTTS-ui 0.95+ 的音色是服务端 speaker/*.pt，不是本机 wav
VOICE_FILE_EXTS = {"chattts": (".pt", ".wav")}


def _scan_voice_files(name: str, conf) -> list[dict[str, str]]:
    """扫服务配置里的存放目录，列出可选的音色文件。

    以前只认 `voice_directory` 且只 glob `*.wav`：ChatTTS 的 .pt 音色在服务自己的
    speaker 目录里（界面用「参考音频目录」指过去），于是点「刷新音色列表」永远只看到
    data/音色/chattts 那一个 wav。现在三个存放目录都扫、按服务认后缀、按文件名去重。
    """
    exts = VOICE_FILE_EXTS.get(name, (".wav",))
    dirs: list[Path] = []
    for value in (conf.voice_directory, conf.reference_audio_dir, conf.model_directory):
        text = str(value or "").strip()
        if not text:
            continue
        base = Path(text)
        dirs.append(base if base.is_absolute() else DATA_DIR / base)
    # 兜底目录：没配音色目录时「上传音色」会落在这里，老版本上传的历史文件也还在这里
    dirs.append(VOICE_DIR / name)
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for base in dirs:
        if not base.is_dir():
            continue
        found: list[Path] = []
        for ext in exts:
            found.extend(p for p in base.glob("*" + ext) if p.is_file())
        for path in sorted(found, key=lambda p: p.name):
            if path.name.lower() in seen:
                continue
            seen.add(path.name.lower())
            items.append({"id": path.name, "name": path.stem})
    return items


async def _voice_list(service: str) -> list[dict[str, str]]:
    """该服务可选音色。kokoro 要额外问一次服务端，因为克隆音色只存在 kokoro-uiapi 里。"""
    name = (service or runtime.tts.service()).strip()
    conf = runtime.tts.service_conf(name)
    result: list[dict[str, str]] = []
    if name == "edge_tts":
        try:
            from src.utils.tts.edge import ZH_VOICES
            for key, val in ZH_VOICES.items():
                label = val if isinstance(val, str) else str((val or {}).get("label") or (val or {}).get("name") or key)
                result.append({"id": key, "name": label})
        except Exception:
            pass
    elif name == "aliyun":
        try:
            from src.utils.tts.aliyun import ALIYUN_VOICES
            items = ALIYUN_VOICES.items() if isinstance(ALIYUN_VOICES, dict) else (
                (v.get("id"), v.get("name")) for v in ALIYUN_VOICES)
            for key, val in items:
                result.append({"id": str(key), "name": str(val)})
        except Exception:
            pass
    elif name == "volcengine":
        try:
            from src.utils.tts.volcengine import DOUBAO_VOICES
            for key, val in DOUBAO_VOICES.items():
                result.append({"id": str(key), "name": str(val)})
        except Exception:
            pass
    elif name == "moss_tts":
        for item in (conf.extra or {}).get("builtin_voices", []) or []:
            result.append({"id": str(item), "name": str(item)})
    elif name == "kokoro":
        # 内置音色取静态表 KOKORO_VOICES；克隆音色(z_clone_*，上传 wav 生成的 .pt)只存在
        # 于 kokoro-uiapi 里，由 remote_voice_table() 从 GET /voices 拉回来补进下拉框，
        # 服务没起时静默忽略、退回静态表。
        try:
            from src.utils.tts.kokoro import KOKORO_VOICES
            for key, val in KOKORO_VOICES.items():
                result.append({"id": str(key), "name": str(val)})
        except Exception:
            pass
        try:
            from src.utils.tts.kokoro import remote_voice_table
            known = {str(item.get("id") or "") for item in result}
            extra = await remote_voice_table(runtime.tts.service_params(name))
            for key, val in extra.items():
                if not key or key in known:
                    continue
                result.append({"id": key, "name": str(val)})
                known.add(key)
        except Exception:
            pass
    elif name == "openai_tts":
        # OpenAI 兼容云端：没有内置音色表（各家网关自己定），候选来自服务参数里的
        # 「音色列表」（逗号分隔，如 alloy,nova,shimmer），没填就只剩当前音色一条。
        raw = str((conf.extra or {}).get("voice_list") or "").replace("，", ",")
        for item in raw.split(","):
            key = item.strip()
            if key and all(entry["id"] != key for entry in result):
                result.append({"id": key, "name": key})
    elif name == "siliconflow_tts":
        # 硅基流动：内置 CosyVoice2 的 8 个预置音色（id 是「模型名:音色名」），
        # 再把账号里的复刻音色（GET /audio/voice/list）和服务参数里手填的
        # 「音色列表」并进来；前两项拿不到就只用内置表，不影响合成。
        try:
            from src.utils.tts.siliconflow_tts import SILICONFLOW_VOICES
            for key, val in SILICONFLOW_VOICES.items():
                result.append({"id": str(key), "name": str(val)})
        except Exception:
            pass
        try:
            engine = runtime.tts.engine(name)
            lister = getattr(engine, "remote_voices", None)
            if callable(lister):
                remote = await lister(runtime.tts.service_params(name)) or {}
                for key, val in remote.items():
                    if key and all(entry["id"] != str(key) for entry in result):
                        result.append({"id": str(key), "name": str(val)})
        except Exception:
            pass
        raw = str((conf.extra or {}).get("voice_list") or "").replace("，", ",")
        for item in raw.split(","):
            key = item.strip()
            if key and all(entry["id"] != key for entry in result):
                # 云端复刻音色的 uri 形如 speech:音色名:xxx:xxx，中段是上传时起的名字，
                # 拿它当下拉文案；id 仍要整串（合成时原样发回 voice 字段）。
                parts = key.split(":")
                label = parts[1].strip() if len(parts) > 1 and parts[1].strip() else key
                result.append({"id": key, "name": label})
    elif is_custom_service(name):
        # 自定义服务（含界面加的 custom_xxx）没有内置音色表：候选来自服务参数里的
        # 「音色列表」（逗号分隔），用户照自己接口认识的音色 id 填，填了才有下拉；
        # 没填就只剩当前音色一条。
        raw = str((conf.extra or {}).get("voice_list") or "").replace("，", ",")
        for item in raw.split(","):
            key = item.strip()
            if key and all(entry["id"] != key for entry in result):
                result.append({"id": key, "name": key})
    # 目录里的音色文件（用户上传的 wav）无论引擎有没有内置音色表都要并进来：
    # 以前是「内置表非空就不扫目录」，于是 MOSS 这类自带音色表的服务商，
    # 用户放在「音色目录」里的 wav 永远不会出现在可选音色里（2026-12 主播反馈）。
    for item in _scan_voice_files(name, conf):
        if any(str(entry.get("id") or "") == item["id"] for entry in result):
            continue
        result.append(item)
    for item in conf.voices or []:
        result.append({"id": item.name, "name": item.name})
    if conf.voice and all(item["id"] != conf.voice for item in result):
        result.insert(0, {"id": conf.voice, "name": conf.voice})
    return result


routers = [router]