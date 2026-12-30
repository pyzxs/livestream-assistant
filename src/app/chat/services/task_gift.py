# -*- coding: UTF-8 -*-
"""礼物、点赞、进场等事件回复（从 TaskEngine 拆出的方法组）。"""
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

class TaskGiftMixin:
    @classmethod
    def _gift_key(cls, name: Any) -> str:
        text = cls._GIFT_COUNT_SUFFIX.sub("", str(name or "").strip()).strip(cls._GIFT_EDGES)
        return "" if text in cls._GIFT_PLACEHOLDERS else text

    @classmethod
    def _canon_source(cls, source: Any) -> str:
        key = str(source or "").strip().lower()
        return cls._SOURCE_ALIAS.get(key, key)

    def _gift_rule(self, name: Any, source: Any = ""):
        """按来源 + 礼物名找映射：来源精确优先，rule.source 空 = 通用；支持精确/模糊。"""
        key = self._gift_key(name)
        if not key:
            return None
        src = self._canon_source(source)
        matched: list[tuple[int, Any]] = []
        for rule in getattr(self.cfg, "gift_rules", None) or []:
            if getattr(rule, "enabled", True) is False:
                continue
            rule_key = self._gift_key(getattr(rule, "name", ""))
            if not rule_key:
                continue
            if str(getattr(rule, "match", "exact") or "exact") == "fuzzy":
                if key not in rule_key and rule_key not in key:
                    continue
            elif rule_key != key:
                continue
            rule_src = self._canon_source(getattr(rule, "source", ""))
            if rule_src and src and rule_src != src:
                continue
            matched.append((0 if rule_src and rule_src == src else 1, rule))
        matched.sort(key=lambda pair: pair[0])
        return matched[0][1] if matched else None

    def _gift_media(self, rel: Any) -> Path | None:
        """礼物动作的素材路径：只允许 data 目录下的文件。"""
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

    @classmethod
    def _gift_follow(cls, rule: Any) -> tuple[str, str, str] | None:
        """规则配的「后续动作」：(类型, 文本, 素材)；没配 / 配得不全返回 None（行为同老配置）。"""
        # 判定只有一份，放在 gift_service 里（礼物管理的「合成」按钮也用同一套）
        from src.app.gift.services.gift_service import follow_action

        return follow_action(rule)

    def _gift_label(self, target: Path, ctx: dict[str, Any], repeat: int = 1) -> str:
        """队列里显示的名字：单个就是文件名，真正执行 N 遍才带 ×N。

        以前取 ctx 的「礼物数量」：没配连续动作的 x10 实际只播一遍，队列里却写 ×10。
        """
        try:
            times = max(1, int(repeat or 1))
        except (TypeError, ValueError):
            times = 1
        return target.stem + (f" ×{times}" if times > 1 else "")

    async def _gift_audio(self, target: Path, ctx: dict[str, Any], label: str = "") -> bool:
        ok = await self.broadcaster.enqueue(Outbound(
            category="gift", text=label or target.stem, source="gift",
            meta={**ctx, "path": str(target), "audio": target.name},
        ))
        if ok:
            self._bump("gift")
        return ok

    async def _gift_video(self, target: Path, ctx: dict[str, Any], label: str = "") -> bool:
        """礼物视频：音画同步开着才播；音频播报没开时直接开画面（队列不消费）。

        直接开画面还要求绿幕窗口已经在跑（见 _play_video_direct）：窗口关着时播了也没人看，
        状态留在「正在放」反而会在下次点「显示窗口」时补出一段和消息流对不上的视频。
        """
        if not self._video_sync_enabled():
            logger.warning("礼物视频，但音画同步没启用：{}", target.name)
            return False
        text = label or target.stem
        # 这条视频自己的显示方式 + 入场转场（调用方放在 ctx 副本里传进来；没有就跟随全局 / 直接切）
        look = {
            "video_frame": str((ctx or {}).get("video_frame") or ""),
            "video_trans": str((ctx or {}).get("video_trans") or "none"),
        }
        if not self.broadcaster.running:
            # 同关键词视频：音频播报没开时队列不消费，视频播报是独立窗口，直接放
            if await self._play_video_direct(target, look["video_frame"], look["video_trans"]):
                self._bump("gift")
                # 没走队列也要回链：直播源页这一行的「AI 回复」列显示「视频回复」
                publish_reply(Outbound(
                    category="gift", text=text, source="gift",
                    meta={**ctx, "path": str(target), "video": True, **look},
                ))
                logger.info("音频播报未开始，礼物视频直接播放：{}", target.name)
                return True
            logger.warning("礼物视频没能直接播放（窗口没开？），回退文本：{}", target.name)
            return False
        ok = await self.broadcaster.enqueue(Outbound(
            category="gift", text=text, source="gift",
            meta={**ctx, "path": str(target), "video": True, **look},
        ))
        if ok:
            self._bump("gift")
            return True
        logger.warning("礼物视频没能入队，回退文本：{}", target.name)
        return False

    def _gift_text_body(self, text: str, ctx: dict[str, Any], repeat: int = 1) -> str:
        """把礼物文本动作渲染成最终要念的内容。

        repeat 是这次真正要执行动作的遍数（只有配了连续动作且礼物数量 > 1 才会 > 1；
        没配连续动作时恒为 1）。以前按 ctx 的「礼物数量」重复，导致没配连续动作的 x10
        文本也会念 10 遍；现在只认调用方给的 repeat。
        """
        body = render_template(str(text or ""), ctx).strip()
        if not body:
            return ""
        try:
            times = max(1, int(repeat or 1))
        except (TypeError, ValueError):
            times = 1
        if times > 1 and "{礼物数量}" not in str(text or ""):
            # 2026-12 用户：合并连击后文本动作要按颗数念出来（「哈哈」×10 显示成「哈哈哈哈…」），
            # 不再拼「×10」——队列 / 日志里看到的也应该是真正要念的内容。
            # 但重复次数必须有上限：一次连击 99 颗会把一句 10 字炸成 990 字，
            # TTS 合成 + 播报要好几分钟，偏偏卡在送礼高峰上。
            try:
                limit = int(str(ctx.get("礼物重复上限") or "0").strip())
            except (TypeError, ValueError):
                limit = 0
            if limit <= 0:
                limit = self.GIFT_COMPOSE_MAX_REPEAT
            capped = max(1, min(times, limit))
            body = body * capped
            if capped < times:
                logger.info("礼物文案重复按上限截断（应念 {} 遍，上限 {}，实念 {} 遍）：{}",
                            times, limit, capped, ctx.get("礼物名") or "")
        return body

    async def _gift_text(self, body: str, ctx: dict[str, Any]) -> bool:
        if not body:
            return False
        ok = await self.broadcaster.enqueue(Outbound(category="gift", text=body, source="gift", meta=ctx))
        if ok:
            self._bump("gift")
        return ok

    async def _run_gift_single(self, kind: str, text: str, media: str,
                               ctx: dict[str, Any], *, repeat: int = 1) -> bool:
        """只执行「动作」本身（文本 / 音频 / 视频 / AI 即兴）；音频视频播不了时回退文本。

        repeat 是连续动作的重复遍数（没配连续动作时恒为 1）：
        - 文本：按遍数拼成一句话（模板用了 {礼物数量} 时只念一遍）；
        - 音频 / 视频：多遍时先用 compose 拼成一份再播，合成失败才退回逐条播放。
        """
        kind = str(kind or "text").strip().lower()
        repeat = max(1, int(repeat or 1))
        if kind == "ai":
            return await self._run_gift_ai(text, ctx, repeat, None)
        target = self._gift_media(media) if kind in ("audio", "video") else None
        if kind == "audio":
            if target is not None and target.suffix.lower() not in VIDEO_EXTS:
                if await self._run_gift_media_repeat("audio", target, ctx, repeat):
                    return True
            else:
                logger.warning("礼物音频动作的素材不可用，回退文本：{}", media)
        elif kind == "video":
            if target is not None and target.suffix.lower() in VIDEO_EXTS:
                if await self._run_gift_media_repeat("video", target, ctx, repeat):
                    return True
            else:
                logger.warning("礼物视频动作的素材不可用，回退文本：{}", media)
        # 文本（音频/视频失败也回落到这里）
        return await self._gift_text(self._gift_text_body(text, ctx, repeat), ctx)

    async def _run_gift_ai(self, text: str, ctx: dict[str, Any], repeat: int,
                           follow: tuple[str, str, str] | None,
                           follow_ctx: dict[str, Any] | None = None) -> bool:
        """礼物 AI 即兴动作：生成并播报成功后，才继续这条映射的后续动作。

        以前 AI 只是挂起后台任务就返回 True，后面的后续动作会立刻先播出去，
        句序反了；现在把后续动作接在 AI 任务完成回调里（以是否真的入队为准）。
        follow_ctx 是后续动作自己的上下文（视频后续动作要带自己的显示方式 / 转场）。
        """
        body = self._gift_text_body(text, ctx, repeat) if str(text or "").strip() else ""
        if body:
            fallback = [body]
        else:
            fallback = [render_template(line, ctx) for line in self._template_lines("gift")]
        prompt = self._gift_ai_prompt(text, ctx)

        async def finish(ok: bool) -> bool:
            if ok and follow:
                if not await self._run_gift_single(follow[0], follow[1], follow[2], follow_ctx or ctx):
                    logger.warning("礼物后续动作没播成（{}）", follow[0])
            return ok

        async def run() -> None:
            ok = await self._ai_action_run("gift", "gift", dict(ctx), prompt, fallback, bump="gift")
            await finish(ok)

        if self.ai is not None and self._launch_ai_task(run(), "ai-gift"):
            return True
        line = self._ai_fallback_line(fallback)
        ok = bool(line) and await self._ai_action_enqueue("gift", "gift", dict(ctx), line, bump="gift")
        return await finish(ok)

    async def _run_gift_media_repeat(self, kind: str, target: Path,
                                     ctx: dict[str, Any], repeat: int) -> bool:
        """同一条音频 / 视频动作执行 repeat 遍；多遍先合成一份，失败再逐条播。"""
        kind = "video" if kind == "video" else "audio"
        repeat = max(1, int(repeat or 1))
        play = self._gift_video if kind == "video" else self._gift_audio
        label = target.stem + (f" ×{repeat}" if repeat > 1 else "")
        if repeat > 1:
            composed = await self._compose_gift_media(kind, [target] * repeat)
            if composed is not None and await play(composed, ctx, label):
                return True
            logger.warning("礼物{}连续动作 {} 遍没能合成/播放，退回逐条播放：{}",
                           "视频" if kind == "video" else "音频", repeat, target.name)
            for _ in range(repeat):
                if not await play(target, ctx, self._gift_label(target, ctx)):
                    return False
            return True
        return await play(target, ctx, label)

    async def _compose_gift_media(self, kind: str, parts: list[Path]) -> Path | None:
        """动作（可能重复 N 次）+ 后续动作交给 utils/media/compose 合成一个文件。"""
        from src.utils.media.compose import compose_media

        try:
            return await asyncio.to_thread(compose_media, kind, parts)
        except Exception as exc:  # noqa: BLE001 - 合成失败退回分两段播，不能静默
            logger.warning("礼物「动作 + 后续动作」合成失败（{}）：{}", kind, exc)
            return None

    async def _run_gift_combined(self, kind: str, text: str, media: str,
                                 follow_text: str, follow_media: str,
                                 ctx: dict[str, Any], repeat: int,
                                 follow_ctx: dict[str, Any] | None = None) -> bool:
        """同类型的「动作 + 后续动作」合成一份再播。

        视频 / 音频真的用 ffmpeg 拼成一个文件（见 src/utils/media/compose.py）：绿幕窗口
        一次只能放一段视频、队列里每条音频之间还有间隔，分两段播就是「播完停一下接着播」。
        文本直接拼成一句话（动作本来就按颗数重复，后续动作只接一句，不跟着重复）。

        合成不成功（素材坏了 / ffmpeg 缺失）就退回「先动作、再后续动作」两段，绝不静默。
        """
        if kind == "text":
            head = self._gift_text_body(text, ctx, repeat)
            tail = render_template(str(follow_text or ""), ctx).strip()
            return await self._gift_text((head + tail).strip(), ctx)

        base = self._gift_media(media)
        follow = self._gift_media(follow_media)
        valid = base is not None and follow is not None
        if valid and kind == "video":
            valid = (base.suffix.lower() in VIDEO_EXTS and follow.suffix.lower() in VIDEO_EXTS)
        elif valid:
            valid = (base.suffix.lower() not in VIDEO_EXTS and follow.suffix.lower() not in VIDEO_EXTS)
        if valid:
            raw_repeat = max(1, int(repeat or 1))
            repeat = min(self.GIFT_COMPOSE_MAX_REPEAT, raw_repeat)
            if repeat < raw_repeat:
                logger.info("礼物连击 {} 次，后续动作合成按上限 {} 次拼：{}",
                            raw_repeat, repeat, ctx.get("礼物名") or "")
            parts = [base] * repeat + [follow]
            label = "{} + {}".format(
                base.stem + (f" ×{repeat}" if repeat > 1 else ""), follow.stem)
            composed = await self._compose_gift_media(kind, parts)
            if composed is not None:
                if kind == "audio" and await self._gift_audio(composed, ctx, label):
                    return True
                if kind == "video" and await self._gift_video(composed, ctx, label):
                    return True
            logger.warning("礼物「动作 + 后续动作」没能合成播放，退回分两段：{}",
                           ctx.get("礼物名") or "")
        else:
            logger.warning("礼物后续动作的素材不可用（{} / {}），只播动作", media, follow_media)
        # 回退：先动作、再后续动作（两段各自走普通逻辑，后续动作播不了就只播动作）
        ok = await self._run_gift_single(kind, text, media, ctx, repeat=repeat)
        if ok:
            await self._run_gift_single(kind, follow_text, follow_media, follow_ctx or ctx)
        return ok

    async def _run_gift_action(self, action_type: str, text: str, media: str,
                               ctx: dict[str, Any], *, repeat: int = 1,
                               follow: tuple[str, str, str] | None = None,
                               video_opts: dict[str, str] | None = None,
                               follow_video_opts: dict[str, str] | None = None) -> bool:
        """执行礼物动作：文本 / 音频 / 视频 / 场景 / AI 即兴；素材缺失或视频没开时回退文本。

        follow = (类型, 文本, 素材) 是这条映射配的「后续动作」，接在动作后面播：
        同类型合成一份（视频 / 音频拼成一个文件），不同就先播动作再播后续动作。
        video_opts / follow_video_opts 是视频动作各自的显示方式 + 入场转场（空 dict = 默认）。
        """
        kind = str(action_type or "text").strip().lower()
        repeat = max(1, int(repeat or 1))
        # 把显示方式 / 转场放进这条播报的 ctx（meta）副本里，_gift_video 直接读。
        # 用副本、不改变 _gift_video / _run_gift_media_repeat 的调用形态，冻结的测试替身不受影响。
        action_ctx = ctx
        if kind == "video" and video_opts:
            action_ctx = {
                **ctx,
                "video_frame": str(video_opts.get("video_frame") or ""),
                "video_trans": str(video_opts.get("video_trans") or "none"),
            }
        follow_ctx = ctx
        if follow and follow[0] == "video" and follow_video_opts:
            follow_ctx = {
                **ctx,
                "video_frame": str(follow_video_opts.get("video_frame") or ""),
                "video_trans": str(follow_video_opts.get("video_trans") or "none"),
            }
        if kind == "scene":
            info = await self._switch_scene(media, source="gift")
            if info is not None:
                self._bump("gift")
                # 没走队列也要回链：直播源页这一行的「AI 回复」列显示「场景 · 场景名」
                publish_reply(Outbound(
                    category="gift", text=(info["name"] or "切换场景"), source="gift",
                    meta={**ctx, "scene": info["id"], "sceneName": info["name"]},
                ))
                if follow:
                    await self._run_gift_single(follow[0], follow[1], follow[2], follow_ctx)
                return True
            logger.warning("礼物动作要切的场景不存在（{}），回退文本：{}",
                           str(ctx.get("礼物名") or ""), media)
        if kind == "ai":
            return await self._run_gift_ai(text, ctx, repeat, follow, follow_ctx=follow_ctx)
        if follow and follow[0] == kind:
            return await self._run_gift_combined(kind, text, media, follow[1], follow[2],
                                                 action_ctx, repeat, follow_ctx=follow_ctx)
        ok = await self._run_gift_single(kind, text, media, action_ctx, repeat=repeat)
        if ok and follow:
            if not await self._run_gift_single(follow[0], follow[1], follow[2], follow_ctx):
                logger.warning("礼物后续动作没播成（{}）", follow[0])
        return ok

    async def _on_gift(self, event) -> None:
        # 2026-12 用户：礼物页顶部加了「启用礼物回复」总开关，关着时礼物一律不播（映射保留）
        if not self._gift_reply_on():
            return
        if self._gift_merge_on():
            await self._queue_gift_merge(event)
            return
        await self._dispatch_gift(event)

    async def _dispatch_gift(self, event) -> None:
        if not self.filters_allow(GIFT):
            return
        ctx = {
            "用户名": event.user or "家人",
            "user": event.user or "",
            "礼物名": event.gift_name or "礼物",
            "礼物数量": str(event.gift_count or 1),
        }
        source = self._canon_source(getattr(event, "source", ""))
        key = self._gift_key(event.gift_name)
        rule = self._gift_rule(event.gift_name, source)
        if rule is not None:
            # 文本动作按颗数重复的上限（礼物映射自己的 max_repeat，默认 20）
            try:
                ctx["礼物重复上限"] = str(max(1, int(getattr(rule, "max_repeat", 20) or 20)))
            except (TypeError, ValueError):
                ctx["礼物重复上限"] = "20"
            # 「每 N 个」按来源 + 礼物累计；没到第 N 个就静默，不再走兜底
            count_key = (source, key)
            count = self._gift_counts.get(count_key, 0) + 1
            self._gift_counts[count_key] = count
            every = max(1, int(getattr(rule, "every", 1) or 1))
            if every > 1 and count % every != 0:
                return
            # 冷却时间（秒；0 = 不限制）：这条映射刚播过就静默跳过，别让连刷的同一个礼物
            # 把队列灌满。计数照旧累加（「每 N 个」说的是收到的个数，不是播出的次数）。
            now = time.time()
            cd_key = (self._canon_source(getattr(rule, "source", "")),
                      self._gift_key(getattr(rule, "name", "")),
                      str(getattr(rule, "match", "exact") or "exact"))
            cooldown = max(0.0, float(getattr(rule, "cooldown", 0) or 0))
            if cooldown > 0 and (now - self._gift_last.get(cd_key, 0.0)) < cooldown:
                self._bump("gift_cooldown")
                return
            action = str(getattr(rule, "action_type", "text") or "text")
            text = str(getattr(rule, "text", "") or getattr(rule, "reply", "") or "")
            media = str(getattr(rule, "media", "") or "")
            # 连续（连击）动作：一笔礼物连送（count > 1）时优先用它，没配就仍走普通动作。
            # 只有配了连续动作才按颗数重复；没配时和收到 1 个完全一样（2026-12 用户：
            # 「如果小心心 x5，如果没有设置连续动作，那播放和小心心 x1 一样」）。
            combo = int(getattr(event, "gift_count", 1) or 1)
            repeat = 1
            # 礼物视频动作的显示方式 / 入场转场（各槽位独立）；下面换成连续动作时跟着换
            action_look = self._video_look_opts(rule)
            cont_type = str(getattr(rule, "cont_type", "") or "")
            if cont_type and combo > 1:
                action = cont_type
                text = str(getattr(rule, "cont_text", "") or "")
                media = str(getattr(rule, "cont_media", "") or "")
                action_look = self._video_look_opts(rule, "cont_")
                # 最大连击上限（默认 20，在「连续动作」弹窗里配）：连击 x99 不真拼 99 段
                try:
                    limit = int(getattr(rule, "max_repeat", 20) or 20)
                except (TypeError, ValueError):
                    limit = 20
                limit = max(1, min(self.GIFT_COMPOSE_MAX_REPEAT, limit))
                repeat = min(combo, limit)
                if repeat < combo:
                    logger.info("礼物「{}」连击 {} 次，超过最大连击上限 {}，按 {} 次合成",
                                str(ctx.get("礼物名") or ""), combo, limit, repeat)
            # 后续动作（2026-12）：接在动作 / 连续动作后面那一小段，同类型会和它合成一份
            if await self._run_gift_action(action, text, media, ctx, repeat=repeat,
                                           follow=self._gift_follow(rule),
                                           video_opts=action_look,
                                           follow_video_opts=self._video_look_opts(rule, "follow_")):
                self._gift_last[cd_key] = time.time()
                return
            # 映射动作没配好：按通用兜底继续
        # 没命中映射（或映射动作没配好）统一走「未匹配礼物」动作；不触发就不播
        unmatched = getattr(self.cfg, "gift_unmatched", None)
        if unmatched is not None and str(getattr(unmatched, "type", "none") or "none") != "none":
            unmatched_text = str(getattr(unmatched, "text", "") or "")
            if str(getattr(unmatched, "type", "") or "") == "text" and not unmatched_text.strip():
                # 没填兜底文本时用「通用礼物话术」，老配置也能继续用
                lines = list(getattr(self.cfg.templates, "gift", []) or [])
                unmatched_text = pick(lines) if lines else ""
            await self._run_gift_action(
                str(getattr(unmatched, "type", "text") or "text"),
                unmatched_text,
                str(getattr(unmatched, "media", "") or ""),
                ctx,
            )

    def _gift_reply_on(self) -> bool:
        """「启用礼物回复」总开关：cfg.gift_options.enabled，缺省开（老配置不受影响）。"""
        opts = getattr(self.cfg, "gift_options", None)
        return bool(getattr(opts, "enabled", True))

    def _gift_jump_on(self) -> bool:
        """「礼物插队」全局开关：开了才抢占正在播的内容 / 切场景后立刻露出来。"""
        opts = getattr(self.cfg, "gift_options", None)
        return bool(getattr(opts, "jump_queue", False))

    def _gift_merge_on(self) -> bool:
        opts = getattr(self.cfg, "gift_options", None)
        return bool(getattr(opts, "merge_combo", False))

    async def _queue_gift_merge(self, event) -> None:
        """同一个人短时间连送同一礼物：取消上一条定时，累计数量后合成一条动作。

        累计的礼物数量只用于模板变量和「连续动作」的重复遍数：没配连续动作时，
        哪怕合并成「小心心 ×10」也只执行一次普通动作；配了才按颗数重复（受 max_repeat 约束）。
        """
        source = self._canon_source(getattr(event, "source", ""))
        key = (source, str(getattr(event, "user", "") or ""), self._gift_key(getattr(event, "gift_name", "")))
        prev = self._gift_merge.get(key) or {}
        total = int(prev.get("count") or 0) + int(getattr(event, "gift_count", 1) or 1)
        old = prev.get("task")
        if old is not None and not old.done():
            old.cancel()
        merged = SimpleNamespace(
            user=getattr(event, "user", "") or "",
            gift_name=getattr(event, "gift_name", "") or "",
            gift_count=total,
            source=source,
            kind=GIFT,
        )

        async def flush() -> None:
            await asyncio.sleep(1.2)
            self._gift_merge.pop(key, None)
            try:
                await self._dispatch_gift(merged)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("合并礼物播报失败：{}", exc)

        task = asyncio.create_task(flush())
        self._gift_merge[key] = {"count": total, "task": task}

