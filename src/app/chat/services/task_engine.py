# -*- coding: UTF-8 -*-
"""事件 → 播报的任务引擎。

一条弹幕进来，按固定顺序做判断，跟同类直播助手一致：
过滤开关 → 内容/用户名黑名单 → 关键词回复（命中就到此为止）→ AI 回复（叫弹幕、去重、批量）→ 入队。
礼物、关注、点赞、进场这些事件各自回落到「播报回复」目录里对应的文案。
"""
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
from src.core.events import CHAT, EMOJI, FANSCLUB, GIFT, LIKE, MEMBER, ONLINE_STATS, ROOM_STATS, SOCIAL, Outbound, bus
from src.core.metrics import metrics
from src.app.broadcast.services.broadcast_service import publish_reply
from src.app.library.services.library_service import keyword_rules, retrieve_knowledge
from src.app.video.services.video_sync import VIDEO_EXTS
from src.core.utils import pick, render_template



from src.app.chat.services.task_support import (
    AI_CONCURRENCY, FILTER_KEYS, KEYWORD_COMBO_WINDOW, MAX_AI_CONCURRENCY, _as_int, _rule_match,
)

from src.app.chat.services.task_keyword import TaskKeywordMixin
from src.app.chat.services.task_ai import TaskAIMixin
from src.app.chat.services.task_gift import TaskGiftMixin

