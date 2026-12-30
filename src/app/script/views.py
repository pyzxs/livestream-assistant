# -*- coding: UTF-8 -*-
"""script 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path
from typing import Any
from fastapi import APIRouter, Body, Depends
from loguru import logger
from src.config import SCRIPT_DIR, save_config
from src.core import db
from src.core.utils import audio_stem
from src.core.events import Outbound, bus
from src.core.runtime import runtime

from src.core.errors import fail
from src.app.script.services.script_loop import POOL_AUDIO_PREFIX, _pool_audio_path

router = APIRouter(tags=["app"])

# 「话术音频素材」和话术文件绑在一起：data/直播话术/<话术文件名>.txt + data/直播话术/<话术文件名>/
# 前者是文本，后者是这个话术的音频（合成出来的、自己上传的都进这里）。
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg"}


def script_audio_dir(name: str) -> Path:
    """话术文件名 → 它的音频素材目录（data/直播话术/<文件名>/）。只取末段，挡住 ../ 越权。"""
    stem = Path(str(name or "")).name.strip()
    base = SCRIPT_DIR.resolve()
    target = (base / stem).resolve()
    if not stem or (target != base and base not in target.parents):
        raise ValueError("非法的话术文件名")
    return target


def _save_audio(wav: Any, folder: Path | None, text: str,
                errors: list[str] | None = None, name: str | None = None) -> bool:
    """把 TTS 缓存里的 wav 复制进话术的素材目录，变成可试听、可替换的素材文件。

    文件名取句子本身（和 /audio/clone 同一套规则）：同一句重新合成就是覆盖，
    不会攒出一堆 (2)(3) 后缀；换成自己录的音，直接把同名文件传上来即可。

    没存成时必须说明原因（写进 errors 让界面显示）：勾了「存进素材」却一条都没出现，
    界面上原来只说「合成成功」，用户只能猜是没生效还是功能坏了。
    """
    def note(reason: str) -> bool:
        if errors is not None and len(errors) < 5:
            errors.append(reason)
        return False

    if folder is None:
        return note("这次合成没带话术文件名，音频不知道该存进哪份话术")
    src = Path(str(wav or ""))
    if not src.is_file():
        logger.warning("保存话术素材失败 {}：TTS 缓存文件不存在（{}）", str(text)[:16], src)
        return note("合成音频的缓存文件不存在，没能复制成素材")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stem = Path(str(name or "")).name.strip()
        if stem.lower().endswith(".wav"):
            stem = stem[:-4]
        shutil.copyfile(src, folder / ((stem or audio_stem(text)) + ".wav"))
    except OSError as exc:  # 磁盘满 / 文件被占用：合成结果还在缓存里，不该整批失败
        logger.warning("保存话术素材失败 {}：{}", str(text)[:16], exc)
        return note("保存素材失败：%s" % exc)
    return True


def _audio_counts() -> dict[str, Any]:
    """每个话术文件目录下有几个音频素材；根目录里散着的算「未归档」。"""
    counts: dict[str, int] = {}
    loose = 0
    base = SCRIPT_DIR
    if not base.exists():
        return {"counts": counts, "loose": loose}
    for path in base.iterdir():
        if path.is_dir():
            counts[path.name] = sum(1 for p in path.iterdir()
                                    if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
        elif path.is_file() and path.suffix.lower() in AUDIO_EXTS:
            loose += 1
    return {"counts": counts, "loose": loose}


@router.get("/script/assets")
async def script_assets() -> dict[str, Any]:
    """每份话术文件已经有多少条音频素材（界面在文件表里显示，点进去就是那个素材目录）。"""
    data = _audio_counts()
    return {"ok": True, "counts": data["counts"], "loose": data["loose"],
            "root": "直播话术", "exts": sorted(AUDIO_EXTS)}


@router.post("/script/start")
async def script_start(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """开始话术轮播。

    可选 body {"source": "auto"|"items"|"library"|"pool"} 指定取材来源；不传 /
    传 auto 时按「轮播池优先」解析（池子里有内容就是 pool，池子空着才回落到老的
    话术条目 → 话术库）。界面上只有轮播池可编辑，所以 auto 不会再被「话术条目」抢走。

    选中的来源会顺手写进配置（realtime_script.source）：开播自动轮播 / 暂停→继续
    下次就按它起轮播。不记的话来源只活在内存里，客户端一重启又回 auto——
    用户在轮播池里写好的话术永远播不到（2026-12 用户反馈）。
    """
    body = payload if isinstance(payload, dict) else {}
    try:
        applied = runtime.script.set_source(str(body.get("source") or "auto"))
        if str(getattr(runtime.cfg.realtime_script, "source", "") or "") != applied:
            runtime.cfg.realtime_script.source = applied
            save_config(runtime.cfg)
        return {"ok": True, "status": await runtime.start_script()}
    except Exception as exc:
        raise fail(str(exc))


@router.post("/script/stop")
async def script_stop() -> dict[str, Any]:
    return {"ok": True, "status": await runtime.stop_script()}


@router.post("/script/play")
async def script_play(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """单条话术立即入队播报。"""
    text = str(payload.get("text") or "").strip()
    if not text:
        raise fail("话术内容为空")
    ok = await runtime.broadcaster.enqueue(Outbound(
        category="script", text=text, source="script",
    ), force=True)
    return {"ok": bool(ok), "queued": bool(ok)}


# ── 轮播池每行的音频（TTS 缓存）──
# 轮播池是「换行分隔的纯文本」，没有素材目录，但播报时 Broadcaster 会拿这一句去
# tts.synthesize_wav(text, service, voice)：命中缓存就**直接放音频**，不再请求云端。
# 所以「这一行有没有音频」= 缓存里有没有同一句（同一服务/音色/语速）的 wav ——
# 界面上的小图标和播报时是同一件事，预合成只是提前把缓存写好。
POOL_AUDIO_MAX = 200

# 话术里的 {变量}（{用户名} / {当前时间} / 音画同步变量）**不能预合成**：
# 播报前 render_template() 才把它们换成真实内容（{当前时间} → 20:30），每句都不一样，
# 合成到 tts_cache 里永远命中不了，白烧 TTS 次数。这里只在合成侧用；播报侧照旧替换。
_POOL_VAR = re.compile(r"\{[^{}\r\n]{1,40}\}")


def _pool_has_variable(text: str) -> bool:
    """这句里有没有 {变量}（任何花括号占位符都算：模板变量和音画同步变量同一套写法）。"""
    return bool(_POOL_VAR.search(str(text or "")))


def _pool_texts(payload: dict[str, Any]) -> list[str]:
    """请求体里的轮播池句子：去空、去重、限条数（一次最多 200 条）。"""
    out: list[str] = []
    seen: set[str] = set()
    raw = payload.get("texts")
    if isinstance(raw, list):
        for item in raw:
            text = str(item or "").strip()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
            if len(out) >= POOL_AUDIO_MAX:
                break
    return out


def _pool_jitter() -> bool:
    """开了「音效随机变化」时语速/音量每次都抖，缓存 key 也就每次都不同 ——
    这种情况下预合成基本命中不了，界面要如实说，别让人以为功能坏了。"""
    audio = getattr(getattr(runtime, "cfg", None), "audio", None)
    return bool(getattr(audio, "random_enabled", False))


def _pool_audio_items(texts: list[str]) -> list[dict[str, Any]]:
    tts = getattr(runtime, "tts", None)
    items: list[dict[str, Any]] = []
    for text in texts:
        path: Path | None = None
        if str(text).startswith(POOL_AUDIO_PREFIX):
            path = _pool_audio_path(text)
        elif tts is not None:
            try:
                path = tts.cached_file(text)
            except Exception as exc:  # noqa: BLE001
                logger.warning("检查轮播池音频失败 {}：{}", text[:16], exc)
        items.append({
            "text": text,
            "audio": path is not None,
            "file": path.name if path is not None else "",
            "size": path.stat().st_size if path is not None else 0,
            # 含变量的句子本来就不该有音频：界面据此把图标画成「变量」而不是「待合成」
            "variable": _pool_has_variable(text),
        })
    return items


def _publish_pool_synth(text: str, done: int, total: int, cached: bool = False) -> None:
    """每合完一句就把这一行的最新状态推给界面。

    界面靠这条事件把「文本图标」立刻换成「播放图标」，不用等整批跑完才一起变。
    """
    try:
        item = _pool_audio_items([text])[0]
    except Exception as exc:  # noqa: BLE001
        logger.warning("推送合成进度失败 {}：{}", text[:16], exc)
        return
    bus.publish({
        "type": "pool_synth",
        "text": text,
        "done": done,
        "total": total,
        "cached": bool(cached),
        "item": item,
    })


@router.post("/script/pool/audio")
async def script_pool_audio(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """轮播池每行「播报时会不会直接放音频」。

    返回 items[{text, audio, file, size}]，file 是 data/cache/audio 下的文件名，
    试听直接 POST /audio/play {name: "cache/audio/<file>"}。
    """
    texts = _pool_texts(payload)
    items = _pool_audio_items(texts) if texts else []
    return {"ok": True, "items": items, "total": len(items),
            "ready": sum(1 for item in items if item["audio"]),
            "jitter": _pool_jitter(), "cacheDir": "cache/audio"}


@router.post("/script/pool/synthesize")
async def script_pool_synthesize(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """给轮播池的句子预合成：只写 TTS 缓存，不播放、不建素材目录。

    合成参数用 tts.play_voice()（= 播报队列真正会用的服务/音色），这样播报时缓存
    才对得上 —— 否则会出现「这里显示合成好了，开播又卡着合成一遍」。
    only_missing=false 时连已有音频的句子一起重合成（换了音色想整池换声音时用）。
    """
    texts = _pool_texts(payload)
    if not texts:
        raise fail("没有可合成的话术")
    # 含 {变量} 的句子挑出来不合成（见 _POOL_VAR 的注释），顺手告诉界面跳过了哪几句
    skipped = [text for text in texts if _pool_has_variable(text)]
    targets = [text for text in texts
               if not _pool_has_variable(text)
               and not str(text).startswith(POOL_AUDIO_PREFIX)
               and Path(str(text)).suffix.lower() not in AUDIO_EXTS]
    only_missing = payload.get("only_missing") is not False
    synth = runtime.cfg.script.synthesis
    try:
        batch = max(1, int(payload.get("batch_size") or synth.batch_size or 3))
    except (TypeError, ValueError):
        batch = 3
    try:
        pause = float(payload.get("sleep") if payload.get("sleep") is not None else (synth.sleep_seconds or 1.0))
    except (TypeError, ValueError):
        pause = 1.0
    voice = runtime.tts.play_voice()
    total = len(targets)
    done = 0
    cached = 0
    errors: list[str] = []
    for index, text in enumerate(targets):
        if only_missing and runtime.tts.cached_file(text) is not None:
            cached += 1
            done += 1
            _publish_pool_synth(text, done, total, cached=True)
            continue
        info = await runtime.tts.synthesize_detail(
            text,
            service=voice.get("service") or None,
            voice=voice.get("voice") or None,
        )
        if info.get("ok"):
            done += 1
        elif len(errors) < 5:
            errors.append((text[:12] + '…：' if len(text) > 12 else text + '：')
                          + str(info.get("error") or "TTS 合成失败"))
        _publish_pool_synth(text, done, total)
        if batch and (index + 1) % batch == 0 and index + 1 < total:
            await asyncio.sleep(max(0.0, pause))
    items = _pool_audio_items(texts)
    bus.publish({"type": "pool_synth_done", "total": total, "done": done,
                 "skipped": len(skipped)})
    return {"ok": True, "total": total, "done": done, "cached": cached,
            "failed": total - done, "errors": errors, "items": items,
            "skipped": skipped, "skippedCount": len(skipped),
            "jitter": _pool_jitter()}


def _synth_groups(payload: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """把请求体拆成 [(话术文件名, 文本行), ...]。

    新前端会传 groups（「合成所有话术」按文件分组，才能分别记录合成状态）；
    老调用方只传 texts 时归到一个无名组，行为与以前一致（不写 script_records）。
    """
    groups: list[tuple[str, list[str]]] = []
    raw = payload.get("groups")
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            texts = [str(t).strip() for t in (item.get("texts") or []) if str(t).strip()]
            if texts:
                groups.append((name, texts))
    if not groups:
        texts = [str(t).strip() for t in (payload.get("texts") or []) if str(t).strip()]
        if texts:
            groups.append(("", texts))
    return groups


async def _synth_one(name: str, texts: list[str], batch: int, pause: float,
                     errors: list[str], save_audio: bool = False,
                     audio_name: str | None = None) -> dict[str, Any]:
    """合成一份话术文件的所有行，成功时把服务/音色/条数记进 script_records。

    save_audio=True 时顺手把音频复制进这份话术的素材目录（data/直播话术/<文件名>/），
    于是「话术文件」和它的音频素材是绑在一起的：合成出来的、自己上传的都在同一个文件夹。
    """
    done = 0
    saved = 0
    service = ""
    voice = ""
    wav = ""
    folder: Path | None = None
    if save_audio and name:
        try:
            folder = script_audio_dir(name)
        except ValueError as exc:
            errors.append(str(exc))
    # 含 {变量} 的行同样不合成（播报前 render_template() 才替换，合成出来也命中不了缓存）
    targets = [text for text in texts if not _pool_has_variable(text)]
    skipped = len(texts) - len(targets)
    for index, text in enumerate(targets):
        info = await runtime.tts.synthesize_detail(text)
        if info.get("ok"):
            done += 1
            service = str(info.get("service") or service)
            voice = str(info.get("voice") or voice)
            wav = str(info.get("wav") or wav)
            if _save_audio(info.get("wav"), folder, text, errors, name=audio_name):
                saved += 1
        elif len(errors) < 5:
            errors.append(str(info.get("error") or "TTS 合成失败"))
        if batch and (index + 1) % batch == 0 and index + 1 < len(targets):
            await asyncio.sleep(max(0.0, pause))
    if name and done:
        db.script_record_put(name, service=service, voice=voice, total=len(texts),
                             done=done, wav=wav)
    return {"name": name, "total": len(texts), "done": done,
            "failed": len(targets) - done, "skipped": skipped,
            "service": service, "voice": voice, "saved": saved,
            "dir": f"直播话术/{folder.name}" if folder is not None else ""}


@router.post("/script/synthesize")
async def script_synthesize(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """批量预合成话术（只落缓存，不播放）。

    body 支持两种写法：
    - {"groups": [{"name": "文件A", "texts": [...]}, ...]}：按话术文件分别合成并记录状态，
      「合成所有话术」用这个，界面才能显示每份文件用了哪个服务/音色、成功几条。
    - {"texts": [...]}：老写法，不记到具体文件上。
    save_audio=true 时把合成结果同时存成该话术文件的音频素材。
    """
    groups = _synth_groups(payload)
    if not groups:
        raise fail("没有可合成的话术")
    synth = runtime.cfg.script.synthesis
    try:
        batch = max(1, int(payload.get("batch_size") or synth.batch_size or 3))
    except (TypeError, ValueError):
        batch = 3
    try:
        pause = float(payload.get("sleep") if payload.get("sleep") is not None else (synth.sleep_seconds or 1.0))
    except (TypeError, ValueError):
        pause = 1.0
    save_audio = bool(payload.get("save_audio"))
    audio_name = str(payload.get("audio_name") or "").strip() or None
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for name, texts in groups:
        try:
            results.append(await _synth_one(name, texts, batch, pause, errors,
                                            save_audio=save_audio, audio_name=audio_name))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if len(errors) < 5:
                errors.append(str(exc))
            results.append({"name": name, "total": len(texts), "done": 0,
                            "failed": len(texts), "service": "", "voice": "", "saved": 0,
                            "dir": ""})
    total = sum(item["total"] for item in results)
    done = sum(item["done"] for item in results)
    skipped = sum(int(item.get("skipped") or 0) for item in results)
    saved = sum(int(item.get("saved") or 0) for item in results)
    return {"ok": True, "total": total, "done": done,
            "failed": sum(int(item.get("failed") or 0) for item in results),
            "skipped": skipped, "saved": saved, "errors": errors, "files": results}


@router.get("/script/records")
async def script_records() -> dict[str, Any]:
    """每份话术文件最近一次批量合成的记录（服务/音色/成功条数/时间）。

    只回数据库里有记录的；界面按 name 与 /library/script 的文件列表对齐。
    """
    rows = db.script_record_rows()
    return {"ok": True, "records": rows}


routers = [router]