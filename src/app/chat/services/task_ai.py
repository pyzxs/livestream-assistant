# -*- coding: UTF-8 -*-
"""AI 回复调度、去重评分与批量任务（从 TaskEngine 拆出的方法组）。"""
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

class TaskAIMixin:
    def _duplicated(self, user: str, text: str) -> bool:
        conf = self.cfg.ai_reply.dedupe
        if not conf.enabled:
            return False
        window = max(1, int(conf.window or 60))
        now = time.time()
        for old_user, old_text, ts in self._seen:
            if old_user == user and old_text == text and (now - ts) < window:
                return True
        self._seen.append((user, text, now))
        return False

    async def _chat_score(self, user: str, text: str, now: float | None = None) -> float:
        """给一条弹幕打分：问句 / 粉丝 / 付费 / 最近是否回过。读档案走 to_thread 不阻塞事件链。"""
        conf = self.cfg.ai_reply
        now = time.time() if now is None else now
        score = 0.0
        if self._QUESTION_RE.search(text or ""):
            score += float(getattr(conf, "score_question", 0.0) or 0.0)
        profile = None
        if user:
            try:
                profile = await asyncio.to_thread(db.fan_find, user)
            except Exception as exc:  # noqa: BLE001 - 档案读不到就当没有
                logger.debug("读取观众档案失败（评分按无档案算）：{}", exc)
        if isinstance(profile, dict):
            is_fan = bool(profile.get("fansclubCount") or profile.get("memberCount")
                          or profile.get("socialCount") or profile.get("tags"))
            is_paid = int(profile.get("giftCount") or 0) > 0
            if is_fan:
                score += float(getattr(conf, "score_fan", 0.0) or 0.0)
            if is_paid:
                score += float(getattr(conf, "score_paid", 0.0) or 0.0)
        window = max(1.0, float(getattr(conf, "score_recent_window", 120.0) or 120.0))
        last = float(self._user_last_reply.get(user, 0.0) or 0.0)
        if last and (now - last) < window:
            score += float(getattr(conf, "score_recent", 0.0) or 0.0)
        return score

    async def _passes_score(self, user: str, text: str, now: float | None = None) -> bool:
        conf = self.cfg.ai_reply
        # 配置模型里默认开启；老测试的 SimpleNamespace 没有这个字段，缺省不开
        if not bool(getattr(conf, "score_enabled", False)):
            return True
        try:
            threshold = float(getattr(conf, "score_threshold", 1.0) or 0.0)
        except (TypeError, ValueError):
            threshold = 1.0
        if threshold <= 0:
            return True
        try:
            score = await self._chat_score(user, text, now)
        except Exception as exc:  # noqa: BLE001 - 评分出错就照旧回复，别把回复链断掉
            logger.debug("弹幕评分失败（按通过处理）：{}", exc)
            return True
        if score >= threshold:
            return True
        self._bump("ai_low_score")
        logger.debug("弹幕评分 {:.1f} 低于门槛 {:.1f}，先不回：{}", score, threshold, text[:24])
        return False

    async def _ai_reply(self, user: str, text: str, arrive_at: float | None = None) -> None:
        original = text          # 弹幕原文：加上「称呼」前缀后仍按原文回填界面
        arrive_at = time.time() if arrive_at is None else float(arrive_at)
        calling = self.cfg.ai_reply.calling
        if calling.enabled and user:
            try:
                prefix = render_template(calling.template or "{用户名}刚才说{聊天内容}",
                                        {"用户名": user, "聊天内容": text})
                if prefix and random.randint(1, 100) <= max(1, min(100, int(calling.probability or 100))):
                    text = f"{prefix}。{text}" if text else prefix
            except Exception:
                pass

        if self.cfg.ai_reply.batch.enabled:
            async with self._pending_lock:
                self._pending.append((user, text, original, arrive_at))
            # 开关是运行中随时可勾的（界面即时保存），消费者必须懒启动：
            # 只在 start() 里建任务的话，勾上之后每条弹幕都只进 _pending、一个字都不念。
            self._ensure_batch_task()
            return
        self._launch_ai(user, text, original, arrive_at)

    def _ai_cap(self) -> int:
        """待播上限：队列里已经有这么多条 AI 回复没念，就先不调用模型。"""
        try:
            return max(0, int(getattr(self.cfg.ai_reply, "max_pending", 3) or 0))
        except (TypeError, ValueError):
            return 3

    def _ai_backlog(self) -> int:
        fn = getattr(self.broadcaster, "pending_replies", None)
        if not callable(fn):
            return 0
        try:
            return int(fn())
        except Exception:  # noqa: BLE001 - 查询积压失败不该拦住回复
            return 0

    def _ai_concurrency(self) -> int:
        """同时在飞的模型请求上限：单模型 2 条；多模型轮询时按通道数放宽（最多 4）。

        轮询本身只是「换个人问」，不提并发的话请求还是一条接一条排队，速度不会有变化。
        """
        try:
            count = len(self.cfg.ai.pool_entries())
        except Exception:  # noqa: BLE001 - 配置异常不该拦住回复
            count = 0
        return min(MAX_AI_CONCURRENCY, max(AI_CONCURRENCY, count)) if count else AI_CONCURRENCY

    def _ai_budget(self) -> float:
        """AI 回复从弹幕到开播的预算（秒）：ai_reply.max_age 优先，<=0 回落 broadcast.max_wait；
        两者都 <=0 表示不设上限。"""
        try:
            budget = float(getattr(self.cfg.ai_reply, "max_age", 0.0) or 0.0)
        except (TypeError, ValueError):
            budget = 0.0
        if budget > 0:
            return budget
        try:
            return max(0.0, float(getattr(getattr(self.cfg, "broadcast", None), "max_wait", 0.0) or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _ai_expired(self, arrive_at: float, now: float | None = None) -> bool:
        """这条回复从弹幕到达算起是不是已经超过预算（超了就再也不该出声）。"""
        if not arrive_at:
            return False
        budget = self._ai_budget()
        if budget <= 0:
            return False
        now = time.time() if now is None else now
        return (now - float(arrive_at)) > budget

    def _launch_ai(self, user: str, text: str, original: str, arrive_at: float | None = None) -> bool:
        """把一次 AI 回复丢进后台任务；积压 / 并发满了就跳过这条弹幕。

        播报没在跑也照常生成：回复会当作「预览」推给直播平台页的 AI 回复列（不出声）。
        """
        if arrive_at and self._ai_expired(arrive_at):
            self._bump("ai_expired")
            logger.debug("这条弹幕已经等超过预算，不再调用模型：{}", text[:24])
            return True
        cap = self._ai_cap()
        backlog = self._ai_backlog()
        if cap and backlog >= cap:
            self._bump("ai_backlog")
            logger.debug("AI 回复已积压 {} 条（上限 {}），先不回：{}", backlog, cap, text[:24])
            return False
        if len(self._ai_tasks) >= self._ai_concurrency():
            self._bump("ai_busy")
            logger.debug("AI 请求已在跑 {} 条，跳过这条弹幕：{}", len(self._ai_tasks), text[:24])
            return False
        return self._launch_ai_task(self._ai_task(user, text, original, arrive_at), "ai-reply")

    def _launch_ai_batch(self, entries: list[tuple[str, str, str, float]]) -> bool:
        """把一批弹幕交给一次合并的模型调用（同样受待播 / 并发两道闸约束）。"""
        if not entries:
            return True
        now = time.time()
        fresh: list[tuple[str, str, str, float]] = []
        dropped = 0
        for entry in entries:
            arrive_at = float(entry[3] or 0.0) if len(entry) > 3 else 0.0
            if arrive_at and self._ai_expired(arrive_at, now):
                dropped += 1
                continue
            fresh.append((entry[0], entry[1], entry[2], arrive_at))
        for _ in range(dropped):
            self._bump("ai_expired")
        if not fresh:
            return True
        cap = self._ai_cap()
        backlog = self._ai_backlog()
        if cap and backlog >= cap:
            self._bump("ai_backlog")
            logger.debug("AI 回复已积压 {} 条（上限 {}），这批先不回", backlog, cap)
            return False
        if len(self._ai_tasks) >= self._ai_concurrency():
            self._bump("ai_busy")
            logger.debug("AI 请求已在跑 {} 条，这批先跳过", len(self._ai_tasks))
            return False
        return self._launch_ai_task(self._say_ai_batch(fresh), "ai-batch-reply")

    def _launch_ai_task(self, coro, name: str) -> bool:
        """把一段 AI 协程挂进 _ai_tasks：共用同一份并发上限，并随停播一起取消。

        弹幕回复、进场欢迎、粉丝团感谢以前各写各的——后两者直接 create_task 且不登记，
        热门间几十人同时进场就把并发槽全占满，真正的弹幕回复只能被丢掉；停播后
        这些任务还在飞，还会继续往队列里塞欢迎语。现在统一从这里出去。
        """
        if len(self._ai_tasks) >= self._ai_concurrency():
            self._bump("ai_busy")
            logger.debug("AI 请求已在跑 {} 条，{} 改走模板/跳过", len(self._ai_tasks), name)
            coro.close()   # 没跑起来的协程要关掉，否则 asyncio 报 "never awaited"
            return False
        task = asyncio.create_task(coro, name=name)
        self._ai_tasks.add(task)
        task.add_done_callback(self._ai_tasks.discard)
        return True

    async def _ai_task(self, user: str, text: str, original: str,
                       arrive_at: float | None = None) -> None:
        try:
            await self._say_ai(user, text, original, arrive_at=arrive_at)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛进事件循环
            logger.exception("AI 回复任务失败：{}", exc)

    async def _ai_event_task(self, category: str, ctx: dict[str, Any], prompt: str,
                             fallback_kind: str, source: str) -> None:
        """进场 / 粉丝团「AI 现写一句」的外壳：异常不外抛，失败回落模板。"""
        try:
            await self._ai_event_broadcast(category, ctx, prompt, fallback_kind=fallback_kind,
                                           source=source)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛进事件循环
            logger.warning("{} AI 任务失败，回落模板：{}", category, exc)
            try:
                await self._broadcast(fallback_kind, category, ctx, source)
            except Exception as exc2:  # noqa: BLE001 - 回落也失败就算了，别再炸
                logger.debug("{} 回落模板也失败：{}", category, exc2)

    async def _ai_improvise(self, prompt: str) -> str:
        """让模型现场生成一句播报；不可用 / 空内容抛异常，由调用方回落配置文本。"""
        if self.ai is None:
            raise RuntimeError("AI 未配置")
        persona = getattr(self.ai, "persona_prompt", None)
        system = ""
        if callable(persona):
            try:
                system = str(persona() or "")
            except Exception:  # noqa: BLE001 - 人设读不到就用默认
                system = ""
        if not system:
            system = self._AI_SYSTEM_DEFAULT
        # 与 AIClient.system_prompt / generate_script 保持一致：deepseek 等服务商没有
        # 「关闭思考」请求参数，只能靠提示词约束 + 丢弃 reasoning_content 兜底，不写这句
        # 推理模型就会先输出一大段思考、把 max_tokens 耗完，content 为空。
        if bool(getattr(getattr(self.cfg, "ai", None), "disable_thinking", True)):
            system += "\n不要输出思考过程、推理步骤或自我分析，直接给结论。"
        text = await self.ai.chat(
            [{"role": "system", "content": system},
             {"role": "user", "content": prompt}],
            max_tokens=self._AI_IMPROVISE_MAX_TOKENS,
        )
        text = str(text or "").strip()
        if not text:
            raise RuntimeError("模型返回空内容")
        return text

    async def _ai_action_enqueue(self, category: str, source: str, meta: dict[str, Any],
                                 text: str, *, bump: str) -> bool:
        """AI 即兴动作的入队口：先过出站过滤，命中就不播；返回是否入队。"""
        hit = flt.check_output(self.cfg.ai_reply, text)
        if hit is not None:
            logger.warning("AI 即兴动作命中出站过滤规则（{}），已拦下不播报：{}", hit.raw, text[:80])
            self._bump("ai_blocked")
            return False
        ok = await self.broadcaster.enqueue(Outbound(category=category, text=text, source=source, meta=dict(meta)))
        if ok:
            self._bump(bump)
        return ok

    @staticmethod
    def _ai_fallback_line(fallback: list[str]) -> str:
        lines = [str(line).strip() for line in (fallback or []) if str(line).strip()]
        return pick(lines) if lines else ""

    async def _ai_action_run(self, category: str, source: str, meta: dict[str, Any],
                             prompt: str, fallback: list[str], *, bump: str) -> bool:
        """AI 即兴动作：生成成功后经统一入队口（含出站过滤）播报；失败回落配置文本。

        返回是否真的入队成功（过滤拦截 / 空文本 / 队列拒收都算 False），
        供礼物动作决定是否继续后续动作、关键词是否记冷却。
        """
        text = ""
        try:
            text = await self._ai_improvise(prompt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 失败回落文本，不能静默
            logger.warning("AI 即兴生成失败（{}），回落到配置文本：{}", category, exc)
        if text and await self._ai_action_enqueue(category, source, meta, text, bump=bump):
            return True
        body = self._ai_fallback_line(fallback)
        if not body:
            return False
        return await self._ai_action_enqueue(category, source, meta, body, bump=bump)

    async def _launch_ai_action(self, category: str, source: str, meta: dict[str, Any],
                                prompt: str, fallback: list[str], *, bump: str,
                                name: str = "ai-action") -> bool:
        """挂一条 AI 即兴任务；AI 不可用或并发已满时直接播配置文本（不能静默）。"""
        if self.ai is not None:
            coro = self._ai_action_run(category, source, meta, prompt, fallback, bump=bump)
            if self._launch_ai_task(coro, name):
                return True
        body = self._ai_fallback_line(fallback)
        if not body:
            return False
        return await self._ai_action_enqueue(category, source, meta, body, bump=bump)

    @staticmethod
    def _keyword_ai_prompt(rule: Any, message: str, user: str, fallback: list[str]) -> str:
        who = f"观众「{user}」" if user else "观众"
        base = (f"{who}在直播间说：「{message}」。请用一句 20 字以内的中文口语回复，"
                "像主播现场说话，不要解释、不要引号。")
        hint = pick([line for line in fallback if str(line).strip()]) if fallback else ""
        if hint:
            base += f"可以参考这句直播话术：{hint}"
        return base

    def _event_ai_prompt(self, kind: str, ctx: dict[str, Any], fallback: list[str]) -> str:
        name = str(ctx.get("用户名") or "观众").strip() or "观众"
        template = self._EVENT_AI_PROMPTS.get(
            kind,
            "用一句 20 字以内的中文做直播间随机插播（暖场、催关注、引导互动均可），"
            "口语化、像主播现场说话，不要解释、不要引号。",
        )
        prompt = template.replace("{users}", name)
        hint = pick([line for line in fallback if str(line).strip()]) if fallback else ""
        if hint:
            prompt += f"可以参考这句直播话术：{hint}"
        if self._viewers > 0:
            prompt += f"（当前在线 {self._viewers} 人）"
        return prompt

    @staticmethod
    def _gift_ai_prompt(text: str, ctx: dict[str, Any]) -> str:
        user = str(ctx.get("用户名") or "观众")
        gift = str(ctx.get("礼物名") or "礼物")
        count = str(ctx.get("礼物数量") or "1")
        prompt = (f"观众「{user}」送了「{gift}」×{count}。请用一句 20 字以内的中文感谢这位观众，"
                  "口语化、像主播现场说话，不要解释、不要引号。")
        hint = render_template(str(text or ""), ctx).strip()
        if hint:
            prompt += f"可以参考这句直播话术：{hint}"
        return prompt

    async def _cancel_ai(self) -> None:
        tasks = list(self._ai_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._ai_tasks.clear()

    async def drain_ai(self) -> None:
        """等所有在飞的 AI 回复结束（停播与测试用）。"""
        while self._ai_tasks:
            await asyncio.gather(*list(self._ai_tasks), return_exceptions=True)

    def _ai_throttled(self, user: str, text: str) -> bool:
        """冷却与「同一弹幕最多回复次数」：配置里的两个旋钮真正生效，命中就静默跳过并计数。"""
        conf = self.cfg.ai_reply
        now = time.time()
        cooldown = max(0.0, float(getattr(conf, "cooldown", 0) or 0))
        if cooldown > 0 and self._ai_last and (now - self._ai_last) < cooldown:
            self._bump("ai_cooldown")
            return True
        limit = int(getattr(conf, "max_reply_per_message", 1) or 0)
        if limit > 0:
            stamps = self._reply_stamps(user, text, now)
            if len(stamps) >= limit:
                self._bump("ai_throttled")
                return True
        return False

    def _reply_stamps(self, user: str, text: str, now: float | None = None) -> list[float]:
        """只留窗口内的回复时间戳，顺便回收过期键，避免字典无限长。"""
        now = time.time() if now is None else now
        window = max(1, int(self.cfg.ai_reply.dedupe.window or 60))
        stamps = [t for t in self._reply_count.get((user, text), []) if (now - t) < window]
        if len(self._reply_count) > 400:
            for key, value in list(self._reply_count.items()):
                if not any((now - t) < window for t in value):
                    self._reply_count.pop(key, None)
        return stamps

    def _mark_ai_reply(self, user: str, text: str) -> None:
        now = time.time()
        self._ai_last = now
        stamps = self._reply_stamps(user, text, now)
        stamps.append(now)
        self._reply_count[(user, text)] = stamps
        if user:
            self._user_last_reply[user] = now
        if len(self._user_last_reply) > 400:
            for key, value in list(self._user_last_reply.items()):
                if (now - float(value or 0.0)) > 3600.0:
                    self._user_last_reply.pop(key, None)

    async def _say_ai(self, user: str, text: str, note: str = "",
                      arrive_at: float | None = None, check_throttle: bool = True) -> None:
        if check_throttle and self._ai_throttled(user, text):
            return
        if arrive_at and self._ai_expired(arrive_at):
            # 在排队等模型之前就已经过了预算：不必再花一次模型调用
            self._bump("ai_expired")
            logger.debug("弹幕已超过回复预算，放弃生成：{}", text[:24])
            return
        # 先占住冷却位再发请求：AI_CONCURRENCY=2 会让两条请求几乎同时通过同一份 _ai_last，
        # 而 _ai_last 原来只在「成功入队后」才写（_mark_ai_reply），等于最该挡的并发涌入全放过去了。
        previous_ai_last = self._ai_last
        self._ai_last = time.time()
        ai_started = time.time()
        async def _fan() -> str:
            if not getattr(self.cfg.ai_reply, "fan_profile_enabled", True):
                return ""
            try:
                return str(await asyncio.to_thread(db.fan_context, user) or "")
            except Exception as exc:  # noqa: BLE001 - 档案是增强，读不到就当没有
                logger.debug("读取观众档案失败（已忽略）：{}", exc)
                return ""

        async def _knowledge() -> str:
            if not getattr(self.cfg.ai_reply, "knowledge_enabled", False):
                return ""
            try:
                return str(await asyncio.to_thread(
                    retrieve_knowledge, text,
                    int(getattr(self.cfg.ai_reply, "knowledge_top", 3) or 3),
                    int(getattr(self.cfg.ai_reply, "knowledge_max_chars", 800) or 800),
                ) or "")
            except Exception as exc:  # noqa: BLE001 - 知识检索是增强，失败当没有
                logger.debug("检索直播话术/知识失败（已忽略）：{}", exc)
                return ""

        # 2026-12 提速：观众档案和知识检索是两次独立的同步读库（各自 to_thread），
        # 以前串行等两次，现在并排跑，模型请求前少等一次读库。
        fan_profile, knowledge = await asyncio.gather(_fan(), _knowledge())
        kwargs: dict[str, Any] = {"max_chars": int(self.cfg.ai_reply.max_chars or 40)}
        reply_fn = self.ai.reply
        try:
            params = inspect.signature(reply_fn).parameters
            if fan_profile and "fan_profile" in params:
                kwargs["fan_profile"] = fan_profile
            if knowledge and "knowledge" in params:
                kwargs["knowledge"] = knowledge
            reply = await reply_fn(user, text, **kwargs)
            try:
                metrics.observe("ai", max(0.0, time.time() - ai_started) * 1000.0)
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:
            try:
                metrics.observe("ai", max(0.0, time.time() - ai_started) * 1000.0)
                metrics.inc("ai_failed")
            except Exception:  # noqa: BLE001
                pass
            # 失败原因交给 AIClient 统一记录，界面「AI 回复」页能直接看到，不再是纯静默
            self._ai_last = previous_ai_last     # 这条没念成：冷却位还回去，别把下一条也挡住
            logger.warning("AI 回复失败：{}", exc)
            note = getattr(self.ai, "note_error", None)
            if callable(note):
                note(exc)
            self._bump("ai_failed")
            return
        if not reply:
            return
        # 出站过滤：模型偶尔会输出联系方式/链接/导流话术，念出来就是直播事故 → 拦下不播
        hit = flt.check_output(self.cfg.ai_reply, reply)
        if hit is not None:
            logger.warning("AI 回复命中出站过滤规则（{}），已拦下不播报：{}", hit.raw, reply[:80])
            self._mark_ai_reply(user, text)
            self._bump("ai_blocked")
            bus.publish({
                "type": "reply",
                "id": "",
                "category": "ai_reply",
                "user": user,
                "message": note or text,
                "text": reply,
                "kind": "chat",
                "media": "text",
                "spoken": False,
                "blocked": hit.raw,
            })
            return
        # 生成完了再查一次预算：模型慢（或排队久）导致回复「晚到」时，这句话已经
        # 跟不上直播节奏了——直接作废，不交给队列，更不允许之后再出声。
        if arrive_at and self._ai_expired(arrive_at):
            age = time.time() - float(arrive_at)
            budget = self._ai_budget()
            logger.info("AI 回复生成太晚（已等 {:.1f} 秒 > 预算 {:.1f} 秒），作废不播报：{}",
                        age, budget, reply[:40])
            self._mark_ai_reply(user, text)
            self._bump("ai_expired")
            bus.publish({
                "type": "reply",
                "id": "",
                "category": "ai_reply",
                "user": user,
                "message": note or text,
                "text": reply,
                "kind": "chat",
                "media": "text",
                "spoken": False,
                "expired": True,
            })
            return
        used = getattr(self.ai, "last_used", None) or {}
        meta = {"user": user, "message": note or text}
        if used.get("model"):
            # 队列「刚进来」那一段显示的大模型服务商 / 模型名
            meta["ai_model"] = str(used.get("model") or "")
            meta["ai_provider"] = str(used.get("provider") or "")
        if arrive_at:
            meta["arrive_at"] = float(arrive_at)
            budget = self._ai_budget()
            if budget > 0:
                meta["max_age"] = budget
        item = Outbound(
            category="ai_reply",
            text=reply,
            source="ai",
            meta=meta,
        )
        running = bool(getattr(self.broadcaster, "running", True))
        ok = await self.broadcaster.enqueue(item) if running else False
        if ok:
            self._mark_ai_reply(user, text)
            self._bump("ai_reply")
            return
        # 播报没开始、队列已满、被抑制……只要模型已经回了，就把回复文本推到
        # 「AI 回复」列做预览（spoken=false）。否则界面只看到用户提问、
        # 回复列一片空白，主播会以为 AI 没回。
        self._mark_ai_reply(user, text)
        self._bump("ai_preview" if not running else "ai_not_spoken")
        bus.publish({
            "type": "reply",
            "id": item.id,
            "category": "ai_reply",
            "user": user,
            "message": note or text,
            "text": reply,
            "kind": "chat",
            "media": "text",
            "spoken": False,
        })

    async def _say_ai_batch(self, entries: list[tuple[str, str, str, float]]) -> None:
        """把同一批弹幕合并成一次模型调用，再逐条校验 / 入队。

        合并只省模型往返：回复仍是一条弹幕一句话，各自走出站过滤与 enqueue，
        队列的优先级、老化、发言权仲裁对每一句都照旧生效。
        """
        if not entries:
            return
        conf = self.cfg.ai_reply
        now = time.time()
        cooldown = max(0.0, float(getattr(conf, "cooldown", 0) or 0))
        if cooldown > 0 and self._ai_last and (now - self._ai_last) < cooldown:
            self._bump("ai_cooldown")
            return
        limit = int(getattr(conf, "max_reply_per_message", 1) or 0)
        kept: list[tuple[str, str, str, float]] = []
        for user, text, original, arrive_at in entries:
            if limit > 0 and len(self._reply_stamps(user, text, now)) >= limit:
                self._bump("ai_throttled")
                continue
            if arrive_at and self._ai_expired(arrive_at, now):
                self._bump("ai_expired")
                continue
            kept.append((user, text, original, arrive_at))
        if not kept:
            return
        previous_ai_last = self._ai_last
        self._ai_last = time.time()
        fan_enabled = bool(getattr(conf, "fan_profile_enabled", True))

        async def _profile(user: str) -> str:
            if not fan_enabled or not user:
                return ""
            try:
                return str(await asyncio.to_thread(db.fan_context, user) or "")
            except Exception as exc:  # noqa: BLE001 - 档案是增强，读不到就当没有
                logger.debug("读取观众档案失败（已忽略）：{}", exc)
                return ""

        profiles = await asyncio.gather(*[_profile(user) for user, _t, _o, _a in kept])
        max_chars = int(getattr(conf, "max_chars", 40) or 40)
        items = [
            {"user": user, "content": text, "fan_profile": profile}
            for (user, text, _original, _arrive), profile in zip(kept, profiles)
        ]
        batch_fn = getattr(self.ai, "reply_batch", None)
        replies: list[str] = []
        if callable(batch_fn):
            try:
                params = inspect.signature(batch_fn).parameters
                kwargs: dict[str, Any] = {"max_chars": max_chars} if "max_chars" in params else {}
                batch_started = time.time()
                replies = [str(one or "") for one in (await batch_fn(items, **kwargs) or [])]
                try:
                    metrics.observe("ai", max(0.0, time.time() - batch_started) * 1000.0)
                    metrics.inc("ai_batch", max(1, len(kept)))
                except Exception:  # noqa: BLE001
                    pass
            except Exception as exc:  # noqa: BLE001 - 合并失败不能丢回复，回落逐条
                logger.warning("合并 AI 回复失败，回落逐条：{}", exc)
                note = getattr(self.ai, "note_error", None)
                if callable(note):
                    note(exc)
                self._bump("ai_failed")
                self._ai_last = previous_ai_last
                for user, text, original, arrive_at in kept:
                    await self._say_ai(user, text, original, arrive_at=arrive_at,
                                       check_throttle=False)
                return
        if not any(replies):
            self._ai_last = previous_ai_last
            for user, text, original, arrive_at in kept:
                await self._say_ai(user, text, original, arrive_at=arrive_at,
                                   check_throttle=False)
            return
        used = getattr(self.ai, "last_used", None) or {}
        for idx, (user, text, original, arrive_at) in enumerate(kept):
            reply = replies[idx].strip() if idx < len(replies) else ""
            if not reply:
                # 模型漏了这一条（格式没对齐）：单独补一条，保证不漏回复
                if arrive_at and self._ai_expired(arrive_at):
                    self._bump("ai_expired")
                    continue
                await self._say_ai(user, text, original, arrive_at=arrive_at,
                                   check_throttle=False)
                continue
            if arrive_at and self._ai_expired(arrive_at):
                age = time.time() - float(arrive_at)
                logger.info("AI 回复生成太晚（已等 {:.1f} 秒 > 预算 {:.1f} 秒），作废不播报：{}",
                            age, self._ai_budget(), reply[:40])
                self._mark_ai_reply(user, text)
                self._bump("ai_expired")
                bus.publish({
                    "type": "reply", "id": "", "category": "ai_reply", "user": user,
                    "message": original or text, "text": reply, "kind": "chat",
                    "media": "text", "spoken": False, "expired": True,
                })
                continue
            hit = flt.check_output(conf, reply)
            if hit is not None:
                logger.warning("AI 回复命中出站过滤规则（{}），已拦下不播报：{}", hit.raw, reply[:80])
                self._mark_ai_reply(user, text)
                self._bump("ai_blocked")
                bus.publish({
                    "type": "reply", "id": "", "category": "ai_reply", "user": user,
                    "message": original or text, "text": reply, "kind": "chat",
                    "media": "text", "spoken": False, "blocked": hit.raw,
                })
                continue
            meta = {"user": user, "message": original or text}
            if used.get("model"):
                meta["ai_model"] = str(used.get("model") or "")
                meta["ai_provider"] = str(used.get("provider") or "")
            if arrive_at:
                meta["arrive_at"] = arrive_at
                budget = self._ai_budget()
                if budget > 0:
                    meta["max_age"] = budget
            item = Outbound(category="ai_reply", text=reply, source="ai", meta=meta)
            running = bool(getattr(self.broadcaster, "running", True))
            ok = await self.broadcaster.enqueue(item) if running else False
            if ok:
                self._mark_ai_reply(user, text)
                self._bump("ai_reply")
                continue
            self._mark_ai_reply(user, text)
            self._bump("ai_preview" if not running else "ai_not_spoken")
            bus.publish({
                "type": "reply", "id": item.id, "category": "ai_reply", "user": user,
                "message": original or text, "text": reply, "kind": "chat",
                "media": "text", "spoken": False,
            })

    def _ensure_batch_task(self) -> None:
        """批量回复的消费者懒启动（开播时批量还没开 → 运行中勾上也能立刻生效）。"""
        if self._batch_task is None or self._batch_task.done():
            self._batch_task = asyncio.create_task(self._batch_loop(), name="ai-batch")

    async def _batch_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(max(0.5, float(self.cfg.ai_reply.batch.interval or 3.0)))
                conf = self.cfg.ai_reply.batch
                if not conf.enabled:
                    # 关掉批量回复：把已经攒下的弹幕交回逐条回复，别让它们永远躺在队列里
                    async with self._pending_lock:
                        left = [self._pending.popleft() for _ in range(len(self._pending))]
                    for entry in left:
                        self._launch_ai(*entry)
                    if left:
                        logger.info("批量回复已关闭，队里剩下的 {} 条改走逐条回复", len(left))
                    self._batch_task = None
                    return
                async with self._pending_lock:
                    batch = [self._pending.popleft() for _ in range(min(len(self._pending),
                                                                        max(1, int(conf.batch_size or 3))))]
                if not batch:
                    continue
                # 真正的合并：一批弹幕只发一次模型请求（ai.reply_batch）。
                # 模型客户端没有批量接口时保持旧行为，逐条走 _launch_ai。
                if callable(getattr(self.ai, "reply_batch", None)):
                    if not self._launch_ai_batch(batch):
                        async with self._pending_lock:
                            for entry in reversed(batch):
                                self._pending.appendleft(entry)
                else:
                    for entry in batch:
                        if not self._launch_ai(*entry):
                            async with self._pending_lock:
                                self._pending.appendleft(entry)
                            break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                # 这个循环是 create_task 起的后台任务：任何一次未处理的异常都会让
                # 「合并播报」永久停摆（以后所有 AI 回复都单独念，不再合并），
                # 而界面上没有任何提示。这里必须自己兜住，睡一觉继续转。
                logger.warning("合并播报循环出错，稍后继续：{}", exc)
                await asyncio.sleep(1.0)