class TaskEngine(TaskKeywordMixin, TaskAIMixin, TaskGiftMixin):
    def __init__(self, cfg, ai, broadcaster, video=None) -> None:
        self.cfg = cfg
        self.ai = ai
        self.broadcaster = broadcaster
        # 视频服务由 Runtime 注入（关键词/礼物动作的直接播放与切场景要用），
        # 避免服务层反向 import 全局 runtime 单例。
        self.video = video
        self._timer_task: asyncio.Task | None = None
        self._batch_task: asyncio.Task | None = None
        # (用户名, 真正发给模型的文本, 弹幕原文, 到达时间)——原文要单独留着，
        # 界面「AI 回复」列靠 meta["message"] 把回复贴回原来那一行；
        # 到达时间用来判断「这条回复生成出来时是不是已经过期」。
        self._pending: deque[tuple[str, str, str, float]] = deque(maxlen=50)
        self._pending_lock = asyncio.Lock()
        self._seen: deque[tuple[str, str, float]] = deque(maxlen=300)
        self._stats: dict[str, int] = {}
        self._started_at = 0.0
        self._viewers = 0          # 直播源上报的在线人数，供 {在线人数} 变量使用
        self._keyword_last: dict[tuple[str, str], float] = {}   # (关键词, 模式) → 上次回复时间
        self._keyword_user_last: dict[str, float] = {}          # 观众 → 上次关键词回复时间（同一用户冷却）
        # 关键词 → (上次命中时间, 连续第几条)：连续动作靠它判断「是不是接着又刷同一个词」。
        # 只要中间来了一条别的消息（没命中这个词）就清空——用户原话：「e 的时候不是 888，结束」。
        self._keyword_streak: dict[str, tuple[float, int]] = {}
        self._ai_last: float = 0.0                              # 上次 AI 回复成功时间，用于最小间隔
        # 在飞的 AI 回复任务（不阻塞事件链路，见 _launch_ai）
        self._ai_tasks: set[asyncio.Task] = set()
        self._reply_count: dict[tuple[str, str], list[float]] = {}  # (观众, 弹幕) → 近期回复时间戳
        # 观众 → 上次 AI 回复时间：选哪条弹幕说时，「最近刚回过这个人」要扣分
        self._user_last_reply: dict[str, float] = {}
        # 礼物映射的「每 N 个」计数：(来源, 礼物名) → 累计收到个数
        self._gift_counts: dict[tuple[str, str], int] = {}
        # 礼物映射的冷却：一条映射播过一次后记下时间，冷却内再收到这个礼物静默跳过
        # （2026-12 用户「礼物中也要像回复中一样增加冷却时间」，键和关键词冷却一样按「这条映射」）
        self._gift_last: dict[tuple[str, str, str], float] = {}
        # 「合并连击」：同一个人连送同一礼物时先攒一会儿，再合成一条动作；
        # 累计的数量只在配了「连续动作」时按颗数重复，没配时和收到 1 个一样只执行一次
        self._gift_merge: dict[tuple[str, str, str], dict[str, Any]] = {}

    # ── 生命周期 ──
    async def start(self) -> None:
        self._started_at = time.time()
        await self.start_timer()
        if self.cfg.ai_reply.batch.enabled and self._batch_task is None:
            self._batch_task = asyncio.create_task(self._batch_loop(), name="ai-batch")
        logger.info("事件任务引擎已启动")

    async def stop(self) -> None:
        await self.stop_timer()
        await self._cancel_ai()
        # 合并连击的定时器不归 _ai_tasks 管：停播之后它还会醒来把这一笔礼物动作播出去。
        # 文本会在 enqueue 里被「播报未开始」丢掉，视频却会绕开队列直接丢给绿幕窗口
        # （按 loop_video 一直循环）——用户看到的就是「停止直播后队列里没有它，画面还在放，
        # 重新开始直播它还在循环」。停播顺手把这些定时器掐掉（2026-12 用户报障）。
        for entry in list(self._gift_merge.values()):
            pending = entry.get("task") if isinstance(entry, dict) else None
            if pending is not None and not pending.done():
                pending.cancel()
        self._gift_merge.clear()
        task = self._batch_task
        self._batch_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    # ── 过滤 ──
    def filters_allow(self, kind: str) -> bool:
        key = FILTER_KEYS.get(kind)
        if not key:
            return True
        return bool(getattr(self.cfg.message_filters, key, True))

    def _bump(self, key: str) -> None:
        self._stats[key] = self._stats.get(key, 0) + 1

    # ── 事件入口 ──
    async def handle(self, event) -> None:
        if event is None:
            return
        self._bump(event.kind)
        # 收到的每类事件都落库（含被过滤掉的）：统计与历史重启后不丢。
        # record_event 只是 put_nowait 进后台写队列，不会阻塞事件循环。
        db.record_event(event)
        try:
            if event.kind == CHAT:
                await self._on_chat(event)
            elif event.kind == GIFT:
                await self._on_gift(event)
            elif event.kind == LIKE:
                await self._on_like(event)
            elif event.kind == MEMBER:
                await self._on_member(event)
            elif event.kind == SOCIAL:
                await self._on_social(event)
            elif event.kind == FANSCLUB:
                await self._on_fansclub(event)
            elif event.kind in (ROOM_STATS, ONLINE_STATS):
                await self._on_stats(event)
            elif event.kind == EMOJI:
                self._on_emoji(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("处理事件失败 {}: {}", event.kind, exc)

    # ── 弹幕 ──
    async def _on_chat(self, event) -> None:
        if not self.filters_allow(CHAT):
            return
        text = (event.content or "").strip()
        user = (event.user or "").strip()
        if not text:
            return
        reason = flt.event_filter_reason(self.cfg.ai_reply, event.kind, text, user)
        if reason == "content":
            self._bump("filtered_content")
            return
        if reason == "user":
            self._bump("filtered_user")
            return

        # 关键词优先，命中就由关键词自己回（文本走 TTS / 语音直接播素材 / 视频进绿幕窗口），
        # 这条弹幕**不再**交给 AI；只有一条关键词都没命中的才往下走 AI 回复。
        if await self._keyword_reply(text, user):
            return
        # 兜底：只剩表情 / 数字 / 符号的弹幕没有可接的内容，不送模型。
        # 正常路径上默认规则已经先挡掉了（内容过滤在关键词之前，见 filters 的默认表情规则）；
        # 这条管的是「主播自己改了规则、或者把表情那行删了」的情况，也是 [打call] 这种
        # 「中文字包在方括号里」的表情最难写正则盖住的那部分。2026-12-09 用户的例子：
        # 一条 [打call][打call][打call] 被 AI 回了句「这波打call我收到了」。
        if (flt.filters_enabled(self.cfg.ai_reply)
                and self.cfg.ai_reply.content_filter_enabled
                and flt.is_content_free(text)):
            self._bump("filtered_content")
            return
        if not self.cfg.ai_reply.enabled:
            return
        if self._duplicated(user, text):
            self._bump("deduped")
            return
        arrive_at = time.time()
        # 选哪条说：不是每条弹幕都值得调用模型。问句 / 粉丝 / 付费观众 / 刚回过的人
        # 分别加减分，低于门槛的直接跳过（计数 ai_low_score），把模型调用和播报时间
        # 留给更可能被回应的那几条。
        if not await self._passes_score(user, text, arrive_at):
            return
        await self._ai_reply(user, text, arrive_at)







    def _video_sync_enabled(self) -> bool:
        """音画同步开着才把视频塞进队列；关着就走文本兜底，别静默什么都不发生。"""
        video = self.video
        if video is None:
            return False
        conf = getattr(video, "conf", None)
        return conf is None or bool(getattr(conf, "enabled", True))

    async def _play_video_direct(self, target: Path, video_frame: str = "", video_trans: str = "none") -> bool:
        """不走播报队列，把视频直接交给绿幕窗口（关键词 / 礼物 / 事件动作）。

        video_frame / video_trans 是这条动作自己的显示方式 + 入场转场；空串 / none
        就是跟随全局、直接切（老调用方不传，行为不变）。

        2026-12 用户：「显示直播窗口，直接播放礼物了。但实时消息流中也没有礼物消息」——
        礼物在窗口关着时到达，视频状态却留在「正在放」；主播过几秒点「显示窗口」，
        看到的不是画布场景，而是那段补播的打赏视频，而消息流里根本查不到这一笔。
        所以窗口没开就不播：它没地方显示，留着状态只会坑下一次开窗。
        """
        video = self.video
        if video is None:
            return False
        online = getattr(video, "wall_online", None)
        if callable(online):
            try:
                if not online():
                    logger.info("绿幕窗口没开，这条视频不播（打开窗口时也不补播）：{}", Path(target).name)
                    return False
                # 窗口还在、只是被收起（Electron hide）：wall.js 不会起播，直接放只会让
                # 状态停在「正在放」直到超时（2026-12-23 用户现场：视频一直不播）
                visible = getattr(video, "wall_visible", None)
                if callable(visible) and not visible():
                    logger.info("直播窗口已隐藏，这条视频不播（先显示直播窗口再触发）：{}", Path(target).name)
                    return False
            except Exception as exc:  # noqa: BLE001 - 判定失败按在线处理，别把视频吞掉
                logger.debug("绿幕窗口在线判定失败（按在线继续）：{}", exc)
        try:
            # 先告诉视频服务「下一段视频的显示方式 / 转场」；老测试替身没有这个方法就跳过，
            # play() 的调用形态保持不变（不传新参数，免得打断现有的 fake）。
            setter = getattr(video, "set_next_video_look", None)
            if callable(setter):
                try:
                    setter(video_frame, video_trans)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("设置视频显示方式 / 转场失败（按默认继续）：{}", exc)
            return bool(await video.play(target, loop=False))
        except Exception as exc:  # noqa: BLE001 - 播不了交给调用方回退文本
            logger.warning("视频直接播放失败（{}）：{}", exc, Path(target).name)
            return False

    async def _switch_scene(self, ref: Any, source: str = "") -> dict[str, str] | None:
        """礼物动作里的「场景」类型：把直播间画面切到 ref 指定的场景（关键词回复的已下线）。

        成功返回 {"id": 场景id, "name": 场景名}；场景被删了 / 音画同步没起来返回 None，
        调用方按老规矩回退文本（别让「配了却没反应」变成静默失败）。
        不要求音画同步开着：切场景改的是配置里的当前场景，预览和窗口下一次读都会跟着换，
        关着的时候切过去，等主播打开窗口正好就是这一场。
        """
        video = self.video
        if video is None:
            logger.warning("要切场景（{}），但音画同步还没起来：{}", source or "动作", ref)
            return None
        try:
            sid = str(video.switch_scene(str(ref or "").strip(), source=source or "动作") or "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("切场景失败（{}）：{}", exc, ref)
            return None
        if not sid:
            logger.warning("要切的场景不存在（{}）：{}", source or "动作", ref)
            return None
        name = ""
        try:
            for one in video.scenes():
                if str(one.get("id") or "") == sid:
                    name = str(one.get("name") or "")
                    break
        except Exception:  # noqa: BLE001 - 只是取个名字，取不到不影响切换
            name = ""
        # 2026-12-25 用户：直播间里的素材 / 视频不能让场景切换等到播完。切完场景立刻打断
        # 正在播的那一条（或直接播放的视频 / 声音），新场景马上露出来。
        # 礼物「插队」全局开关关着时不抢，按正常队列走（关键词的开关在 Broadcast
        # _is_quick_action 里判；这里只写礼物场景）。
        broadcaster = getattr(self, "broadcaster", None)
        preempt = getattr(broadcaster, "preempt_current_playback", None)
        if callable(preempt) and self._gift_jump_on():
            try:
                await preempt("礼物切场景")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 抢占失败不影响场景已经切过去
                logger.debug("切场景时抢占播放失败（忽略）：{}", exc)
        return {"id": sid, "name": name}


    # 选哪条说：问句 / 求助 / 邀请语气的弹幕更容易被主播接住
    _QUESTION_RE = re.compile(
        r"[?？]|吗|呢|怎么|为什么|为啥|多少|哪|几|是不是|能不能|可不可以|有没有|如何|"
        r"什么|啥|可以吗|行吗|好不好|值不值|推荐|说说|讲讲|介绍|哪个|几天|几次|贵不贵"
    )




    # ── AI 回复的任务化 ──
    # 原来 _on_chat 里直接 await 模型：一条弹幕一次 1~3 秒往返，直播源的事件回调
    # 被这段 await 卡住，消息一多就整体排队（界面上的弹幕也跟着变慢）。现在只把
    # 请求丢进后台任务，事件链路立刻返回；停播跳过 / 在飞上限 / 待播上限三道闸
    # 把积压和模型调用量一起压住。










    # ── AI 即兴动作（事件 / 礼物 / 关键词共用） ──
    _AI_SYSTEM_DEFAULT = "你是直播间主播，语气自然、口语化。"
    # 即兴只生成一句 20 字左右的口播，但推理模型的 reasoning tokens 也算在 max_tokens 里：
    # 120 会被思考过程吃光（finish_reason=length、content 为空），于是即兴动作总是回落配置文本。
    # 给到 300 留出思考余量；配合下面的「不要输出思考过程」提示词，正常不会再出现空内容。
    _AI_IMPROVISE_MAX_TOKENS = 300







    _EVENT_AI_PROMPTS = {
        "enter": "用一句 20 字以内的中文欢迎新观众「{users}」进入直播间，口语化、像主播现场说话，不要解释、不要引号。",
        "follow": "用一句 20 字以内的中文感谢「{users}」关注直播间，口语化、像主播现场说话，不要解释、不要引号。",
        "like": "用一句 20 字以内的中文感谢「{users}」点赞，口语化、像主播现场说话，不要解释、不要引号。",
        "fansclub": "用一句 20 字以内的中文感谢「{users}」加入或续费粉丝团，口语化、像主播现场说话，不要解释、不要引号。",
    }












    # ── 礼物 / 点赞 / 关注 / 进场 ──
    def _template_lines(self, kind: str) -> list[str]:
        """某类事件在 cfg.templates 里的有效行（去掉空白行，随机取的只会是能念的句子）。"""
        raw = list(getattr(self.cfg.templates, kind, []) or [])
        return [str(line).strip() for line in raw if str(line).strip()]

    def _has_event_content(self, kind: str) -> bool:
        """这一类事件有没有能播的内容：文本列表非空，或配了能播的素材。

        进场用它决定「照配置播」还是「列表/素材都空，让 AI 现写一句」。视频类型还要求音画同步开着，
        否则 `_broadcast` 会回退到文本、文本又是空的——那还不如交给 AI 写一句欢迎。
        """
        templates = getattr(self.cfg, "templates", None)
        if str(getattr(templates, kind + "_type", "") or "").strip().lower() == "ai":
            return True
        if self._template_lines(kind):
            return True
        found = self._event_media(kind)
        if found is None:
            return False
        return found[0] != "video" or self._video_sync_enabled()

    def _event_media(self, kind: str) -> tuple[str, Path] | None:
        """事件播报配的素材：返回 (类型 audio|video, 绝对路径)；没配 / 配坏返回 None。

        2026-12-05 用户：进场 / 关注 / 点赞 / 随机插播 也要像关键词回复一样能选文本 / 音频 / 视频。
        配置在 cfg.templates.<kind>_type / <kind>_media（kind = enter / follow / like / timer），
        media 是相对 DATA_DIR 的路径。路径和类型对不上（比如选了视频却挂了音频）时当没配，
        由调用方回退到文本列表——别静默什么都不播。
        """
        templates = getattr(self.cfg, "templates", None)
        if templates is None:
            return None
        media_type = str(getattr(templates, kind + "_type", "text") or "text").strip().lower()
        if media_type not in ("audio", "video"):
            return None
        media = str(getattr(templates, kind + "_media", "") or "").strip()
        if not media:
            return None
        target = (DATA_DIR / media).resolve()
        root = DATA_DIR.resolve()
        if target == root or root not in target.parents or not target.is_file():
            logger.warning("事件播报（{}）的素材不存在或非法，回退文本：{}", kind, media)
            return None
        is_video = target.suffix.lower() in VIDEO_EXTS
        if media_type == "video" and not is_video:
            logger.warning("事件播报（{}）选的是视频，但素材不是视频文件，回退文本：{}", kind, media)
            return None
        if media_type == "audio" and is_video:
            logger.warning("事件播报（{}）选的是音频，但素材是视频文件，回退文本：{}", kind, media)
            return None
        return media_type, target

    async def _broadcast_media(self, kind: str, category: str, ctx: dict[str, Any], source: str) -> bool:
        """按事件配的类型播素材；没配 / 播不了返回 False，让调用方走文本列表。

        视频和关键词回复 / 礼物动作同一套规则：音频播报没开始时队列不会消费，视频窗口是独立的，
        直接交给音画同步；音画同步关着就回退文本，避免「配了却一点反应都没有」。
        """
        found = self._event_media(kind)
        if found is None:
            return False
        media_type, target = found
        meta = dict(ctx)
        meta["path"] = str(target)
        if media_type == "video":
            if not self._video_sync_enabled():
                logger.warning("事件播报（{}）配了视频，但音画同步没启用，回退文本：{}", kind, target.name)
                return False
            meta["video"] = True
            if not self.broadcaster.running:
                if await self._play_video_direct(target):
                    # 没走队列也要回链：直播源页这一行的「AI 回复」列显示「视频回复」
                    publish_reply(Outbound(
                        category=category,
                        text=target.stem or kind,
                        source=source,
                        meta=meta,
                    ))
                    self._bump(category)
                    logger.info("音频播报未开始，事件视频直接播放：{}", target.name)
                    return True
                logger.warning("事件视频没能直接播放（窗口没开？），回退文本：{}", target.name)
                return False
            ok = await self.broadcaster.enqueue(Outbound(
                category=category,
                text=target.stem or kind,
                source=source,
                meta=meta,
            ))
        else:
            meta["audio"] = target.name
            ok = await self.broadcaster.enqueue(Outbound(
                category=category,
                text=target.stem or kind,
                source=source,
                meta=meta,
            ))
        if ok:
            self._bump(category)
        return ok

    async def _broadcast(self, kind: str, category: str, ctx: dict[str, Any], source: str) -> None:
        # 2026-12 用户要求去掉「文件列表 / 播报内容」：事件话术统一读 cfg.templates，
        # 由「礼物管理」tab 编辑；随机插播读 templates.timer（页面右侧的插播列表）。
        # 多行 = 多句候选，每次事件随机取一条（pick 在下面 render 时调用）。
        # 2026-12-05：这一类的类型选成音频 / 视频时先播素材；没配素材才走文本列表。
        ctx = dict(ctx)
        if self._viewers > 0:
            # 有真实人数才补，否则留空让 render_template 用默认值（默认值里其他变量不能被空串覆盖）
            ctx.setdefault("在线人数", str(self._viewers))
        templates = getattr(self.cfg, "templates", None)
        if str(getattr(templates, kind + "_type", "") or "").strip().lower() == "ai":
            # AI 即兴：配置的文本列表作为提示词参考 + 失败回退，文字仍过出站过滤
            lines = self._template_lines(kind)
            fallback = [render_template(line, ctx) for line in lines]
            prompt = self._event_ai_prompt(kind, ctx, fallback)
            await self._launch_ai_action(category, source, dict(ctx), prompt, fallback,
                                         bump=category, name="ai-" + kind)
            return
        if await self._broadcast_media(kind, category, ctx, source):
            return
        lines = self._template_lines(kind)
        if not lines:
            return
        body = render_template(pick(lines), ctx)
        ok = await self.broadcaster.enqueue(Outbound(category=category, text=body, source=source, meta=ctx))
        if ok:
            self._bump(category)

    # 礼物名清洗：抖音有的消息会带「玫瑰 ×3」这种数量后缀
    _GIFT_COUNT_SUFFIX = re.compile(r"\s*[×xX*]\s*\d{1,6}\s*$")
    _GIFT_EDGES = " \t\r\n【】[]「」『』()（）<>《》"
    _GIFT_PLACEHOLDERS = {"", "礼物", "未知礼物", "未知", "-"}


    _SOURCE_ALIAS = {"douyin_web": "douyin", "kspdd": "kuaishou"}





    # 连击重复次数的硬上限（兜底）：单条映射自己的上限在 cfg.gift_rules[].max_repeat，
    # 默认 20、界面上在「连续动作」弹窗里配；这里只防配置写坏（比如手改成 999）。
    GIFT_COMPOSE_MAX_REPEAT = 50


















    async def _on_like(self, event) -> None:
        if not self.filters_allow(LIKE):
            return
        # 2026-11-29 用户：点赞播报有自己的开关（和「收不收点赞事件」的过滤分开）
        if not bool(getattr(self.cfg.broadcast, "like_enabled", True)):
            return
        # 播报停着 / 点赞被抑制：这条注定在 enqueue 里被丢掉，别先拼模板算素材。
        if not bool(getattr(self.broadcaster, "running", True)):
            return
        suppressed = getattr(self.broadcaster, "suppressed", None)
        if callable(suppressed) and "like" in (suppressed() or []):
            return
        # 冷却先判：抖音点赞一秒几十个，每个都往下走会被解析素材、拼模板、算渲染，
        # 最后在 broadcast 的 enqueue 里按 min_interval（默认 60 秒）丢掉，纯白干。
        ok = getattr(self.broadcaster, "_interval_ok", None)
        if callable(ok) and not ok("like"):
            self._bump("like_cooldown")
            logger.debug("点赞播报冷却中，跳过")
            return
        # user 是给「实时消息流」的 AI 回复列用的原始用户名（不填默认的「家人」）：
        # 那一列按事件类型 + 用户名把播报贴回对应行，填了「家人」就对不上真实用户名。
        ctx = {"用户名": event.user or "家人", "user": event.user or ""}
        await self._broadcast("like", "like", ctx, "like")

    async def _ai_event_broadcast(self, category: str, ctx: dict[str, Any], prompt: str,
                                  fallback_kind: str, source: str) -> None:
        """进场欢迎 / 粉丝团用 AI 现写一句；AI 不可用时回落到 cfg.templates 的兜底文案。

        事件回调本身不能 await 模型（会卡住弹幕链路），调用方用 create_task 起后台任务。
        统一走 _ai_improvise（人设兼容 callable）与 _ai_action_enqueue（过出站过滤）。
        """
        text = ""
        try:
            text = await self._ai_improvise(prompt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - AI 失败不能让欢迎/粉丝团整条丢
            logger.warning("{} AI 生成失败，回落模板：{}", category, exc)
        if text and await self._ai_action_enqueue(category, source, dict(ctx), text, bump=category):
            return
        # 生成失败 / 空内容 / 被过滤 / 队列拒收：统一回落模板文案
        await self._broadcast(fallback_kind, category, ctx, source)

    async def _on_member(self, event) -> None:
        if not self.filters_allow(MEMBER):
            return
        if not bool(getattr(self.cfg.broadcast, "welcome_enabled", True)):
            return
        ctx = {"用户名": event.user or "家人", "user": event.user or ""}
        # 2026-11-29 用户：「进场 / 点赞 / 关注」都按页签里填的列表随机播一条。
        # 以前这里是无条件先问 AI 现写，用户在「进场」里填的多行文案永远轮不到
        # （AI 只要没报错就不会走模板兜底）。现在列表里有内容就以列表为准；
        # 只有列表被清空时才让 AI 现写一句。
        # 2026-12-05：进场选了音频 / 视频时也算「配了内容」——素材优先，别让 AI 抢在前面。
        if self._has_event_content("enter") or self.ai is None:
            await self._broadcast("enter", "welcome", ctx, "enter")
            return
        prompt = (
            "用一句 20 字以内的中文欢迎新观众「{u}」进入直播间，口语化、像主播现场说话，"
            "不要解释、不要引号。".format(u=ctx["用户名"])
        )
        if not self._launch_ai_task(
                self._ai_event_task("welcome", ctx, prompt, "enter", "enter"), "ai-welcome"):
            # 并发满了就走模板：进场欢迎不能因为 AI 挤不进去就静默消失
            await self._broadcast("enter", "welcome", ctx, "enter")

    async def _on_social(self, event) -> None:
        if not self.filters_allow(SOCIAL):
            return
        if not bool(getattr(self.cfg.broadcast, "follow_enabled", True)):
            return
        ctx = {"用户名": event.user or "家人", "user": event.user or ""}
        await self._broadcast("follow", "follow", ctx, "follow")

    async def _on_fansclub(self, event) -> None:
        """粉丝团（点亮/续费粉丝团灯牌）：与进场同构，内容以页签配置为准，清空时 AI 现写。"""
        if not self.filters_allow(FANSCLUB):
            return
        if not bool(getattr(self.cfg.broadcast, "fansclub_enabled", True)):
            return
        ctx = {"用户名": event.user or "家人", "user": event.user or ""}
        # 和进场一样：页签里配了文案 / 素材（或类型是 AI）就以配置为准；
        # 只有列表清空且是 text 时才让 AI 现写一句。
        if self._has_event_content("fansclub") or self.ai is None:
            await self._broadcast("fansclub", "fansclub", ctx, "fansclub")
            return
        prompt = self._event_ai_prompt("fansclub", ctx, [])
        if not self._launch_ai_task(
                self._ai_event_task("fansclub", ctx, prompt, "fansclub", "fansclub"), "ai-fansclub"):
            await self._broadcast("fansclub", "fansclub", ctx, "fansclub")

    def reset_viewers(self) -> None:
        """清掉上一条直播源留下的在线人数。

        换平台 / 停采集时必须调：协议直连（抖音）根本不发 online_stats，
        网页源也要等下一次统计才有数；不清零的话界面和 {在线人数} 变量会一直
        挂着上一条源（最常见是「演示数据」）的数字，主播看到的是一条假人数。
        """
        if self._viewers:
            logger.info(f"在线人数已清零（之前 {self._viewers}）")
        self._viewers = 0

    async def _on_stats(self, event) -> None:
        """房间统计 / 在线人数：只记录，不直接出声（靠 {在线人数} 变量参与其它播报）。"""
        if not self.filters_allow(event.kind):
            return
        if event.kind == ONLINE_STATS:
            count = _as_int((event.raw or {}).get("online") or event.content)
            if count > 0:
                self._viewers = count
            self._bump("online")
        else:
            self._bump("room_stats")

    def _on_emoji(self, event) -> None:
        """表情消息：只在开启时计数，不播报。"""
        if not self.filters_allow(EMOJI):
            return
        self._bump("emoji")

    # ── 定时播报 ──
    async def start_timer(self) -> None:
        if self._timer_task is not None:
            return
        self._timer_task = asyncio.create_task(self._timer_loop(), name="timer-broadcast")
        logger.info("定时播报任务已启动")

    async def stop_timer(self) -> None:
        task = self._timer_task
        self._timer_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            logger.info("定时播报任务已停止")

    async def _timer_loop(self) -> None:
        """随机插播：开关与间隔都实时读配置，界面上改完立刻生效，不用重启。"""
        while True:
            conf = self.cfg.broadcast.timer
            # 界面提示「填 0 = 不限」：最小填 0 只留 5 秒安全下限，最大填 0 即不额外随机（按最小等）
            low = max(5.0, float(conf.min_interval or 0))
            high = max(low, float(conf.max_interval or 0))
            target = random.uniform(low, high)
            waited = 0.0
            while waited < target:
                await asyncio.sleep(1.0)
                waited += 1.0
                conf = self.cfg.broadcast.timer
                low = max(5.0, float(conf.min_interval or 0))
                high = max(low, float(conf.max_interval or 0))
                # 间隔被调小不必等满旧值；调大最小间隔也要跟着等够
                target = max(low, min(target, high))
            if not self.cfg.broadcast.random_insert_enabled:
                continue
            # 当前时间由 render_template 生成；这里不能塞空串，否则会把默认值覆盖成空白
            await self._broadcast("timer", "timer", {}, "timer")

    # ── 状态 ──
    def stats(self) -> dict[str, Any]:
        # counts 以本地数据库为准（事件 + 播报按类别合并），重启后历史仍在；
        # 过滤/去重/AI 失败这类只在本会话有意义的诊断计数再叠加进来。
        try:
            counts = db.counts()
        except Exception:  # pragma: no cover - 库坏了也要能报状态
            counts = {}
        for key, value in self._stats.items():
            if key in FILTER_KEYS:      # 事件类计数已入库，不重复累加
                counts.setdefault(key, int(value))
            else:
                counts[key] = counts.get(key, 0) + int(value)
        return {
            "running": self._timer_task is not None and not self._timer_task.done(),
            "counts": counts,
            "pending": len(self._pending),
            "aiInflight": len(self._ai_tasks),
            "keywords": len(list(self.cfg.keyword_rules) or keyword_rules()),
            "viewers": self._viewers,
            "uptime": round(time.time() - self._started_at, 1) if self._started_at else 0,
        }

