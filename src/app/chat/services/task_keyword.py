# -*- coding: UTF-8 -*-
"""关键词回复与连续动作（从 TaskEngine 拆出的方法组）。"""
from __future__ import annotations

import asyncio
import inspect
import random
import re
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from loguru import logger

from src.config import DATA_DIR
from src.core import db
from src.app.chat.services import filters as flt
from src.app.chat.services.task_support import *  # noqa: F401,F403
from src.core.events import CHAT, EMOJI, FANSCLUB, GIFT, LIKE, MEMBER, ONLINE_STATS, ROOM_STATS, SOCIAL, Outbound, bus
from src.core.metrics import metrics
from src.app.broadcast.services.broadcast_service import publish_reply
from src.app.library.services.library_service import keyword_rules, retrieve_knowledge
from src.app.video.services.video_sync import VIDEO_EXTS
from src.core.utils import pick, render_template

class TaskKeywordMixin:
    def _keyword_rule_list(self) -> list[Any]:
        """关键词文件是真源（新增/删除立刻生效），配置里只叠加冷却、开关这些可调项。"""
        files = keyword_rules()
        if not files:
            return list(self.cfg.keyword_rules)
        overrides = {(str(r.keyword), str(r.mode_key())): r for r in self.cfg.keyword_rules}
        for rule in files:
            old = overrides.get((str(rule.keyword), str(rule.mode_key())))
            if old is None:
                continue
            rule.cooldown = float(old.cooldown)
            rule.enabled = bool(old.enabled)
            # 连续动作只存在配置里（关键词库只有文本 + 素材），和冷却一样按 keyword+mode 对齐
            rule.cont_type = str(getattr(old, "cont_type", "") or "")
            rule.cont_text = str(getattr(old, "cont_text", "") or "")
            rule.cont_media = str(getattr(old, "cont_media", "") or "")
            rule.action_type = str(getattr(old, "action_type", "") or "")
            # 视频动作的显示方式 / 入场转场也只存在配置里（2026-12-26）
            rule.video_frame = str(getattr(old, "video_frame", "") or "")
            rule.video_trans = str(getattr(old, "video_trans", "none") or "none")
            rule.cont_video_frame = str(getattr(old, "cont_video_frame", "") or "")
            rule.cont_video_trans = str(getattr(old, "cont_video_trans", "none") or "none")
        return files

    @staticmethod
    def _video_look_opts(rule: Any, prefix: str = "") -> dict[str, str]:
        """取一条规则某个视频槽位的显示方式 / 入场转场（prefix = "" / "cont_" / "follow_"）。

        显示方式空串 = 跟随全局；转场 none = 直接切。Event / 老规则没有这些字段时
        返回的也是同样的保底值，调用方不用再判 None。
        """
        return {
            "video_frame": str(getattr(rule, prefix + "video_frame", "") or ""),
            "video_trans": str(getattr(rule, prefix + "video_trans", "none") or "none"),
        }

    async def _keyword_reply(self, text: str, user: str = "") -> bool:
        rules = self._keyword_rule_list()
        now = time.time()
        for rule in rules:
            if not getattr(rule, "enabled", True):
                continue
            if not _rule_match(rule, text):
                continue
            # 冷却时间：命中但还没过冷却就静默跳过，避免同一条弹幕反复刷播放
            key = (str(getattr(rule, "keyword", "") or ""), str(getattr(rule, "mode_key", lambda: "contains")()))
            cooldown = max(0.0, float(getattr(rule, "cooldown", 0) or 0))
            if cooldown > 0 and (now - self._keyword_last.get(key, 0.0)) < cooldown:
                self._bump("keyword_cooldown")
                return True
            # 同一用户关键字冷却：同一个观众 N 秒内只回一次关键词（防一个人连刷不同关键词）。
            # 和上面按「关键词」的冷却不冲突：那个管这句话多久能再念，这个管这个人多久能再触发。
            user_cooldown = max(0.0, float(getattr(self.cfg, "keyword_user_cooldown", 0) or 0))
            if user_cooldown > 0 and user:
                if (now - self._keyword_user_last.get(user, 0.0)) < user_cooldown:
                    self._bump("keyword_user_cooldown")
                    return True
            if user:
                self._keyword_user_last[user] = now
                if len(self._keyword_user_last) > 500:      # 人多时别无限涨
                    cutoff = now - 600
                    for who in [w for w, ts in self._keyword_user_last.items() if ts < cutoff]:
                        self._keyword_user_last.pop(who, None)
            # 连续动作：连着几条弹幕都是同一个关键词（中间没人发别的）→ 第 2 条起改播连续动作。
            # 冷却已经在上面挡过了，这里不再额外节流；连续动作没配 / 配得不全就照旧走普通回复。
            keyword = str(rule.keyword or "")
            streak = self._keyword_streak_of(keyword, now)
            # 中间只要插了别的关键词（或别的消息），前一个词的连续就到此为止
            for other in [k for k in self._keyword_streak if k != keyword]:
                self._keyword_streak.pop(other, None)
            cont = self._keyword_cont_action(rule) if streak >= 2 else None
            if cont is not None:
                if await self._keyword_play_cont(rule, text, user, *cont):
                    self._bump("keyword")
                    self._keyword_last[key] = time.time()
                    return True
            # AI 即兴动作：规则里的文案当提示词/参考话术，后台现场生成一句；失败回落原文案
            if str(getattr(rule, "action_type", "") or "").strip().lower() == "ai":
                reply_lines = list(getattr(rule, "replies", []) or []) or [
                    line for line in str(rule.reply or "").splitlines() if line.strip()
                ]
                fallback = [render_template(line, {"聊天内容": text, "用户名": user}) for line in reply_lines]
                prompt = self._keyword_ai_prompt(rule, text, user, fallback)
                launched = await self._launch_ai_action(
                    "keyword_reply", "keyword",
                    {"keyword": rule.keyword, "message": text, "user": user, "ai_action": True},
                    prompt, fallback, bump="keyword", name="ai-keyword",
                )
                if launched:
                    self._keyword_last[key] = time.time()
                return True
            # 选了素材（音频或视频）：音频入队 meta.path，播报器 _file_wav 直接播文件、不走 TTS；
            # 视频交给音画同步放画面。素材库只有一个，规则里两种都能挂上。
            material = str(getattr(rule, "audio", "") or "").strip()
            # 「场景」动作 2026-12 已从关键词回复下线（用户：「回复中把场景切换去掉」；礼物动作仍保留）：
            # 老配置 / 老库里 audio 可能还是 'scene:<场景id>'，这里当作「没配素材」，命中就回退文本。
            if material.lower().startswith("scene:"):
                logger.info("关键词「{}」配的是已下线的场景动作，按文本回复", getattr(rule, "keyword", ""))
                material = ""
            if material:
                target = (DATA_DIR / material).resolve()
                root = DATA_DIR.resolve()
                if target != root and root in target.parents and target.is_file():
                    if target.suffix.lower() in VIDEO_EXTS:
                        if self._video_sync_enabled():
                            look = self._video_look_opts(rule)
                            if not self.broadcaster.running:
                                # 音频播报没开时，队列不会消费；视频播报是独立窗口，
                                # 直接把这段视频交给音画同步，别因为「没入队」而退化成文本。
                                # 窗口没开就不播（见 _play_video_direct），否则下次开窗会补出上一段。
                                if await self._play_video_direct(target, look["video_frame"], look["video_trans"]):
                                    self._bump("keyword")
                                    self._keyword_last[key] = time.time()
                                    # 没走队列也要回链：直播源页这一行的「AI 回复」列显示「视频回复」
                                    publish_reply(Outbound(
                                        category="keyword_reply",
                                        text=target.stem or str(rule.keyword),
                                        source="keyword",
                                        meta={"keyword": rule.keyword, "message": text, "user": user,
                                              "path": str(target), "video": True, **look},
                                    ))
                                    logger.info("音频播报未开始，关键词视频直接播放：{}", material)
                                    return True
                                logger.warning("关键词视频没能直接播放（窗口没开？），回退文本：{}", material)
                            else:
                                ok = await self.broadcaster.enqueue(Outbound(
                                    category="keyword_reply",
                                    text=target.stem or str(rule.keyword),
                                    source="keyword",
                                    meta={"keyword": rule.keyword, "message": text, "user": user,
                                          "path": str(target), "video": True, **look},
                                ))
                                if ok:
                                    self._bump("keyword")
                                    self._keyword_last[key] = time.time()
                                    return True
                                logger.warning("关键词挂的视频没能入队，回退文本：{}", material)
                        else:
                            logger.warning("关键词挂的视频，但音画同步没启用，回退文本：{}", material)
                    else:
                        ok = await self.broadcaster.enqueue(Outbound(
                            category="keyword_reply",
                            text=target.stem or str(rule.keyword),
                            source="keyword",
                            meta={"keyword": rule.keyword, "message": text, "user": user,
                                  "path": str(target), "audio": target.name},
                        ))
                        if ok:
                            self._bump("keyword")
                            self._keyword_last[key] = time.time()
                        return True
                else:
                    logger.warning("关键词回复素材不存在或非法，回退文本：{}", material)
            replies = list(getattr(rule, "replies", []) or []) or [
                line for line in str(rule.reply or "").splitlines() if line.strip()
            ]
            if not replies:
                # 命中了关键词却没配内容：当作「这条弹幕归关键词管」，不再落到 AI 回复。
                # 主播的意图是「遇到这个词就自己回」，漏给 AI 会变成「命中了关键词还在跟 AI 聊天」。
                self._bump("keyword_empty")
                logger.warning("关键词「{}」命中了但没配回复内容（文本空、也没素材），这条弹幕不再交给 AI",
                               getattr(rule, "keyword", ""))
                return True
            body = pick(replies)
            body = render_template(body, {"聊天内容": text, "用户名": user})
            ok = await self.broadcaster.enqueue(Outbound(
                category="keyword_reply",
                text=body,
                source="keyword",
                meta={"keyword": rule.keyword, "message": text, "user": user},
            ))
            if ok:
                self._bump("keyword")
                self._keyword_last[key] = time.time()
            return True
        # 一条都没命中：说明中间来的是别的话，所有关键词的「连续」都结束
        if self._keyword_streak:
            self._keyword_streak.clear()
        return False

    def _keyword_streak_of(self, keyword: str, now: float) -> int:
        """这个关键词连着第几条命中（超过窗口没再出现就从 1 重新数）。"""
        last = self._keyword_streak.get(keyword)
        streak = last[1] + 1 if last and (now - last[0]) <= KEYWORD_COMBO_WINDOW else 1
        self._keyword_streak = {keyword: (now, streak)}
        return streak

    @staticmethod
    def _keyword_cont_action(rule: Any) -> tuple[str, str, str] | None:
        """规则配了「连续动作」就返回 (类型, 文本, 素材)；没配或配得不全返回 None（照旧走普通回复）。"""
        kind = str(getattr(rule, "cont_type", "") or "").strip().lower()
        body = str(getattr(rule, "cont_text", "") or "")
        media = str(getattr(rule, "cont_media", "") or "").strip()
        if kind == "text" and body.strip():
            return "text", body, ""
        # AI 即兴：提示词/参考文案可留空（留空按关键词和弹幕生成）
        if kind == "ai":
            return "ai", body, ""
        # "scene" 2026-12 已从关键词回复下线（礼物动作仍保留）：老配置里的连续场景动作当成没配，
        # 继续走普通回复，不报错、不切画面。
        if kind in ("audio", "video") and media:
            return kind, body, media
        return None

    async def _keyword_play_cont(self, rule: Any, message: str, user: str,
                                 kind: str, body: str, media: str) -> bool:
        """播连续动作；播不了（素材丢了 / 音画同步关着）返回 False，让调用方退回普通回复。"""
        keyword = str(getattr(rule, "keyword", "") or "")
        if kind == "ai":
            lines = [line for line in str(body or "").splitlines() if line.strip()]
            if not lines:
                lines = list(getattr(rule, "replies", []) or []) or [
                    line for line in str(getattr(rule, "reply", "") or "").splitlines() if line.strip()
                ]
            fallback = [render_template(line, {"聊天内容": message, "用户名": user}) for line in lines]
            prompt = self._keyword_ai_prompt(rule, message, user, fallback)
            return await self._launch_ai_action(
                "keyword_reply", "keyword",
                {"keyword": keyword, "message": message, "user": user, "cont": True, "ai_action": True},
                prompt, fallback, bump="keyword", name="ai-keyword-cont",
            )
        if kind in ("audio", "video"):
            target = (DATA_DIR / media).resolve()
            root = DATA_DIR.resolve()
            if target == root or root not in target.parents or not target.is_file():
                logger.warning("关键词「{}」的连续动作素材不存在：{}", keyword, media)
                return False
            video = kind == "video"
            if video and not self._video_sync_enabled():
                logger.warning("关键词「{}」的连续动作是视频，但音画同步没启用：{}", keyword, media)
                return False
            if video:
                look = self._video_look_opts(rule, "cont_")
                if not self.broadcaster.running:
                    # 和普通动作 / 礼物视频同一条规则：音频播报没开时队列不会消费，
                    # 视频窗口是独立的，直接交给音画同步——否则配了连续动作视频却「第二条什么都不发生」。
                    if await self._play_video_direct(target, look["video_frame"], look["video_trans"]):
                        # 没走队列也要回链：直播源页这一行的「AI 回复」列显示「视频回复」
                        publish_reply(Outbound(
                            category="keyword_reply",
                            text=target.stem or keyword,
                            source="keyword",
                            meta={"keyword": keyword, "message": message, "user": user,
                                  "path": str(target), "video": True, "cont": True, **look},
                        ))
                        logger.info("音频播报未开始，关键词连续动作视频直接播放：{}", media)
                        return True
                    logger.warning("关键词「{}」的连续动作视频没能直接播放（窗口没开？）：{}",
                                   keyword, media)
                    return False
                return await self.broadcaster.enqueue(Outbound(
                    category="keyword_reply",
                    text=target.stem or keyword,
                    source="keyword",
                    meta={"keyword": keyword, "message": message, "user": user,
                          "path": str(target), "video": True, "cont": True, **look},
                ))
            return await self.broadcaster.enqueue(Outbound(
                category="keyword_reply",
                text=target.stem or keyword,
                source="keyword",
                meta={"keyword": keyword, "message": message, "user": user,
                      "path": str(target), "audio": target.name},
            ))
        lines = [line for line in str(body or "").splitlines() if line.strip()]
        if not lines:
            return False
        rendered = render_template(pick(lines), {"聊天内容": message, "用户名": ""})
        return await self.broadcaster.enqueue(Outbound(
            category="keyword_reply",
            text=rendered,
            source="keyword",
            meta={"keyword": keyword, "message": message, "user": user, "cont": True},
        ))

