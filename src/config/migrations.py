# -*- coding: UTF-8 -*-
"""配置迁移：启动阶段一次性升级旧库 / 旧配置。

从 settings.py 抽出的历史数据迁移函数；统一经 settings 里的同名函数延迟调用，
保持原有导入路径不变。
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from loguru import logger

from . import settings as _S
from .endpoints import DEFAULT_PORT, LEGACY_PORTS
from .gift_catalog import DOUYIN_GIFTS
from .models import (
    DEFAULT_CONTENT_FILTER_RULES,
    DEFAULT_GIFT_TEXT,
    DEFAULT_USERNAME_FILTER_RULES,
    LEGACY_SAMPLE_CONTENT_RULES,
    LEGACY_SAMPLE_USERNAME_RULES,
    GiftRule,
    _is_factory_sample_rules,
    default_douyin_gift_rules,
)
from .settings import (
    ASSET_PATH_FIELDS,
    AUDIO_CACHE_DIR,
    DATA_DIR,
    LEGACY_DH_CACHE_DIR,
    LEGACY_TTS_CACHE_DIR,
    LEGACY_VOICE_DIR_NAME,
    VIDEO_CACHE_DIR,
    VOICE_DIR,
    _db,
    _read_db_config,
    _read_legacy_config,
    load_config,
    read_config_files,
    save_config,
)


# 「提速默认值」一次性升级：新默认值 = 40 字上限 / 冷却 2 秒 / 语速 1.2。
# 只改「还停在旧默认值」的字段，主播自己调过的一律不动；meta 标记保证只跑一次，
# 之后就算故意设回旧值也不会被再改。
GIFT_CATALOG_FLAG = "gift_catalog_v1"


def migrate_gift_catalog() -> bool:
    """把抖音 116 个礼物一次性填进 cfg.gift_rules（只跑一次）。

    按 (source, 礼物名) 去重：用户已经配过的礼物不覆盖；只补缺的。
    跑完写 meta 标记，之后用户删光了也不会再自动补。
    """
    store = _db()
    try:
        if store.meta_get(GIFT_CATALOG_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover - 读不到标记就当没迁过
        logger.debug(f"读取礼物映射迁移标记失败：{exc}")

    cfg = _S._state if _S._state is not None else load_config()
    existing: set[tuple[str, str]] = set()
    generic: set[str] = set()
    for rule in cfg.gift_rules or []:
        name = str(getattr(rule, "name", "") or "").strip().lower()
        source = str(getattr(rule, "source", "") or "").strip().lower()
        if not name:
            continue
        if source:
            existing.add((source, name))
        else:
            generic.add(name)

    added = 0
    for rule in default_douyin_gift_rules():
        key = rule.name.strip().lower()
        if ("douyin", key) in existing or key in generic:
            continue
        cfg.gift_rules.append(rule)
        added += 1

    try:
        if added:
            save_config(cfg)
            logger.info("抖音礼物映射已预填 {} 条（共 {} 条）", added, len(DOUYIN_GIFTS))
        store.meta_set(GIFT_CATALOG_FLAG, "1")
    except Exception as exc:  # pragma: no cover - 写库失败下次启动还能再试
        logger.warning("写入抖音礼物映射失败：{}", exc)
    return bool(added)


GIFT_CATALOG_BILIBILI_FLAG = "gift_catalog_bilibili_v1"


def migrate_bilibili_gift_catalog() -> bool:
    """把 B站礼物墙一次性填进 cfg.gift_rules（source=bilibili，默认停用），只跑一次。

    2026-12 用户：「参考 gift-icons/bilibili，默认数据要插入，像抖音一样」。
    和抖音一样按 (source, 礼物名) 去重，已有映射不覆盖。
    """
    store = _db()
    try:
        if store.meta_get(GIFT_CATALOG_BILIBILI_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover
        logger.debug(f"读取 B站礼物映射标记失败：{exc}")

    from .gift_catalog import BILIBILI_GIFTS

    cfg = _S._state if _S._state is not None else load_config()
    existing: set[tuple[str, str]] = set()
    for rule in cfg.gift_rules or []:
        name = str(getattr(rule, "name", "") or "").strip().lower()
        source = str(getattr(rule, "source", "") or "").strip().lower()
        if name:
            existing.add((source, name))
    added = 0
    for name, value in BILIBILI_GIFTS:
        key = str(name).strip().lower()
        if ("bilibili", key) in existing or ("", key) in existing:
            continue
        cfg.gift_rules.append(GiftRule(
            name=str(name), source="bilibili", value=int(value), match="exact", every=1,
            action_type="text", text=DEFAULT_GIFT_TEXT, enabled=False,
        ))
        added += 1
    try:
        if added:
            save_config(cfg)
            logger.info("B站礼物映射已预填 {} 条（共 {} 条）", added, len(BILIBILI_GIFTS))
        store.meta_set(GIFT_CATALOG_BILIBILI_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.warning("写入 B站礼物映射失败：{}", exc)
    return bool(added)


GIFT_CATALOG_BILIBILI_V2_FLAG = "gift_catalog_bilibili_v2"


def migrate_bilibili_gift_catalog_v2() -> bool:
    """2026-12 按用户截图校对 B站礼物后，清掉旧版预填的错误礼物并补齐新 65 条。

    - 旧版「出厂预填、没动过」的 B站条目（disabled + 默认文本 + 空动作）：
      - 新名单里没有 → 删除（旧名字/价格是错的）
      - 新名单里有 → 更新钻值/电池价
    - 用户改过/启用的条目保留，不覆盖。
    """
    store = _db()
    try:
        if store.meta_get(GIFT_CATALOG_BILIBILI_V2_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover
        logger.debug(f"读取 B站礼物映射 v2 标记失败：{exc}")

    from .gift_catalog import BILIBILI_GIFTS

    cfg = _S._state if _S._state is not None else load_config()
    wanted = {str(name).strip().lower(): int(value) for name, value in BILIBILI_GIFTS}

    def _factory(rule: GiftRule) -> bool:
        return (
            getattr(rule, "enabled", True) is False
            and str(getattr(rule, "text", "") or "") == DEFAULT_GIFT_TEXT
            and str(getattr(rule, "action_type", "text") or "text") == "text"
            and not str(getattr(rule, "media", "") or "")
            and not str(getattr(rule, "cont_type", "") or "")
            and not str(getattr(rule, "cont_media", "") or "")
            and not str(getattr(rule, "icon", "") or "")
        )

    kept: list[GiftRule] = []
    seen: set[str] = set()
    changed = False
    for rule in cfg.gift_rules or []:
        if str(getattr(rule, "source", "") or "").strip().lower() != "bilibili":
            kept.append(rule)
            continue
        name = str(getattr(rule, "name", "") or "").strip()
        key = name.lower()
        if key not in wanted:
            if _factory(rule):
                changed = True
                continue
            kept.append(rule)
            seen.add(key)
            continue
        if _factory(rule) and int(getattr(rule, "value", 0) or 0) != wanted[key]:
            rule.value = wanted[key]
            changed = True
        if key not in seen:
            kept.append(rule)
            seen.add(key)

    for name, value in BILIBILI_GIFTS:
        key = str(name).strip().lower()
        if key in seen:
            continue
        kept.append(GiftRule(
            name=str(name), source="bilibili", value=int(value), match="exact", every=1,
            action_type="text", text=DEFAULT_GIFT_TEXT, enabled=False,
        ))
        seen.add(key)
        changed = True

    cfg.gift_rules = kept
    try:
        if changed:
            save_config(cfg)
            logger.info("B站礼物映射已按截图更新（{} 条）", len(BILIBILI_GIFTS))
        store.meta_set(GIFT_CATALOG_BILIBILI_V2_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.warning("写入 B站礼物映射 v2 失败：{}", exc)
    return bool(changed)


GIFT_CATALOG_KUAISHOU_FLAG = "gift_catalog_kuaishou_v1"


def migrate_kuaishou_gift_catalog() -> bool:
    """把快手礼物墙一次性填进 cfg.gift_rules（source=kuaishou，默认停用），只跑一次。

    2026-12 用户给了 5 张快手礼物面板截图，名称/快币价按截图校对。
    """
    store = _db()
    try:
        if store.meta_get(GIFT_CATALOG_KUAISHOU_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover
        logger.debug(f"读取快手礼物映射标记失败：{exc}")

    from .gift_catalog import KUAISHOU_GIFTS

    cfg = _S._state if _S._state is not None else load_config()
    existing: set[tuple[str, str]] = set()
    for rule in cfg.gift_rules or []:
        name = str(getattr(rule, "name", "") or "").strip().lower()
        source = str(getattr(rule, "source", "") or "").strip().lower()
        if name:
            existing.add((source, name))
    added = 0
    for name, value in KUAISHOU_GIFTS:
        key = str(name).strip().lower()
        if ("kuaishou", key) in existing or ("", key) in existing:
            continue
        cfg.gift_rules.append(GiftRule(
            name=str(name), source="kuaishou", value=int(value), match="exact", every=1,
            action_type="text", text=DEFAULT_GIFT_TEXT, enabled=False,
        ))
        added += 1
    try:
        if added:
            save_config(cfg)
            logger.info("快手礼物映射已预填 {} 条（共 {} 条）", added, len(KUAISHOU_GIFTS))
        store.meta_set(GIFT_CATALOG_KUAISHOU_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.warning("写入快手礼物映射失败：{}", exc)
    return bool(added)


GIFT_CATALOG_V2_FLAG = "gift_catalog_v2"


def migrate_gift_catalog_v2() -> bool:
    """把「出厂预填、用户没动过」的礼物映射改成默认停用（2026-12 用户要求「默认是不启动」）。

    判定「没动过」= 来源 douyin、动作仍是出厂那套（action_type=text、text=DEFAULT_GIFT_TEXT、
    match=exact、every=1）。用户改过文本 / 换成音频视频 / 调过每 N 个的一律不动。
    """
    store = _db()
    try:
        if store.meta_get(GIFT_CATALOG_V2_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover
        logger.debug(f"读取礼物默认停用标记失败：{exc}")

    cfg = _S._state if _S._state is not None else load_config()
    changed = 0
    for rule in cfg.gift_rules or []:
        if str(getattr(rule, "source", "") or "").strip().lower() != "douyin":
            continue
        if getattr(rule, "enabled", False) is False:
            continue
        untouched = (
            str(getattr(rule, "action_type", "text") or "text") == "text"
            and str(getattr(rule, "text", "") or "").strip() == DEFAULT_GIFT_TEXT.strip()
            and str(getattr(rule, "match", "exact") or "exact") == "exact"
            and int(getattr(rule, "every", 1) or 1) == 1
        )
        if untouched:
            rule.enabled = False
            changed += 1

    try:
        if changed:
            save_config(cfg)
            logger.info("抖音礼物映射已默认停用 {} 条（用户没改过的出厂条目）", changed)
        store.meta_set(GIFT_CATALOG_V2_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.warning("写入礼物默认停用标记失败：{}", exc)
    return bool(changed)


FASTER_DEFAULTS_FLAG = "faster_defaults_v1"
_FASTER_DEFAULTS = (
    (("ai_reply", "max_chars"), 80.0, 40),
    (("ai_reply", "cooldown"), 1.0, 2.0),
    (("tts", "speed"), 1.0, 1.2),
)


def migrate_faster_defaults() -> bool:
    """把仍是旧默认值的回复 / 语速配置一次性升到提速档，返回是否真的改了值。

    启动阶段（bootstrap_storage）在 reload_config 之后调一次。只认「等于旧默认值」
    的值：主播把上限调成 60、语速调成 1.05 的，一律原样保留。
    """
    store = _db()
    try:
        if store.meta_get(FASTER_DEFAULTS_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover - 读不到标记就当没迁过
        logger.debug(f"读取提速默认值迁移标记失败：{exc}")
    cfg = _S._state if _S._state is not None else load_config()
    changed: list[str] = []
    for path, old, new in _FASTER_DEFAULTS:
        node: Any = cfg
        for key in path[:-1]:
            node = getattr(node, key, None)
        if node is None:
            continue
        field = path[-1]
        try:
            current = float(getattr(node, field, None))
        except (TypeError, ValueError):
            continue
        if abs(current - old) < 1e-9:
            setattr(node, field, new)
            changed.append(".".join(path))
    if changed:
        save_config(cfg)
        logger.info("已把旧默认值升级为提速默认值：{}", " / ".join(changed))
    try:
        store.meta_set(FASTER_DEFAULTS_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.debug(f"写入提速默认值迁移标记失败：{exc}")
    return bool(changed)


# 关键词优先（2026-12-12）：默认值从 keyword_reply=3 / ai_reply=4 改成 keyword_reply=5。
# 只改「还是旧默认值 4 / 3」的配置；主播自己调过任一值的都不动。
KEYWORD_PRIORITY_FLAG = "keyword_priority_v1"
KEYWORD_PRIORITY_DEFAULT = 6
KEYWORD_PRIORITY_OLD = (4, 3)


def migrate_keyword_priority() -> bool:
    """把仍是旧默认值 3 的关键词回复优先级提到 6（排到队列最前），返回是否改了。

    2026-12-12 复审报告 B2：热门直播间里关键词回复（888 / 价格）会被 AI 闲聊挤到
    队列后面，命中到出声可到十几秒。新装配置直接是 5；这里补升级上来的老配置。
    只认「ai_reply=4 且 keyword_reply=3」这一对旧默认值：主播把关键词调成 2 或把
    AI 调到 5 的，一律原样保留——别替主播做决定。一次性标记保证不会反复纠正。
    """
    store = _db()
    try:
        if store.meta_get(KEYWORD_PRIORITY_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover - 读不到标记就当没迁过
        logger.debug(f"读取关键词优先级迁移标记失败：{exc}")
    cfg = _S._state if _S._state is not None else load_config()
    audio = getattr(cfg, "audio", None)
    priority = getattr(audio, "priority", None)
    changed = False
    if isinstance(priority, dict):
        try:
            ai = int(priority.get("ai_reply"))
            keyword = int(priority.get("keyword_reply"))
        except (TypeError, ValueError):
            ai = keyword = None
        if (ai, keyword) == KEYWORD_PRIORITY_OLD:
            audio.priority = {**priority, "keyword_reply": KEYWORD_PRIORITY_DEFAULT}
            changed = True
    if changed:
        save_config(cfg)
        logger.info("关键词回复优先级已从 %s 提到 %s（排在 AI 回复之前）",
                    KEYWORD_PRIORITY_OLD[1], KEYWORD_PRIORITY_DEFAULT)
    try:
        store.meta_set(KEYWORD_PRIORITY_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.debug(f"写入关键词优先级迁移标记失败：{exc}")
    return changed


# AI 回复优先（2026-12 提速用户要求）：默认 ai_reply 从 4 提到 6（高于话术 5）。
# 只改「ai_reply 仍是旧默认 4 且 script 仍是默认 5」的配置；主播自己调过任一值的不动。
AI_PRIORITY_FLAG = "ai_priority_v1"
AI_PRIORITY_DEFAULT = 6
AI_PRIORITY_OLD_AI = 4
AI_PRIORITY_OLD_SCRIPT = 5


def migrate_ai_priority() -> bool:
    """把仍是旧默认值 4 的 AI 回复优先级提到 6（排到话术轮播前面），返回是否改了。

    2026-12 用户要求「增加 AI 回复链条的响应速度」：话术轮播每 2~5 秒入队一条且
    不参与 max_wait 过期，AI 回复（4）排在话术（5）后面时要等好几条话术播完，
    经常等到 15 秒超时被丢。新装配置直接是 6；这里补升级上来的老配置。
    只认「ai_reply=4 且 script=5」这一对旧默认值：主播调过的原样保留。
    必须排在 migrate_keyword_priority() 之后调用（旧配置先由它把关键词升到 6）。
    """
    store = _db()
    try:
        if store.meta_get(AI_PRIORITY_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover - 读不到标记就当没迁过
        logger.debug(f"读取 AI 回复优先级迁移标记失败：{exc}")
    cfg = _S._state if _S._state is not None else load_config()
    audio = getattr(cfg, "audio", None)
    priority = getattr(audio, "priority", None)
    changed = False
    if isinstance(priority, dict):
        try:
            ai = int(priority.get("ai_reply"))
            script = int(priority.get("script"))
        except (TypeError, ValueError):
            ai = script = None
        if ai == AI_PRIORITY_OLD_AI and script == AI_PRIORITY_OLD_SCRIPT:
            audio.priority = {**priority, "ai_reply": AI_PRIORITY_DEFAULT}
            changed = True
    if changed:
        save_config(cfg)
        logger.info("AI 回复优先级已从 {} 提到 {}（排到话术轮播之前）",
                    AI_PRIORITY_OLD_AI, AI_PRIORITY_DEFAULT)
    try:
        store.meta_set(AI_PRIORITY_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.debug(f"写入 AI 回复优先级迁移标记失败：{exc}")
    return changed


# v2：v1 只在字段**空着**时填默认值，可升级上来的库里几乎都留着老版本的「示例规则（使用时请删除）」
# 占位文本 —— 那几行不认表情（[打call]）、不认纯数字，主播看到的等于「什么都没过滤」。
# 2026-12-09 用户截了条 [打call][打call][打call] 被 AI 回了一句话的日志，就是这个原因。
# 换标记名是故意的：v1 的标记已经写进老库，不换就迁不动它们。v2 把这类占位文本当成「还空着」。
REPLY_FILTER_DEFAULTS_FLAG = "reply_filter_defaults_v2"


def migrate_reply_filter_defaults() -> bool:
    """给「过滤规则」还是空的老配置一次性填上出厂规则，返回是否真的改了值。

    2026-12-09 用户：「回复设置里默认要生成一些聊天常要过滤的内容，比如仅数字、表情
    等，用户比如粉丝、观众，直播中不需要回复的弹幕」。新装配置直接带默认值（见
    DEFAULT_CONTENT_FILTER_RULES / DEFAULT_USERNAME_FILTER_RULES），这里补的是升级上来
    的老配置：**字段为空、或者还留着老版本那几行「示例规则（使用时请删除）」占位文本时**填，
    主播自己写过规则的（哪怕只有一行）原样保留（判据见 _is_factory_sample_rules）。

    开关只跟着「这次真的填了规则」一起打开：规则都在却关着，界面上看就是「明明配了
    却不生效」。已经有规则（哪怕主播自己把开关关了）的配置不碰开关——迁移只管填空，
    不管替主播做决定。

    **为什么带一次性标记**：和 migrate_idle_default() 同理。主播把规则清空是真的想
    不过滤，没有标记的话每次启动都会被灌回来，等于这两格文本再也删不掉了。
    """
    store = _db()
    try:
        if store.meta_get(REPLY_FILTER_DEFAULTS_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover - 读不到标记就当没迁过
        logger.debug(f"读取过滤规则默认值迁移标记失败：{exc}")
    cfg = _S._state if _S._state is not None else load_config()
    ai = getattr(cfg, "ai_reply", None)
    changed: list[str] = []
    if ai is not None:
        content = str(getattr(ai, "content_filter_rules", "") or "")
        if not content.strip() or _is_factory_sample_rules(content, LEGACY_SAMPLE_CONTENT_RULES):
            ai.content_filter_rules = DEFAULT_CONTENT_FILTER_RULES
            ai.content_filter_enabled = True
            changed.append("ai_reply.content_filter_rules")
        username = str(getattr(ai, "username_filter_rules", "") or "")
        if not username.strip() or _is_factory_sample_rules(username, LEGACY_SAMPLE_USERNAME_RULES):
            ai.username_filter_rules = DEFAULT_USERNAME_FILTER_RULES
            ai.username_filter_enabled = True
            changed.append("ai_reply.username_filter_rules")
    if changed:
        save_config(cfg)
        logger.info("已为空着的过滤规则填入出厂默认值：{}", " / ".join(changed))
    try:
        store.meta_set(REPLY_FILTER_DEFAULTS_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.debug(f"写入过滤规则默认值迁移标记失败：{exc}")
    return bool(changed)


# v3：默认值从 5 秒改回 15 秒（5 秒太激进，句间一停顿就断，画面刚入会就没了）。
# 换标记名是故意的：v2 已经把一批用户迁到 5 秒并写了标记，不换标记就迁不动他们。
IDLE_DEFAULT_FLAG = "dh_idle_default_v3"
# 这一项出厂先后用过 60 / 30 / 5 三个默认值；还停在这些值上的配置一次性收到 15 秒。
_IDLE_OLD_DEFAULTS = (60.0, 30.0, 5.0)
IDLE_DEFAULT_SECONDS = 15.0


def migrate_idle_default() -> bool:
    """把还停在旧默认值的「云端空闲挂断」一次性收到 15 秒，返回是否真的改了值。

    2026-12-06 用户：「空闲挂断默认 15 秒」——比 30 秒省，又不会像 5 秒那样每句之间都断。
    只认「等于旧默认值」（60 / 30 / 5）的值；主播自己调过的（例如 120 / 8）原样保留。

    **为什么带一次性标记**：以前这段是按值改的，每读一次配置就再改一遍——主播哪天想把
    这项设回 30 秒，下次启动又被打回默认，等于这个值不能再选。标记写过就不再动。
    """
    store = _db()
    try:
        if store.meta_get(IDLE_DEFAULT_FLAG) == "1":
            return False
    except Exception as exc:  # pragma: no cover - 读不到标记就当没迁过
        logger.debug(f"读取空闲挂断默认值迁移标记失败：{exc}")
    cfg = _S._state if _S._state is not None else load_config()
    current: float | None
    try:
        current = float(getattr(getattr(cfg, "digital_human", None), "remote_idle_seconds"))
    except (TypeError, ValueError):
        current = None
    changed = False
    if current is not None and current in _IDLE_OLD_DEFAULTS:
        setattr(cfg.digital_human, "remote_idle_seconds", IDLE_DEFAULT_SECONDS)
        changed = True
    if changed:
        save_config(cfg)
        logger.info("云端空闲挂断的旧默认值 {}s 已升级为 {}s", current, IDLE_DEFAULT_SECONDS)
    try:
        store.meta_set(IDLE_DEFAULT_FLAG, "1")
    except Exception as exc:  # pragma: no cover
        logger.debug(f"写入空闲挂断默认值迁移标记失败：{exc}")
    return bool(changed)


def _move_legacy_voice_dir() -> bool:
    """把老的 data/音色 整个搬到 data/tts（同名文件不覆盖，旧目录搬空后删掉）。

    只搬不删文件：新目录里已有同名文件时保留新目录那份，老目录里的子目录用
    copytree 合并，避免老安装升级后上传过的 wav 全部消失。
    """
    legacy = DATA_DIR / LEGACY_VOICE_DIR_NAME
    if not legacy.is_dir():
        return False
    try:
        if legacy.resolve() == Path(VOICE_DIR).resolve():
            return False
    except OSError:  # pragma: no cover - 路径异常时不动手
        return False
    moved = 0
    try:
        Path(VOICE_DIR).mkdir(parents=True, exist_ok=True)
        for entry in list(legacy.iterdir()):
            target = VOICE_DIR / entry.name
            if entry.is_dir():
                shutil.copytree(entry, target, dirs_exist_ok=True)
                shutil.rmtree(entry, ignore_errors=True)
            elif not target.exists():
                shutil.move(str(entry), str(target))
            else:
                continue
            moved += 1
        try:
            legacy.rmdir()
        except OSError:  # 还有搬不动的东西就留着，下次启动再试
            pass
    except OSError as exc:
        logger.warning("音色目录改名失败（{} → {}）：{}", legacy, VOICE_DIR, exc)
        return False
    if moved:
        logger.info("音色目录已从 {} 改名为 {}（{} 个子项）", legacy, VOICE_DIR, moved)
    return bool(moved)


def _rewrite_voice_dir_fields(cfg: "AppConfig") -> list[str]:
    """把配置里 音色/<...> 这种相对路径改成 tts/<...>（只动三个存放目录字段）。"""
    changed: list[str] = []
    services = getattr(getattr(cfg, "tts", None), "services", None) or {}
    prefix = LEGACY_VOICE_DIR_NAME + "/"
    for name, svc in services.items():
        for field in ASSET_PATH_FIELDS:
            raw = getattr(svc, field, "")
            if not isinstance(raw, str):
                continue
            norm = raw.replace("\\", "/").strip()
            if norm.startswith(prefix):
                setattr(svc, field, "tts/" + norm[len(prefix):])
                changed.append(f"{name}.{field}")
    return changed


def migrate_voice_dir(cfg: "AppConfig | None" = None, save: bool = True) -> bool:
    """音色目录统一成 data/tts/<服务商英文名>（2026-12 主播要求）。

    两件事：① 老安装的 data/音色 搬到 data/tts；② 配置里存着的 音色/xxx 相对路径
    改写成 tts/xxx（不写盘的话界面上「音色目录」还是旧路径，刷新列表读不到刚上传的 wav）。
    幂等：目录搬完、路径改完后再次调用什么都不做。启动阶段在 reload_config 之后调一次。
    cfg / save 只给测试用：测试递进来一份临时配置并 save=False，别去碰真实的库。
    """
    moved = _move_legacy_voice_dir()
    target = cfg if cfg is not None else (_S._state if _S._state is not None else load_config())
    changed = _rewrite_voice_dir_fields(target)
    if changed:
        if save:
            save_config(target)
        logger.info("音色目录配置已改写为 tts/：{}", " / ".join(changed))
    return moved or bool(changed)


def migrate_cache_dirs() -> bool:
    """把旧缓存搬进 data/cache：tts_cache → cache/audio，视频/数字人 → cache/video。

    幂等：目标已有同名文件就删旧的；空目录顺手删掉。返回有没有真搬过东西。
    """
    moved = 0
    for old, new in ((LEGACY_TTS_CACHE_DIR, AUDIO_CACHE_DIR), (LEGACY_DH_CACHE_DIR, VIDEO_CACHE_DIR)):
        if not old.is_dir():
            continue
        new.mkdir(parents=True, exist_ok=True)
        for item in list(old.iterdir()):
            if not item.is_file():
                continue
            target = new / item.name
            try:
                if target.exists():
                    item.unlink()
                else:
                    item.replace(target)
                    moved += 1
            except OSError:
                logger.warning("缓存目录迁移失败：{} → {}", item, target)
        try:
            old.rmdir()
        except OSError:
            pass
    if moved:
        logger.info("缓存目录已迁到 data/cache：{} 个文件", moved)
    return moved > 0


def migrate_legacy_port() -> bool:
    """把库里遗留的历史默认端口（8020 / 8765）落成 DEFAULT_PORT（写库 + 刷 config 镜像）。

    ServerConfig 的校验只改内存里的那份；不落盘的话下次启动又从库里读到老端口，
    data/config/general.json 也还是旧的，外部脚本会照着旧端口连不到进程。
    启动阶段（bootstrap_storage）在 reload_config 之后调一次，只在读到老端口时写盘。
    """
    data = _read_db_config()
    if data is None:
        data = read_config_files()
    if data is None:
        data = _read_legacy_config()
    server = data.get("server") if isinstance(data, dict) else None
    raw_port = server.get("port") if isinstance(server, dict) else None
    try:
        stored = int(raw_port)
    except (TypeError, ValueError):
        return False
    if stored not in LEGACY_PORTS:
        return False
    cfg = _S._state if _S._state is not None else load_config()
    if cfg.server.port in LEGACY_PORTS:          # pragma: no cover - 护栏已挡住
        cfg.server.port = DEFAULT_PORT
    save_config(cfg)
    logger.info("已把历史默认端口 {} 迁移为 {}（库与 data/config 镜像同步更新）", stored, cfg.server.port)
    return True

