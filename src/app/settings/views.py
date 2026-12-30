# -*- coding: UTF-8 -*-
"""settings 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import asyncio
from typing import Any
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from src.config import (
    APP_NAME,
    APP_VERSION,
    AUDIO_CATEGORIES,
    BROADCAST_TYPES,
    DEFAULT_FORBIDDEN,
    DEFAULT_ROLE_PROMPT,
    DEFAULT_ROOM_INFO,
    KEYWORD_MODES,
    PLAY_MODES,
    PROVIDERS,
    TEMPLATE_VARS,
    TTS_SERVICES,
    AppConfig,
    _default_services,
    is_custom_service,
)
from src.core.events import EVENT_KINDS
from src.core.runtime import runtime

from src.core.errors import fail

router = APIRouter(tags=["app"])

# 密钥类字段一律打码后再下发：界面只需要知道「已填」，要改就重新输入一遍。
# 前端把打码值原样提交回来时（整份配置防抖保存会带上它），后端换回库里的真实值。
SECRET_FIELDS = ("api_key", "token", "access_token")
SECRET_MASK = "******"

# 本机界面要能看到 / 复制真实密钥：GET|PUT /config?reveal=1 时下发明文。
# 只对 loopback 请求放行——把 server.host 改成 0.0.0.0 用局域网访问时仍然只拿打码值。
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def _scrub_secrets(node: Any) -> Any:
    """把密钥字段替换成打码占位，递归处理 dict / list。"""
    if isinstance(node, dict):
        return {
            key: (SECRET_MASK if key in SECRET_FIELDS and isinstance(value, str) and value else _scrub_secrets(value))
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_scrub_secrets(item) for item in node]
    return node


def _restore_secrets(patch: Any, base: Any) -> Any:
    """占位值换回 base 里的真实值；base 没有就给空串（导出文件换机器导入的路径）。"""
    if isinstance(patch, dict):
        out: dict[str, Any] = {}
        for key, value in patch.items():
            current = base.get(key) if isinstance(base, dict) else None
            if key in SECRET_FIELDS and value == SECRET_MASK:
                out[key] = current if isinstance(current, str) else ""
            else:
                out[key] = _restore_secrets(value, current)
        return out
    if isinstance(patch, list):
        items = base if isinstance(base, list) else []
        return [
            _restore_secrets(item, items[index] if index < len(items) else None)
            for index, item in enumerate(patch)
        ]
    return patch


def _is_loopback(request: Request) -> bool:
    """请求是不是来自本机（127.0.0.1 / ::1 / localhost）。"""
    client = getattr(request, "client", None)
    return (getattr(client, "host", "") or "") in LOOPBACK_HOSTS


def _reveal_secrets(request: Request, reveal: bool) -> bool:
    """只有 loopback 显式要明文时才放行，其余一律打码。"""
    return bool(reveal) and _is_loopback(request)


def _config_body(revealed: bool) -> dict[str, Any]:
    """当前配置：revealed=True 给真实值，否则密钥打码。"""
    raw = runtime.cfg.model_dump(mode="json")
    return raw if revealed else _scrub_secrets(raw)


def _config_error(exc: Exception) -> HTTPException:
    """把 pydantic 的校验错误压成一句人话。"""
    lines: list[str] = []
    errors = getattr(exc, "errors", None)
    if callable(errors):
        for item in errors()[:6]:
            loc = ".".join(str(part) for part in item.get("loc", ()))
            lines.append(f"{loc}：{item.get('msg', '')}")
    detail = "；".join(lines) if lines else str(exc)
    return fail(f"配置校验失败：{detail}")


def _providers_meta() -> dict[str, Any]:
    """左栏平台清单（含预设地址 / 候选模型 / 取密钥链接）。"""
    out: dict[str, Any] = {}
    for key, val in PROVIDERS.items():
        item = {
            "label": val["label"],
            "base_url": val["base_url"],
            "models": list(val["models"]),
            "doc": val.get("doc", ""),
            "retired": val.get("retired", []),
        }
        out[key] = item
    return out


def _custom_tts_services() -> dict[str, dict[str, str]]:
    """界面加的自定义服务商（tts.services 里 custom_xxx 这类键）→ {label, url}。

    它们不在静态 TTS_SERVICES 里，不并进 meta 的话左栏列表和引擎下拉都看不见。
    label 取 extra["name"]（平台名称），没填就叫「自定义服务」。
    """
    services = getattr(getattr(runtime.cfg, "tts", None), "services", None) or {}
    out: dict[str, dict[str, str]] = {}
    for key, conf in services.items():
        name = str(key or "")
        if not is_custom_service(name) or name in TTS_SERVICES:
            continue
        extra = getattr(conf, "extra", None) or {}
        label = str(extra.get("name") or "").strip() or "自定义服务"
        out[name] = {"label": label, "url": str(getattr(conf, "server_url", "") or "")}
    return out


def _tts_service_labels() -> dict[str, str]:
    labels = dict(TTS_SERVICES)
    for key, item in _custom_tts_services().items():
        labels[key] = item["label"]
    return labels


def _tts_service_urls() -> dict[str, str]:
    urls = {
        key: str(getattr(conf, "server_url", "") or getattr(conf, "api_url", "") or "")
        for key, conf in _default_services().items()
    }
    # 自定义服务商的地址就是用户自己填的那个，没有「出厂默认」可言
    for key, item in _custom_tts_services().items():
        urls[key] = item["url"]
    return urls


@router.get("/config")
async def get_config_api(request: Request, reveal: bool = Query(False)) -> dict[str, Any]:
    revealed = _reveal_secrets(request, reveal)
    return {
        "config": _config_body(revealed),
        "meta": {
            "maskedFields": [] if revealed else list(SECRET_FIELDS),
            "revealed": revealed,
            "secretMask": SECRET_MASK,
            "app": APP_NAME,
            "version": APP_VERSION,
            "providers": _providers_meta(),
            # 提示词的出厂默认值：界面「恢复默认」直接用这里，避免前端再抄一份
            "aiPromptDefaults": {
                "role_prompt": DEFAULT_ROLE_PROMPT,
                "room_info": DEFAULT_ROOM_INFO,
                "forbidden_words": DEFAULT_FORBIDDEN,
            },
            "services": _tts_service_labels(),
            # 各引擎出厂的服务地址：配置里没填时，通道列表靠它显示「这条通道实际会连到哪」
            "serviceUrls": _tts_service_urls(),
            "categories": AUDIO_CATEGORIES,
            "broadcastTypes": BROADCAST_TYPES,
            "keywordModes": KEYWORD_MODES,
            "playModes": {str(k): v for k, v in PLAY_MODES.items()},
            "templateVars": TEMPLATE_VARS,
            "eventKinds": list(EVENT_KINDS),
        },
    }


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """局部保存：只覆盖传进来的键，其余保持原值。"""
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _merge_config(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """把请求里的局部配置合到当前配置上：默认深合并，用户自建的表整份替换。"""
    out = _deep_merge(base, patch)
    # tts.services 是「用户自建的表」：界面上「删掉一个自定义服务商」就是把这条从 services 里拿掉，
    # 深合并又会把 base 里那条捞回来 —— 配置里删干净了、重启后它又冒出来
    # （2026-12 用户截图：自定义服务商「测试」的删除按钮点了没反应）。
    tts = patch.get("tts") if isinstance(patch, dict) else None
    if isinstance(tts, dict) and isinstance(tts.get("services"), dict):
        merged_tts = dict(out.get("tts") or {})
        merged_tts["services"] = dict(tts["services"])
        out["tts"] = merged_tts
    # ai.models 是同一类「用户自己建的表」：界面删掉一个自建平台 = 这张表少了那条。
    # 深合并会把 base 里那条又捞回来（2026-12 用户截图：模型设置里自建平台「测试」点右上角
    # 垃圾桶确认后没删掉，行还在、还继续参与选模型）。整份替换，删键才算数。
    ai = patch.get("ai") if isinstance(patch, dict) else None
    if isinstance(ai, dict) and isinstance(ai.get("models"), dict):
        merged_ai = dict(out.get("ai") or {})
        merged_ai["models"] = dict(ai["models"])
        out["ai"] = merged_ai
    return out


@router.put("/config")
async def put_config(request: Request, payload: dict[str, Any] = Body(...),
                     reveal: bool = Query(False), full: bool = Query(False)) -> dict[str, Any]:
    patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    base = runtime.cfg.model_dump(mode="json")
    restored = _restore_secrets(patch, base)
    if full:
        # full=1：界面主保存口（lib/store.js 的 flushSave）发的就是**整份** config。
        # 这种请求按业务域整段替换，不再深合并——深合并会把「界面上刚删掉的那一条」
        # 从库里那一版捞回来，用户 2026-12 连着报：「自建服务商删了又冒出来」「自建模型
        # 平台点删除没反应」「删掉的规则自己回来」。tables 白名单（tts.services /
        # ai.models）当初就是为这个打的补丁，现在整份保存直接按段替换，所有表一起干净。
        # 局部保存（脚本 / 测试 / 只改一个字段的调用方）不带 full，仍走深合并。
        raw = {**base, **restored}
    else:
        raw = _merge_config(base, restored)
    try:
        cfg = AppConfig.model_validate(raw)
    except Exception as exc:
        raise _config_error(exc)
    # 落库 + 刷新 data/config/*.json 全是同步 IO（SQLite 事务 + 十几个文件写），
    # 直接在事件循环里做会把 WS 推流、TTS 合成回调、播放循环全部挡住——界面「停手 700ms 就整份保存」，
    # 这条链一天要跑几百次。扔线程池，事件循环继续转。
    revealed = _reveal_secrets(request, reveal)
    await asyncio.to_thread(runtime.apply_config, cfg)
    # 回包与 GET 对齐：本机 ?reveal=1 时回真实值，否则打码（整份保存后界面不会被 ****** 覆盖）
    return {"ok": True, "config": _config_body(revealed)}


@router.get("/config/export")
async def export_config() -> dict[str, Any]:
    """导出配置 JSON（密钥打码）：换机器请用「备份/还原」的整包备份，那里含密钥。"""
    return {
        "ok": True,
        "version": APP_VERSION,
        "config": _scrub_secrets(runtime.cfg.model_dump(mode="json")),
        "note": "API Key 等密钥已打码，导入时不会覆盖本机已有密钥；需要连密钥一起迁移请用整包备份。",
    }


@router.post("/config/import")
async def import_config(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    base = runtime.cfg.model_dump(mode="json")
    raw = _restore_secrets(patch, base)
    try:
        cfg = AppConfig.model_validate(raw)
    except Exception as exc:
        raise _config_error(exc)
    runtime.apply_config(cfg)
    return {"ok": True}


routers = [router]