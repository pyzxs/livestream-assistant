# -*- coding: UTF-8 -*-
"""ai 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import re
import time
from typing import Any
from fastapi import APIRouter, Body, Depends
from src.app.chat.services import filters as flt
from src.config import PROVIDERS, ModelPoolEntry
from src.core.runtime import runtime

from src.core.errors import fail

router = APIRouter(tags=["app"])


def _model_info() -> dict[str, Any]:
    """当前生效的模型：开了多模型轮询时给出通道条数，以及最近一次实际用的那条。"""
    ai = runtime.cfg.ai
    entries = ai.pool_entries()
    if entries:
        last = getattr(runtime.ai, "last_used", None) or {}
        return {
            "provider": last.get("provider") or entries[0].provider,
            "model": last.get("model") or entries[0].resolved().model,
            "has_key": True,
            "rotation": {
                "enabled": True,
                "count": len(entries),
                "failover": True,
                "names": [e.label() for e in entries],
            },
        }
    conf = ai.resolved()
    return {
        "provider": ai.current_model,
        "model": getattr(conf, "model", "") if conf else "",
        "has_key": bool(getattr(conf, "api_key", "") if conf else False),
        "rotation": {"enabled": False, "count": 0, "failover": False, "names": []},
    }


def _tasks_running() -> bool:
    try:
        return bool(runtime.tasks.stats().get("running"))
    except Exception:  # pragma: no cover - 引擎还没起来时不能因为状态查询报错
        return False


def _last_error() -> dict[str, Any] | None:
    return getattr(runtime.ai, "last_error", None)


@router.get("/ai/status")
async def ai_status() -> dict[str, Any]:
    """当前生效模型 / 是否配了 Key / 最近一次调用失败原因（界面据此提示，而不是静默）。"""
    info = _model_info()
    return {
        "ok": True,
        **info,
        "reply_enabled": bool(runtime.cfg.ai_reply.enabled),
        "running": _tasks_running(),
        "last_error": _last_error(),
    }


@router.post("/ai/filter/check")
async def ai_filter_check(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """过滤规则自检：逐行编译 + 用真后端逻辑试一条弹幕 / 昵称。

    界面「试一句」和「哪行正则写错」都走这里，传的是**界面上的草稿**（可能还没落盘），
    所以接口只读、不改配置。前端自己判断会和 Python 的 \\w / \\W（认中文）对不上，
    「测试说会拦、实际不拦」比没有测试更糟，统一交给后端算。
    """
    kind_raw = str(payload.get("kind") or "").strip()
    kind = kind_raw if kind_raw in ("username", "output") else "content"
    raw = payload.get("rules")
    if raw is None:
        raw = getattr(runtime.cfg.ai_reply, f"{kind}_filter_rules", "")
    raw = str(raw or "")

    errors: list[dict[str, Any]] = []
    for line_no, line in enumerate(raw.splitlines(), 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text.lower().startswith("re:"):
            try:
                re.compile(text[3:].strip())
            except re.error as exc:
                errors.append({"line": line_no, "raw": text, "error": str(exc)})

    sample = str(payload.get("text") or "").strip()
    result = None
    if sample:
        enabled = payload.get("enabled")
        if enabled is None:
            enabled = bool(getattr(runtime.cfg.ai_reply, f"{kind}_filter_enabled", True))
        # 总开关关着时后端实际不会过滤，试一句也得如实回 off。
        if not flt.filters_enabled(runtime.cfg.ai_reply):
            enabled = False
        if not enabled:
            result = {"blocked": False, "reason": "off"}
        else:
            # 和 task_engine._on_chat 一个顺序：先逐条规则，再「只剩表情/数字/符号」兜底。
            hit = flt.matches_any(flt.parse_rules(raw), sample)
            if hit is not None:
                result = {"blocked": True, "reason": "rule", "rule": hit.raw, "kind": hit.kind}
            elif kind == "content" and flt.is_content_free(sample):
                result = {"blocked": True, "reason": "content-free"}
            elif kind == "output":
                result = {"blocked": False, "reason": "pass"}
            else:
                result = {"blocked": False, "reason": "pass"}

    return {"ok": True, "errors": errors, "test": result}


@router.post("/ai/test")
async def ai_test(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """测试连通性。带 entry=<通道 id> 时只测那一条（模型通道表格里的「测试」按钮）。"""
    text = str(payload.get("text") or "你好，请用一句话介绍你自己").strip()
    raw_entry = payload.get("entry")
    entry = None
    model = None
    if isinstance(raw_entry, dict):
        # 弹窗里的「测试连接」直接传表单值，不落盘：
        # 避免临时 entry 存盘/密钥打码导致测试的不是当前选的 provider。
        try:
            entry = ModelPoolEntry.model_validate(raw_entry)
        except Exception as exc:  # noqa: BLE001 - 表单校验失败如实回给界面
            return {"ok": False, "error": f"模型参数不合法：{exc}", "elapsed": 0, **_model_info()}
        model = entry.resolved()
    else:
        entry_id = str(raw_entry or "").strip()
        if entry_id:
            entry = next((e for e in runtime.cfg.ai.pool.entries if e.id == entry_id), None)
            if entry is None:
                return {"ok": False, "error": "找不到这条模型通道（可能已被删除）", "elapsed": 0, **_model_info()}
            model = entry.resolved()

    def _info() -> dict[str, Any]:
        """回包里的模型信息：通道测试就报那条通道，否则报「这次实际用到的」（轮询下会变）。"""
        if entry is None:
            return _model_info()
        conf = entry.resolved()
        return {
            "provider": entry.provider,
            "model": conf.model,
            "has_key": bool(conf.api_key),
            "rotation": _model_info().get("rotation", {}),
        }

    started = time.time()
    try:
        reply = await runtime.ai.test_reply(
            text, model=model,
            provider=entry.provider if entry else None,
            thinking_off=entry.disable_thinking if entry else None,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "elapsed": round(time.time() - started, 2), **_info()}
    return {"ok": True, "reply": reply, "elapsed": round(time.time() - started, 2), **_info()}


@router.post("/ai/models")
async def ai_models(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """拉服务商真实可用的模型列表（界面「获取模型列表」）。

    只读探测：不落盘、不动配置。带 api_key / base_url 时用表单里的值（用户刚改还没保存
    也能测），否则回落到该服务商已保存的配置。
    """
    provider = str(payload.get("provider") or runtime.cfg.ai.current_model or "").strip()
    preset = PROVIDERS.get(provider) or {}
    saved = getattr(runtime.cfg.ai, "models", {}) or {}
    conf = saved.get(provider)
    base_url = str(payload.get("base_url") or getattr(conf, "base_url", "") or preset.get("base_url") or "").strip()
    api_key = str(payload.get("api_key") or getattr(conf, "api_key", "") or "").strip()
    try:
        models = await runtime.ai.list_models(base_url, api_key)
    except Exception as exc:  # noqa: BLE001 - 失败原因原样给界面
        return {"ok": False, "error": str(exc) or "获取失败", "provider": provider,
                "base_url": base_url, "models": [], "count": 0}
    return {"ok": True, "provider": provider, "base_url": base_url,
            "models": models, "count": len(models)}


@router.post("/ai/script")
async def ai_script(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    # 不带 prompt 时用「实时话术」页（音频话术文件）的生成提示词（script.prompt）；老调用方只认
    # realtime_script.prompt，两个都留成兜底，别让请求体缺字段就报 500。
    prompt = str(
        payload.get("prompt")
        or getattr(runtime.cfg.script, "prompt", "")
        or runtime.cfg.realtime_script.prompt
        or ""
    )
    info = _model_info()
    try:
        text = await runtime.ai.generate_script(prompt)
    except Exception as exc:
        raise fail(str(exc), 502)
    if not str(text or "").strip():
        raise fail("模型返回空内容，请检查模型配置或稍后重试", 502)
    return {"ok": True, "text": text, **info}


@router.post("/ai/memory/clear")
async def ai_memory_clear() -> dict[str, Any]:
    """清空 AI 的记忆（最近几轮问答对）。

    「开播准备 › 开新一场」调用：上一场讲 A 品，这一场讲 B 品，记忆不清模型会接着上一场
    的商品往下答（回复里冒出上一场的品名/价格）。
    """
    try:
        cleared = int(runtime.ai.clear_memory())
    except Exception as exc:
        raise fail(str(exc), 502)
    return {"ok": True, "cleared": cleared}


@router.post("/ai/rewrite")
async def ai_rewrite(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    content = str(payload.get("content") or "")
    if not content.strip():
        raise fail("内容为空")
    info = _model_info()
    try:
        text = await runtime.ai.rewrite(content)
    except Exception as exc:
        raise fail(str(exc), 502)
    return {"ok": True, "text": text, **info}


routers = [router]