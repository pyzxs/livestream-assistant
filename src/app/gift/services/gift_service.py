# -*- coding: UTF-8 -*-
"""礼物清单 / 礼物字典的读取（真源在 SQLite 的 gift_catalog 与 events），
外加礼物管理「合成」按钮用的预合成（动作 + 后续动作）。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import DATA_DIR
from src.core import db

# 后续动作四档：文本 / 音频 / 视频 / AI 即兴（场景是「切画面」，没有「后面接着播」这回事）
FOLLOW_TYPES = ("text", "audio", "video", "ai")


def stats(days: int = 7, limit: int = 100) -> list[dict[str, Any]]:
    """最近 N 天收到的礼物，按总数量排序。"""
    return db.gift_stats(days, limit)


def catalog(limit: int = 200) -> list[dict[str, Any]]:
    """学到的「礼物 id ↔ 名称」字典。"""
    return db.gift_catalog(limit)


def follow_action(rule: Any) -> tuple[str, str, str] | None:
    """规则配的「后续动作」：(类型, 文本, 素材)；没配 / 配得不全返回 None（行为同老配置）。

    TaskEngine._gift_follow 直接转调这里，礼物管理的「合成」按钮也用它 —— 只有一份判定。
    """
    kind = str(getattr(rule, "follow_type", "") or "").strip().lower()
    if kind not in FOLLOW_TYPES:
        return None
    text = str(getattr(rule, "follow_text", "") or "")
    media = str(getattr(rule, "follow_media", "") or "").strip()
    if kind == "text" and not text.strip():
        return None
    if kind in ("audio", "video") and not media:
        return None
    # ai：text 是给模型的提示词/参考话术，可以留空（留空按礼物上下文生成）
    return kind, text, media


def _media(rel: Any) -> Path | None:
    """素材路径：只允许 data 目录下的真实文件（和 TaskEngine._gift_media 同一口径）。"""
    raw = str(rel or "").strip()
    if not raw:
        return None
    root = DATA_DIR.resolve()
    try:
        target = (root / raw).resolve()
    except OSError:
        return None
    if target == root or root not in target.parents or not target.is_file():
        return None
    return target


def prepare(rule: Any) -> tuple[list[dict[str, Any]], str]:
    """把这条映射最可能播的「动作 + 后续动作」提前合成好（礼物管理操作列的「合成」按钮）。

    只合成真会走合成的组合（动作或连续动作与后续动作**同类型**）：
    - 动作 + 后续动作（收到 1 个礼物 / 没配连续动作时播这个）；
    - 连续动作 + 后续动作（连击时播这个；素材和动作一样就不重复合）。
    连击具体几下要等真收到礼物才知道，所以这里只拼「各一段」的那两份，
    真正 xN 时只需要再走一次字节级拼接（规范化结果已经缓存）。

    返回 (items, message)；配得不对（没后续动作 / 类型不同 / 文本 / 素材丢了）抛 ValueError，
    由接口层转成 400 + 给人看的中文原因。
    """
    from src.utils.media.compose import compose_media

    follow = follow_action(rule)
    if follow is None:
        raise ValueError("这条映射还没配好后续动作：先在「后续动作」里配文本 / 音频 / 视频，再点合成")
    fkind, _ftext, fmedia = follow
    if fkind == "text":
        raise ValueError("后续动作是文本，不需要合成（播的时候直接拼成一句话）")
    if fkind == "ai":
        raise ValueError("后续动作是 AI 即兴，不需要合成（播的时候现生成一句）")

    base_kind = str(getattr(rule, "action_type", "text") or "text").strip().lower()
    cont_kind = str(getattr(rule, "cont_type", "") or "").strip().lower()
    base_media = str(getattr(rule, "media", "") or "")
    cont_media = str(getattr(rule, "cont_media", "") or "")

    plans: list[tuple[str, str]] = []
    if base_kind == fkind:
        plans.append(("动作 + 后续动作", base_media))
    if cont_kind == fkind and cont_media and cont_media != base_media:
        plans.append(("连续动作 + 后续动作", cont_media))
    if not plans:
        raise ValueError("动作 / 连续动作和后续动作的类型不一样，播放时会分两段放，不需要合成")

    items: list[dict[str, Any]] = []
    for label, base_rel in plans:
        base = _media(base_rel)
        after = _media(fmedia)
        if base is None:
            raise ValueError("动作素材不存在：" + (base_rel or "（没选素材）"))
        if after is None:
            raise ValueError("后续动作素材不存在：" + (fmedia or "（没选素材）"))
        started = time.perf_counter()
        path = compose_media(fkind, [base, after])
        seconds = time.perf_counter() - started
        if path is None:
            raise ValueError("合成失败（素材损坏或 ffmpeg 不可用），详情见日志")
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        items.append({"label": label, "path": str(path),
                      "seconds": round(seconds, 2), "size": size})
        logger.info("礼物预合成 {}（{}）：{} 秒，{:.1f} MB",
                    str(getattr(rule, "name", "") or ""), label, round(seconds, 2),
                    size / 1048576)
    message = "已预合成：" + "、".join(
        "%s（%.1f 秒）" % (item["label"], item["seconds"]) for item in items)
    return items, message
