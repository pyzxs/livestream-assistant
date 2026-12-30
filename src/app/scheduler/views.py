# -*- coding: UTF-8 -*-
"""跨主机全局调度器 HTTP 接口（第四步）。

控制面在主播机：worker 注册 / 心跳 / 能力上报、内容寻址缓存共享、可观测快照。
数据面（TTS 引擎、数字人 worker）按本接口注册后会被 Broadcaster 与 LiveTalking
自动纳入地址/通道池，不需要重启客户端。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import FileResponse

from src.core.cache_share import CacheShareError, MAX_INSTALL_BYTES
from src.core.errors import fail
from src.core.runtime import runtime

router = APIRouter(tags=["app"])


def _store():
    return getattr(runtime, "cache_store", None)


@router.get("/scheduler")
async def scheduler_overview() -> dict[str, Any]:
    """调度器总览：接入的 worker、分阶段延迟直方图、缓存命中、丢弃率。"""
    return runtime.scheduler_status(light=False)


@router.get("/scheduler/workers")
async def scheduler_workers(kind: str = Query("")) -> dict[str, Any]:
    snap = runtime.registry.snapshot()
    wanted = str(kind or "").strip().lower()
    workers = snap.get("workers") or []
    if wanted:
        workers = [w for w in workers if w.get("kind") == wanted]
    return {"ok": True, "count": len(workers), "workers": workers, "lease": snap.get("lease")}


@router.post("/scheduler/workers")
async def scheduler_register(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """注册（或整条覆盖）一个 TTS / 数字人 worker；参数不合法返回可读错误。"""
    try:
        view = runtime.registry.register(
            payload.get("id"),
            payload.get("kind"),
            payload.get("url"),
            capabilities=payload.get("capabilities"),
            load=payload.get("load", 0.0),
            concurrency=payload.get("concurrency", 1),
            lease=payload.get("lease"),
        )
    except ValueError as exc:
        raise fail(str(exc))
    return {"ok": True, "worker": view}


@router.post("/scheduler/workers/heartbeat")
async def scheduler_heartbeat(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """续租约并刷新负载/能力；未注册但带 kind+url 时自动注册。"""
    try:
        view = runtime.registry.heartbeat(
            payload.get("id"),
            load=payload.get("load"),
            capabilities=payload.get("capabilities"),
            url=payload.get("url"),
            kind=payload.get("kind"),
            concurrency=payload.get("concurrency"),
            lease=payload.get("lease"),
        )
    except ValueError as exc:
        raise fail(str(exc))
    if view is None:
        raise fail("这个 worker 还没注册（先 POST /api/scheduler/workers，或心跳时带上 kind 和 url）")
    return {"ok": True, "worker": view}


@router.delete("/scheduler/workers/{worker_id}")
async def scheduler_deregister(worker_id: str) -> dict[str, Any]:
    try:
        removed = runtime.registry.deregister(worker_id)
    except ValueError as exc:
        raise fail(str(exc))
    return {"ok": True, "removed": bool(removed)}


@router.get("/scheduler/cache/manifest")
async def scheduler_cache_manifest(kind: str = Query("")) -> dict[str, Any]:
    """内容寻址缓存清单（audio / video）：远端据此拉取缺少的文件。"""
    store = _store()
    if store is None:
        raise fail("共享缓存未启用")
    try:
        return store.manifest(kind)
    except CacheShareError as exc:
        raise fail(str(exc))


@router.get("/scheduler/cache/file")
async def scheduler_cache_file(kind: str = Query("audio"), name: str = Query("")) -> FileResponse:
    store = _store()
    if store is None:
        raise fail("共享缓存未启用")
    try:
        path = store.get_path(kind, name)
    except CacheShareError as exc:
        raise fail(str(exc))
    if not path.is_file():
        raise fail("缓存文件不存在：%s" % name)
    media = "audio/wav" if path.suffix == ".wav" else ("video/mp4" if path.suffix == ".mp4" else "application/json")
    return FileResponse(str(path), media_type=media, filename=path.name)


@router.post("/scheduler/cache/import")
async def scheduler_cache_import(request: Request, kind: str = Query("audio"),
                                 name: str = Query("")) -> dict[str, Any]:
    """把远端的内容寻址缓存文件推过来；名字必须是 sha1，内容 sha1 必须与名字一致。"""
    store = _store()
    if store is None:
        raise fail("共享缓存未启用")
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > MAX_INSTALL_BYTES:
                raise fail("缓存文件太大（最多 %d MB）" % (MAX_INSTALL_BYTES // (1024 * 1024)))
        except ValueError:
            pass
    data = await request.body()
    try:
        return store.install(kind, name, data)
    except CacheShareError as exc:
        raise fail(str(exc))


routers = [router]