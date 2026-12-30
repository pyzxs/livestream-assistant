# -*- coding: UTF-8 -*-
"""library 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Body, Depends, Query
from loguru import logger

from src.config import KEYWORD_MODES, save_config
from src.app.library.services import library_service as library
from src.core.runtime import runtime

from src.core.errors import fail

router = APIRouter(tags=["app"])


@router.get("/library/{kind}")
async def library_list(kind: str) -> dict[str, Any]:
    try:
        return {"ok": True, "files": library.list_files(kind)}
    except ValueError as exc:
        raise fail(str(exc))


@router.put("/library/{kind}")
async def library_save(kind: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        data = library.save_file(kind, str(payload.get("name") or ""), str(payload.get("text") or ""))
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    return {"ok": True, "file": data, "files": library.list_files(kind)}


@router.delete("/library/{kind}/{name}")
async def library_delete(kind: str, name: str) -> dict[str, Any]:
    try:
        ok = library.delete_file(kind, name)
    except ValueError as exc:
        raise fail(str(exc))
    return {"ok": ok, "files": library.list_files(kind)}


@router.post("/library/{kind}/rename")
async def library_rename(kind: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        data = library.rename_file(kind, str(payload.get("name") or ""), str(payload.get("new_name") or ""))
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    return {"ok": True, "file": data, "files": library.list_files(kind)}


@router.get("/keywords")
async def keywords() -> dict[str, Any]:
    metas = {(str(r.keyword), str(r.mode_key())): r for r in runtime.cfg.keyword_rules}
    items = []
    for item in library.list_files("keyword"):
        keyword, mode = library.parse_keyword_name(item["name"])
        meta = metas.get((str(keyword), str(mode)))
        items.append({"keyword": keyword, "mode": mode, "name": item["name"],
                      "text": item["text"], "lines": item["lines"], "count": item["count"],
                      "audio": item.get("audio", ""), "updated": item["updated"],
                      "action_type": str(getattr(meta, "action_type", "") or "") if meta else "",
                      "video_frame": str(getattr(meta, "video_frame", "") or "") if meta else "",
                      "video_trans": str(getattr(meta, "video_trans", "none") or "none") if meta else "none",
                      "cont_video_frame": str(getattr(meta, "cont_video_frame", "") or "") if meta else "",
                      "cont_video_trans": str(getattr(meta, "cont_video_trans", "none") or "none") if meta else "none"})
    return {"ok": True, "rules": items, "modes": KEYWORD_MODES}



def _payload_text(payload: dict[str, Any]) -> str:
    """回复内容：text 字符串优先，其次 replies / lines 数组按行拼接。"""
    text = payload.get("text")
    if isinstance(text, str) and text.strip():
        return text
    for key in ("replies", "lines"):
        items = payload.get(key)
        if isinstance(items, (list, tuple)):
            rows = [str(row).strip() for row in items if str(row).strip()]
            if rows:
                return "\n".join(rows)
    return text if isinstance(text, str) else ""


# 只存在配置里（关键词库只有「文本 + 一个素材」两列）的那几项：重载时按 (关键词,模式) 原样接回来。
# 漏掉任何一项的后果都是「用户配好的东西被一次编辑冲掉」——2026-12 连续动作就是这么丢的
# （配了「连续动作 = 视频 baba.mp4」，随便点一下编辑保存，整列就变回「未设置」）。
_KEYWORD_CONFIG_ONLY = (
    "action_type", "cont_type", "cont_text", "cont_media",
    # 视频动作的显示方式 / 入场转场（2026-12-26）：也只在配置里，重载 / 改名时一起接回来
    "video_frame", "video_trans", "cont_video_frame", "cont_video_trans",
)


def _reload_keyword_rules(
    save: bool = True,
    aliases: dict[tuple[str, str], tuple[str, str]] | None = None,
) -> None:
    """关键词库是真源，重载时按 (关键词,模式) 把只存在配置里的那几项接回来。

    **必须顺手落盘**：冷却 / 开关 / 连续动作只存在 cfg.keyword_rules 里。删除或改名后
    只改内存不写库的话，重启后旧覆盖项还在；主播再建一个同名关键词，旧冷却和连续动作
    会「复活」（2026-12-12 复审 B1）。这里整份由库重建，正好把幽灵项一起清掉。

    aliases 用于改名：{(新关键词, 新模式): (旧关键词, 旧模式)}，让新名字继承旧名字的
    冷却 / 连续动作（否则改个名字这两项就悄悄回默认值）。
    """
    old = {(str(r.keyword), str(r.mode_key())): r for r in runtime.cfg.keyword_rules}
    rules = library.keyword_rules()
    for rule in rules:
        key = (str(rule.keyword), str(rule.mode_key()))
        # 冷却时间只存在配置里：新建 KeywordRule 自带默认 5 秒，不能拿 "有值" 当 "用户设过"
        src = old.get(key)
        if src is None and aliases:
            src = old.get(aliases.get(key, ("", "")))
        if src is None:
            continue
        rule.cooldown = float(getattr(src, "cooldown", 0) or 0)
        rule.enabled = bool(getattr(src, "enabled", True))
        for attr in _KEYWORD_CONFIG_ONLY:
            setattr(rule, attr, str(getattr(src, attr, "") or ""))
    runtime.cfg.keyword_rules = rules
    if save:
        try:
            save_config(runtime.cfg)
        except Exception as exc:  # noqa: BLE001 - 关键词本身已改成功，配置落盘失败只记日志
            logger.warning("关键词规则落盘失败：{}", exc)


@router.put("/keywords")
async def keyword_save(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    keyword = str(payload.get("keyword") or "").strip()
    mode = str(payload.get("mode") or "contains")
    text = _payload_text(payload)
    audio = str(payload.get("audio") or "").strip()
    action_type = str(payload.get("action_type") or "").strip().lower()
    if action_type not in ("", "text", "audio", "video", "ai"):
        action_type = ""
    # 编辑时改了关键词 / 匹配模式：带上旧的那对。PUT 是按 (keyword, mode) upsert 的，
    # 不带旧的就是「另存一条」，用户编辑完会看到列表里多出一条（旧条目还在）。
    old_keyword = str(payload.get("old_keyword") or "").strip()
    old_mode = str(payload.get("old_mode") or "").strip() or mode
    renaming = bool(old_keyword and (old_keyword != keyword or old_mode != mode))
    # AI 即兴动作允许文本留空：没有参考话术就纯靠 AI 现写（列表为空也不算错）
    if not str(text or "").strip() and not audio and action_type != "ai":
        raise fail("回复文本和回复音频至少填一个")
    if renaming:
        try:
            library.rename_keyword(old_keyword, old_mode, keyword, mode)
        except FileExistsError:
            raise fail(f"关键词「{keyword}」已经存在，换个关键词或先删掉那条")
        except FileNotFoundError:
            pass   # 旧那条已经被删（别的窗口 / 手工删了 txt）：按新增写，不报错
        except (ValueError, OSError) as exc:
            raise fail(str(exc))
    try:
        data = library.save_keyword(keyword, text, mode, audio=audio)
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    # 改名时让新名字继承旧名字的冷却 / 连续动作（aliases 只在改名这一支传）
    aliases = {(keyword, mode): (old_keyword, old_mode)} if renaming else None
    # 先只重建内存（不落盘），等动作类型也写进去后统一保存一次，避免同一请求落两次盘
    _reload_keyword_rules(save=False, aliases=aliases)
    # 动作类型（text|audio|video|ai）也只在配置里：接口带上了就同步写入
    if "action_type" in payload:
        for rule in runtime.cfg.keyword_rules:
            if (str(rule.keyword), str(rule.mode_key())) == (keyword, mode):
                rule.action_type = action_type
    try:
        save_config(runtime.cfg)
    except Exception as exc:  # noqa: BLE001 - 关键词已保存，落盘失败只记日志
        logger.warning("关键词规则落盘失败：{}", exc)
    return {"ok": True, "file": data}


@router.delete("/keywords")
async def keyword_delete(
    keyword: str = Query(""),
    mode: str = Query(""),
    payload: dict[str, Any] = Body(default={}),
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    name = keyword or str(body.get("keyword") or "")
    kind = mode or str(body.get("mode") or "contains")
    try:
        ok = library.delete_keyword(name, kind)
    except ValueError as exc:
        raise fail(str(exc))
    _reload_keyword_rules()
    return {"ok": ok}

# ── 关键词规则包导入 / 导出（换机、分享规则包） ──
@router.get("/keywords/export")
async def keyword_export() -> dict[str, Any]:
    """整包导出：库里的规则 + 只存在于配置里的冷却时间和连续动作（cont_*），合成一个 JSON。"""
    pack = library.export_keywords()
    meta = {(str(r.keyword), str(r.mode_key())): r for r in runtime.cfg.keyword_rules}
    for rule in pack["rules"]:
        src = meta.get((str(rule["keyword"]), str(rule["mode"])))
        rule["cooldown"] = float(getattr(src, "cooldown", 0) or 0) if src else 0.0
        # 连续动作也在配置里：不带上的话「导出 → 换台机器导入」就只剩普通动作
        for attr in _KEYWORD_CONFIG_ONLY:
            rule[attr] = str(getattr(src, attr, "") or "") if src else ""
    return {"ok": True, **pack}


@router.post("/keywords/import")
async def keyword_import(payload: Any = Body(...)) -> dict[str, Any]:
    """导入规则包：合并进库，冷却时间同时写回配置。"""
    body = payload if isinstance(payload, dict) else {}
    rules = body.get("rules") if isinstance(body.get("rules"), list) else payload
    try:
        stats = library.import_keywords(rules, overwrite=bool(body.get("overwrite", True)))
    except (ValueError, OSError) as exc:
        raise fail(str(exc))
    _reload_keyword_rules(save=False)
    extra: dict[tuple[str, str], dict[str, Any]] = {}
    if isinstance(rules, list):
        for item in rules:
            if isinstance(item, dict):
                extra[(str(item.get("keyword") or ""), str(item.get("mode") or "contains"))] = item
    for rule in runtime.cfg.keyword_rules:
        key = (str(rule.keyword), str(rule.mode_key()))
        item = extra.get(key)
        if not item:
            continue
        raw_cooldown = item.get("cooldown")
        if raw_cooldown is not None:
            try:
                rule.cooldown = max(0.0, float(raw_cooldown))
            except (TypeError, ValueError):
                pass
        # 连续动作跟着规则包一起回来（导出时写在 cont_type / cont_text / cont_media）
        for attr in _KEYWORD_CONFIG_ONLY:
            if attr in item:
                setattr(rule, attr, str(item.get(attr) or ""))
    # 无论有没有冷却要写回，都落一次盘：_reload_keyword_rules 刚把库外的幽灵覆盖项清掉，
    # 不写库的话重启又会回来（B1）。
    try:
        save_config(runtime.cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("关键词导入后配置落盘失败：{}", exc)
    return {"ok": True, **stats}



routers = [router]