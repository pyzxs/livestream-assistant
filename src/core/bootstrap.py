# -*- coding: UTF-8 -*-
"""启动阶段的本地数据初始化与一次性迁移。

从应用入口拆出来单独成模块：``main.py`` 只负责启动顺序，这里负责
「建库 → 迁移旧文件 → 内存配置与库对齐」。全程降级：库坏了或迁移失败只打日志，
应用照样能起来（用空库继续跑）。
"""
from __future__ import annotations

from loguru import logger

from src.config import (
    AppConfig,
    ensure_config_mirror,
    migrate_ai_priority,
    migrate_bilibili_gift_catalog,
    migrate_bilibili_gift_catalog_v2,
    migrate_cache_dirs,
    migrate_faster_defaults,
    migrate_gift_catalog,
    migrate_gift_catalog_v2,
    migrate_idle_default,
    migrate_keyword_priority,
    migrate_kuaishou_gift_catalog,
    migrate_legacy_port,
    migrate_reply_filter_defaults,
    migrate_voice_dir,
    reload_config,
)
from src.app.library.services import library_service as library
from src.app.library.services.library_service import keyword_rules
from src.core import db


def bootstrap_storage(cfg: AppConfig) -> AppConfig:
    """把本地数据落进 SQLite，并把一次性迁移顺序跑完；返回生效的配置对象。

    迁移函数都依赖「原本地配置 → 数据库」的启动顺序，不能任意调换；
    ``reload_config(cfg)`` 是就地刷新，返回同一个对象（部件都持有同一份引用）。
    """
    try:
        info = db.bootstrap()
    except Exception as exc:  # pragma: no cover - bootstrap 内部已兜底
        logger.error("本地数据库初始化异常，以空库继续运行：{}", exc)
        return cfg
    if not info.get("ok"):
        logger.error("本地数据库不可用，应用以空库继续运行（历史统计暂不落库）")
        return cfg
    imported = info.get("imported") or {}
    logger.info("本地数据库就绪：{}（入库 配置 {} 行 / 素材 {} 行 / 关键词 {} 条）",
                info.get("path"), imported.get("config", 0),
                imported.get("library", 0), imported.get("keywords", 0))
    try:
        library.ensure_defaults()
        # 2026-11-29 用户：欢迎/关注/点赞/礼物/粉丝团 都走 AI 回复，清掉旧的固定播报素材
        library.migrate_retired_broadcasts()
        # 2026-11-29 用户：出厂「默认话术」也没用了，清掉（改过的保留）
        library.migrate_retired_script()
        cfg = reload_config(cfg)
        cfg.keyword_rules = list(keyword_rules()) or list(cfg.keyword_rules)
        # 老配置里的 8020 / 8765 已在内存里换成 18765，这里把库与 data/config 镜像一起落定。
        migrate_legacy_port()
        # 仍是旧默认值的「回复长度 / 冷却 / 语速」一次性升到提速档（主播调过的不动）。
        migrate_faster_defaults()
        # 关键词回复默认排到 AI 回复前面（2026-12-12 复审 B2）：只升级还是旧默认 3 的配置。
        migrate_keyword_priority()
        # AI 回复默认提到 6（和关键词同级、高于话术 5），别让话术轮播把它挤到超时（2026-12 提速）。
        migrate_ai_priority()
        # 过滤规则还空着的，填上出厂那几条（纯数字 / 表情 / 粉丝·观众昵称，2026-12-09 用户要求）。
        migrate_reply_filter_defaults()
        # 云端空闲挂断：仍是旧默认值（60 / 30 / 15 秒）的收到 5 秒（2026-12-06 用户拍板）。
        migrate_idle_default()
        # 首次启动把抖音 116 个礼物墙预填进「礼物管理」（只跑一次，不覆盖用户改过的）。
        migrate_gift_catalog()
        # 2026-12 用户要求「默认是不启动」：出厂预填、用户没改过的那批改成停用（只跑一次）。
        migrate_gift_catalog_v2()
        # B站礼物墙也预填一份（默认停用，2026-12 用户「B站默认数据要插入，像抖音一样」）。
        migrate_bilibili_gift_catalog()
        # 2026-12 按用户截图校对 B站名称/电池价后，清掉旧版预填错误条目（只跑一次）。
        migrate_bilibili_gift_catalog_v2()
        # 快手礼物墙（2026-12 按用户 5 张截图校对）。
        migrate_kuaishou_gift_catalog()
        # 音色目录 data/音色 → data/tts（2026-12 主播要求），配置里的相对路径一起改写。
        migrate_voice_dir()
        # 缓存统一收进 data/cache（tts_cache → cache/audio、视频/数字人 → cache/video）
        migrate_cache_dirs()
        # 历史数据保留策略：默认只留 90 天（含开播前 session_id=0 的未归属数据），
        # 不然 events 表只涨不缩，整库备份 zip 会一路变大。
        db.prune_history()
        # 配置镜像：按业务域补齐 data/config/*.json，并清掉单文件时代的 config.json
        ensure_config_mirror()
    except Exception as exc:
        logger.error("启动阶段读取本地数据失败，继续使用内存配置：{}", exc)
    return cfg
