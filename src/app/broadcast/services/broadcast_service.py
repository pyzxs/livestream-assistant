# -*- coding: UTF-8 -*-
"""播报调度器：所有出声都从这里排队出去。

三条硬规矩（播报调度不变量）：
1. 谁想出声就 Broadcaster.enqueue(Outbound(...))，不许绕过它直接调播放器；
2. 优先级来自 config.audio.priority[category]，队列是「优先级堆 + 先进先出」；
3. 同类播报有最小间隔、同一句话 60 秒内不重复，避免刷屏。

**预取（prefetch）**：一条还在播的时候，就把队列里的下一条先合成好。这条的
``state`` 会先变成 ``requesting``（界面「请求中」），合成完变成 ``ready``（「请求完成」，
wav 已在 ``meta["ready_wav"]``），播完立刻接上，不用再等一次 TTS 往返。
TTS 往返通常 0.5~3 秒，正好藏在上一句的播放时间里——这是「说完马上接下句」的关键。
"""
from __future__ import annotations

import asyncio
import heapq
import itertools
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from src.app.video.services.video_sync import VIDEO_EXTS
from src.config import AUDIO_CACHE_DIR
from src.core import db
from src.utils.audio.mic import mic as default_mic
from src.utils.audio.player import convert_to_wav
from src.core.events import Outbound, bus
from src.core.metrics import metrics
from src.core.utils import render_template


from src.app.broadcast.services.broadcast_support import (
    CHANNEL_WAIT_TIMEOUT, CJK_GAP, DIGITAL_SESSION_GRACE, DIGITAL_SESSION_RETRY, HISTORY_SIZE,
    IDLE_WAIT, INTERVAL_KEYS, MAX_QUEUE, PREFETCH_RETRY_DELAY, PREVIEW_LOCK_WAIT,
    REPEAT_EXEMPT, REPEAT_WINDOW, REPLY_KINDS, STATE_DIGITAL, STATE_DIGITAL_READY, STATE_DONE,
    STATE_ERROR, STATE_PLAYING, STATE_QUEUED, STATE_READY, STATE_REQUESTING,
    VIDEO_NO_WALL_TIMEOUT, VIDEO_WAIT_TIMEOUT, WALL_HIDDEN_GRACE, SPEAK_REPLY, SPEAK_SCRIPT,
    _REPLY_CATEGORIES, SpeakingToken, _RegistryChannel, _cap_list, publish_reply, speak_kind,
)

from src.app.broadcast.services.broadcast_channel import BroadcastChannelMixin
from src.app.broadcast.services.broadcast_delivery import BroadcastDeliveryMixin
from src.app.broadcast.services.broadcast_queue import BroadcastQueueMixin

class Broadcaster(BroadcastChannelMixin, BroadcastDeliveryMixin, BroadcastQueueMixin):
    def __init__(self, cfg, tts, player, video=None, mic_monitor=None, dh=None) -> None:
        self.cfg = cfg
        # 跨主机 worker 注册中心（第四步）：None 时只用本机 cfg.tts.channels
        self.registry = None
        self.cache_store = None
        self._registry_channels_cache: list[Any] = []
        self.tts = tts
        self.player = player
        self.video = video
        # 绿幕窗口在两条队列视频之间要保持上一帧（不闪回直播间底图）：它能问队列
        # 「下一个要播的是不是视频」。见 queue_next_is_video / VideoSync.wall_state。
        if video is not None and hasattr(video, "set_queue_next_video_probe"):
            video.set_queue_next_video_probe(self.queue_next_is_video)
        self.mic = mic_monitor or default_mic
        # 数字人（LiveTalking）：开着时这条播报的声音由它出，本机播放器让开
        self.dh = dh
        # 音频 / 视频两条独立队列，同一时间只跑一条；切换时另一条保留。
        self.mode = "audio"
        self._heaps: dict[str, list[tuple[int, int, Outbound]]] = {"audio": [], "video": []}
        self._seq = itertools.count()
        self._lock = asyncio.Lock()
        # 播放互斥：队列循环和「测试播报 / 试听」的即时播放共用这一把锁，
        # 同一时间只允许一条真正出声（2026-12 用户：队列里只能有一行「播放中」；
        # 以前连点「测试播报」会几条同时 play_now，声音叠在一起、队列同时亮好几行）。
        self._play_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._running = False
        # 队列暂停（2026-12 用户：「暂停播报/继续播报是停止队列，和开始/停止直播无关」）：
        # 只挡 _loop 取新条目，播报器本身仍算 running，顶部「开始/停止直播」不受影响。
        self._paused = False
        # 主循环的唤醒事件（入队 / 继续队列时 set）：空队列时不再 20Hz 轮询，
        # 新条目也能在入队那一刻立刻被取走（见 _loop 与 IDLE_WAIT）。
        self._wake = asyncio.Event()
        self._current: dict[str, Any] | None = None
        # 当前这一条的投递子任务（_loop 里 create_task）。2026-12-25：关键词 / 礼物来了要能单独
        # 把「正在播的那一条」掐掉，所以不能直接 await 在 _loop 自己的栈上——取消子任务后
        # 主循环继续跑，下一轮就弹出抢占的那条。
        self._deliver_task: asyncio.Task | None = None
        self._deliver_item: Outbound | None = None
        # 数字人预热（Vidu 建会话）挂在后台和 TTS 同时跑，停播时统一取消
        self._prewarm_tasks: set[asyncio.Task] = set()
        # 预取：播放当前条目时提前合成队列里的下几条（条数由 tts.prefetch 控制，1~3）。
        # 多个任务可以并行打到 MOSS 的不同端口 / 不同引擎，合成时间互相重叠。
        self._prefetch_tasks: dict[int, asyncio.Task] = {}
        self._prefetch_items: dict[int, Outbound] = {}
        # 预取任务占用的通道：任务被「还没开始跑就取消」时 finally 不会执行，
        # 必须靠 done_callback 从这里兜底释放，否则通道会永远显示占用、播报卡死。
        self._prefetch_channels: dict[int, tuple[str, bool]] = {}
        self._dropped = 0
        self._played = 0
        # 连续播报失败计数：TTS 全挂时用来退避，也用来压住 traceback 刷屏（见 _log_failure）
        self._fail_streak = 0
        # TTS 通道池：请求时才领取「空闲通道」，合成结束立刻释放（不再入队时轮询分配）。
        # 值是这条通道当前已占用的并发数（上限见 TTSChannel.concurrency，默认 1）。
        self._channel_busy: dict[str, int] = {}
        # 每条通道最近一次被占用/失败的时间：同优先级时优先用更久没用过的（LRU）
        self._channel_last_used: dict[str, float] = {}
        # 当前条目在等空闲通道时置真，预取让路，避免预取把刚空出来的通道又抢走
        self._channel_waiter = False
        # 有通道被释放就 set：等通道的条目在这里睡着，不再 20Hz 轮询（以前 30 秒空转 600 次）
        self._channel_event = asyncio.Event()
        # 上一次「等数字人会话超时」的时间：短时间内别再为每条播报白等（见 DIGITAL_SESSION_RETRY）
        self._session_miss_at = 0.0
        # 被抑制的播报类型（Outbound.category）：命中就丢弃，主播想临时闭嘴不用整场停播
        self._suppressed: set[str] = set()
        self._last_by_category: dict[str, float] = {}
        self._recent: deque[tuple[str, float]] = deque(maxlen=200)
        self.history: deque[dict[str, Any]] = deque(maxlen=HISTORY_SIZE)
        # 当前发言权（同一时刻只有一个条目持有它，见 SpeakingToken）
        self._speech_token: SpeakingToken | None = None

    @property
    def _heap(self) -> list[tuple[int, int, Outbound]]:
        return self._heaps[self.mode]

    @property
    def queue_size(self) -> int:
        """当前队列里还排着几条（话术轮播的背压判断用，别为它去算整份 status()）。"""
        return len(self._heap)

    # ── 生命周期 ──
    async def start(self, mode: str = "audio") -> None:
        if self._running:
            return
        # 新一场开播先把上一场可能残留的画面收掉（2026-12 用户：「停止直播后再点开始直播，
        # 打赏送的视频播报一直循环」）。绿幕窗口里的 <video> 只要 src 还挂着，
        # 窗口一露出来就会被 resumeAllAfterShow 从 0 秒接着放；这里先推一次 playing=false，
        # 窗口立刻清掉上一条，新一场从干净画面开始。
        await self._stop_video("开播前")
        self.mode = "video" if str(mode).lower() == "video" else "audio"
        # 换队列后旧的播报冷却 / 去重记录不应继续压新队列
        self._last_by_category.clear()
        self._recent.clear()
        self._running = True
        self._paused = False
        self._task = asyncio.create_task(self._loop(), name="broadcaster")
        logger.info("播报队列已启动")

    async def stop(self) -> None:
        self._running = False
        self._paused = False
        self._cancel_prefetch()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        # 停播时投递子任务可能还没收完（防御性再 cancel 一次，别留下孤儿任务）
        child = self._deliver_task
        if child is not None and not child.done():
            child.cancel()
            try:
                await child
            except BaseException:
                pass
        self._deliver_task = None
        self._deliver_item = None
        self.player.stop()
        # 「停止直播」= 整场收工：画面上正在放的那条视频（礼物 / 关键词 / 数字人缓存片）也要一起收。
        # 以前这里只停队列和本机播放器，绿幕窗口的 <video> 继续按 loop_video 循环；
        # 再点「开始直播」窗口一露出来就被 resumeAllAfterShow 从 0 秒接着放，
        # 表现就是「停止直播后队列里已经没有它了，重新开播却一直循环」（2026-12 用户报障）。
        await self._stop_video("停播")
        self._speech_token = None
        for task in list(self._prewarm_tasks):
            if not task.done():
                task.cancel()
        self._prewarm_tasks.clear()
        if self.dh is not None:
            try:
                await self.dh.interrupt()
            except Exception as exc:  # pragma: no cover
                logger.debug("停播时打断数字人失败：{}", exc)
        # 停播后队列保留，但不能继续显示「播放中」：当前条目清空，剩下的回到排队中。
        # 否则界面一边写「已停止」，队列一边还写着「播放中」，会让人以为停播后还在念。
        self._current = None
        # 停播时也要把「这一条是哪一类播报」清掉：否则窗口会按最后一条的类别一直藏着数字人
        self._note_speaking_kind("")
        for _prio, _seq, item in self._heap:
            if item.state in (STATE_PLAYING, STATE_READY, STATE_REQUESTING,
                              STATE_DIGITAL, STATE_DIGITAL_READY):
                item.state = STATE_QUEUED
        logger.info("播报队列已停止")

    # 2026-12-25 用户：关键词回复 / 礼物动作来了就「快速切换」，不能等直播间正在播的内容
    # （视频 / 话术 / 回复 / 数字人）播完。两条一起保证：
    #   1) 入队时把本条打上 meta["preempt"]，_pop 优先弹它；
    #   2) 当前投递子任务直接取消（见 enqueue / _loop），音频、画面、数字人一起让位。
    # 只认这两类（随机插播 / 进场等事件仍按原队列走）；动作是文本 / 音频 / 视频 / 场景都一样抢。
    # 而且要各自的全局「插队」开关开着：关键词看 keyword_options.jump_queue，礼物看
    # gift_options.jump_queue（2026-12-25 用户：「关键词也要像礼品增加一个全局开关……插队就会
    # 快速切换，要不走正常的队列」）。开关关着时就算正在播视频也不打断，老老实实排队。
    QUICK_CATEGORIES = frozenset({"keyword_reply", "gift"})

    def _keyword_jump(self) -> bool:
        opts = getattr(self.cfg, "keyword_options", None)
        return bool(getattr(opts, "jump_queue", False))

    def _is_quick_action(self, item: Outbound) -> bool:
        """这条是不是「来了就快速切换」的关键词回复 / 礼物动作（按键类别看各自的插队开关）。"""
        if item is None:
            return False
        category = str(getattr(item, "category", "") or "")
        if category == "keyword_reply":
            return self._keyword_jump()
        if category == "gift":
            return self._gift_jump()
        return False

    def _wall_visible_now(self) -> bool:
        """绿幕窗口现在能不能出画面（没有窗口 / 窗口藏着 / 判定失败按「不能」）。"""
        video = self.video
        if video is None:
            return False
        visible = getattr(video, "wall_visible", None)
        if not callable(visible):
            return True          # 老替身 / 单测没这个判定：按可以出画面处理
        try:
            return bool(visible())
        except Exception:  # noqa: BLE001 - 判定失败按不能出画面处理，别乱停当前内容
            return False

    def _video_playing_now(self) -> bool:
        """绿幕窗口此刻是不是真在放一段视频（窗口藏着 / 不在时不算）。"""
        video = self.video
        if video is None:
            return False
        try:
            if not bool(getattr(video, "playing", False)):
                return False
        except Exception:  # noqa: BLE001
            return False
        return self._wall_visible_now()

    def _has_active_delivery(self) -> bool:
        """队列此刻是不是正在投递一条（投递子任务还没结束）。"""
        task = getattr(self, "_deliver_task", None)
        return task is not None and not task.done()

    async def _preempt_current_video(self, expected_seq: int | None = None) -> None:
        """队列没在播、但绿幕窗口还挂着一段视频（直接播放走的是另一条路）：把它收掉。"""
        video = self.video
        if video is None:
            return
        try:
            if not self._video_playing_now():
                return
            if expected_seq is not None and getattr(video, "_seq", None) != expected_seq:
                # 已经换片了（可能新动作已经接上）：别把新画面误停
                return
            stop_video = getattr(video, "stop", None)
            if callable(stop_video):
                await stop_video()
            logger.info("新来的关键词 / 礼物动作抢占画面，已停掉正在放的视频")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 抢画面失败不能把新动作吞掉
            logger.debug("抢占视频画面失败（继续播新动作）：{}", exc)

    async def _silence_playback(self, force_dh: bool = False) -> None:
        """把此刻可能还在响 / 还在放的东西一起停掉：本机播放器、绿幕视频、数字人实时口播。

        这里一律无条件 stop 播放器和视频：取消投递子任务时它的 finally 已经把 playing 置假，
        但本机播放线程 / 数字人引擎可能还在出声，按状态判断会漏停（2026-12-25）。
        数字人默认只在它报告正在口播时 hush；被取消的那条强制 hush（force_dh）。
        """
        player = getattr(self, "player", None)
        stop_player = getattr(player, "stop", None)
        if callable(stop_player):
            try:
                stop_player()
            except Exception as exc:  # noqa: BLE001
                logger.debug("停本机播放器失败：{}", exc)
        video = self.video
        stop_video = getattr(video, "stop", None)
        if callable(stop_video):
            try:
                await stop_video()
            except Exception as exc:  # noqa: BLE001
                logger.debug("停视频失败：{}", exc)
        dh = self.dh
        if dh is not None and (force_dh or bool(getattr(dh, "speaking", False))):
            hush = getattr(dh, "hush", None)
            try:
                if callable(hush):
                    await hush()
                else:
                    await dh.interrupt()
            except Exception as exc:  # noqa: BLE001
                logger.debug("让数字人闭嘴失败：{}", exc)

    async def preempt_current_playback(self, reason: str = "") -> None:
        """直接动作（比如礼物切场景）要立刻露出来：取消正在播的那条、停掉直接播放的内容。

        切场景 / 切画面这类动作不走播报队列，以前直播间里正在放视频或正在念话术时，它们要等
        当前那条播完才看得见。现在先打断当前投递（_loop 接住后收尾并继续下一轮），没有投递时
        就把直接播放的视频 / 本机声音 / 数字人一起停掉。
        """
        task = getattr(self, "_deliver_task", None)
        if task is not None and not task.done():
            task.cancel()
            logger.info("{}：打断正在播的条目，立刻切换", reason or "直接动作抢占")
            return
        await self._silence_playback()

    async def _handle_preempted(self, item: Outbound) -> None:
        """一条播报被更新来的关键词 / 礼物掐掉后的收尾：停声音 / 画面 / 数字人，标丢弃。

        投递子任务已经被 cancel（它的 finally 会释放 TTS 通道、停自己的视频），这里再兜住
        本机播放器 / 直接播放的视频 / 数字人实时口播，保证新动作开口前旧声音已经停下。
        """
        logger.info("关键词 / 礼物抢占：打断上一条播报：{}", item.text[:24])
        await self._silence_playback(force_dh=True)
        item.state = "dropped"
        self._current = None
        self._note_speaking_kind("")
        bus.publish({"type": "play_dropped", "id": item.id, "item": item.to_dict(),
                     "reason": "preempted", "size": len(self._heap)})

    async def _stop_video(self, reason: str = "") -> None:
        """收掉绿幕窗口里正在放的视频（开播 / 停播都走这里，失败只记日志）。

        视频不是本机播放器：起播之后由 /wall 里的 <video> 自己解码、自己循环，
        队列这边不主动 stop 它就会一直放（loop_video 勾着时是永远循环）。
        """
        stop = getattr(self.video, "stop", None)
        if not callable(stop):
            return
        try:
            await stop()
        except Exception as exc:  # noqa: BLE001 - 收画面失败不能把开 / 停播带崩
            logger.debug("{}收画面失败：{}", reason or "", exc)

    @property
    def running(self) -> bool:
        return self._running

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def dropped(self) -> int:
        """被丢弃的播报条数（未开播 / 冷却 / 重复 / 超时 / 队列满）。心跳与 /status 用。"""
        return self._dropped

    def pause_queue(self) -> None:
        """只暂停队列取新条目，声音/直播状态都不动；点「继续队列」恢复。"""
        if not self._running:
            return
        self._paused = True
        logger.info("播报队列已暂停（当前这条念完就停）")

    def resume_queue(self) -> None:
        if not self._running:
            self._paused = False
            return
        self._paused = False
        # 叫醒在 _loop 里等 _wake 的协程：暂停期间入队的条目不用等 IDLE_WAIT 兜底超时
        self._wake.set()
        logger.info("播报队列已继续")

    # ── 播报前的文本准备 ──
    def _prepare_media(self, item: Outbound) -> None:
        """入队这一刻把文本收拾干净（只做一次）：抽出音画同步变量 + 替换模板变量。

        1. 话术里写的 {视频}（音画同步里的变量名）是「舞台提示」，不能念出来：
           抽出来记进 meta["video_vars"]，播到这一句时按它挑视频；
        2. 剩下的 {用户名}/{当前时间} 等占位符在这里换成真实内容。
           以前只有弹幕/礼物那条链路渲染（task_engine 自己调 render_template），
           话术轮播池里的占位符会被原样念出来。
        """
        if item is None:
            return
        meta = item.meta if item.meta is not None else {}
        item.meta = meta
        if meta.get("media_prepared"):
            return
        meta["media_prepared"] = True
        text = str(item.text or "")
        if not text:
            return
        rules = getattr(getattr(self.cfg, "video_sync", None), "rules", None) or []
        used: list[str] = []
        for rule in rules:
            var = str(getattr(rule, "variable", "") or "").strip()
            if not var:
                continue
            token = "{" + var + "}"
            if token not in text:
                continue
            text = text.replace(token, " ")
            if var not in used:
                used.append(var)
        if used:
            # 变量往往夹在词中间（「这款{视频}特别值」），抽掉后收拾空格和标点前的空白
            text = re.sub(r"[ \t]{2,}", " ", text)
            text = re.sub(r"[ \t]+([，。！？、；：,.!?;:）)])", r"\1", text)
            text = re.sub(CJK_GAP, "", text)
            text = text.strip()
            meta["video_vars"] = used
        ctx = {
            "用户名": meta.get("user") or meta.get("用户名") or "",
            "礼物名": meta.get("gift") or meta.get("礼物名") or "",
            "礼物数量": meta.get("礼物数量") or "",
            "聊天内容": meta.get("message") or meta.get("聊天内容") or "",
        }
        item.text = render_template(text, {k: str(v) for k, v in ctx.items() if str(v or "").strip()})

    # ── 入队 ──
    async def enqueue(self, item: Outbound, force: bool = False, hold: bool = False) -> bool:
        """把一条内容放进播报队列。

        force=True：手动试听/试播，播报没开始也要立刻出声（play_now）。
        hold=True：手动「插入队列表」，播报没开始就先在队列里排着，等点开始播报再按顺序播；
        两者都绕过间隔/重复抑制，且都不改动「播报中/已停止」状态。
        """
        if item is None:
            return False
        self._prepare_media(item)
        if not item.text.strip():
            return False
        if item.category in self._suppressed:
            # 抑制不占队列、不合成、也不报错：命中就直接丢，日志里留一句好排查
            self._dropped += 1
            logger.info("该类型播报已被抑制（{}），丢弃：{}", item.category, item.text[:24])
            return False
        priority = int(self.cfg.audio.priority.get(item.category, item.priority) or item.priority)
        item.priority = priority
        # 插队：礼物 / 关键词各自的全局开关开着时排到最前（只改堆里的排序，不改界面显示的优先级）。
        # 礼物顺手挤到关键词回复前面；关键词插队就是自己要最先播。关掉就是正常优先级。
        jump = ((item.category == "gift" and self._gift_jump())
                or (item.category == "keyword_reply" and self._keyword_jump()))
        queue_priority = max(priority, 100) if jump else priority
        manual = bool(force or hold)
        if manual:
            # 手动试听 / 插入队列：不参与「排队太久就跳过」，主播点的必须念
            item.meta["manual"] = True
        if not manual:
            # 给自动播报算好 deadline（弹幕到达时间 + 该类的年龄预算），入队时就已经过期的
            # 直接按超时丢弃——模型慢到十几秒才吐出来的回复不该再被念给观众听。
            self._assign_deadline(item)
            if self._expired(item):
                self._drop_expired(item)
                return False
        if not self._running:
            # 播报已停止：自动事件不再堆积（否则点开始时会一口气把攒下的旧消息全播一遍）；
            # 手动试听/试播（force=True）照旧立刻出声，但不改动「播报中/已停止」状态。
            # hold=True 是「插入队列」：不立刻出声，先排进堆里，等开始播报再播。
            if not manual:
                self._dropped += 1
                logger.debug("播报未开始，丢弃：{}", item.text[:24])
                return False
            if not hold:
                # 试听没播成（播放锁等超时）要如实回报，别让界面以为已经念了
                return await self.play_now(item)
        if not manual:
            if not self._interval_ok(item.category):
                self._dropped += 1
                logger.debug("跳过播报（{} 冷却中）：{}", item.category, item.text[:24])
                return False
            # 视频不是「重复说一句话」：同一段礼物视频连续触发要能反复播。
            # 这里只对文本做 60 秒去重，否则第二、三次礼物视频会被静默丢掉（只剩回退文本）。
            # 挂了素材（meta.path）的条目同理：进场 / 关注 / 点赞 / 随机插播选的音频文件，
            # 同一段音频在 60 秒内被两类事件用到时要照播，不能因为「文件名相同」被当成重复。
            if (item.category not in REPEAT_EXEMPT and not (item.meta or {}).get("video")
                    and not (item.meta or {}).get("path") and self._is_repeat(item.text)):
                self._dropped += 1
                logger.debug("跳过重复播报：{}", item.text[:24])
                return False
        # 入队这一刻先按当前配置定下这条的目标（引擎/音色/语速/音量/端点），
        # 后面缓存命中和通道分配都按这个目标走；再认「已经合成过的原文」成现成音频。
        self._ensure_tts_target(item)
        self._adopt_cached_audio(item)
        preempt = False
        preempt_task: asyncio.Task | None = None
        preempt_direct = False
        preempt_seq: int | None = None
        async with self._lock:
            if len(self._heap) >= MAX_QUEUE:
                victim = self._evict_for_gift(item) if item.category == "gift" and self._gift_jump() else None
                if victim is not None:
                    self._dropped += 1
                    self._drop_prefetch(victim)
                    logger.info("礼物插队：挤掉队尾关键词动作，播报礼物：{}", item.text[:24])
                    bus.publish({"type": "queue_removed", "id": victim.id, "item": victim.to_dict(),
                                 "size": len(self._heap), "reason": "gift_jump"})
                else:
                    self._dropped += 1
                    logger.warning("播报队列已满（{} 条），丢弃：{}", MAX_QUEUE, item.text[:24])
                    bus.publish({"type": "queue_full", "size": len(self._heap), "dropped": item.to_dict()})
                    return False
            # 2026-12-25 用户：关键词回复 / 礼物动作来了就要「快速切换」，不限定是视频。
            # 此刻队列正在投递一条、或绿幕窗口挂着一段视频时：给本条打上 preempt
            # （_pop 优先弹它），下面把正在播的那一条取消 / 把视频收掉。
            # 目标是视频但当前窗口出不了画面时，别为了它打断正在播的内容（放不出来更糟）。
            quick = bool(self._running and not self._paused and self._is_quick_action(item))
            target_ok = True
            if quick and (item.meta or {}).get("video"):
                target_ok = self._wall_visible_now()
            active = self._has_active_delivery()
            playing = self._video_playing_now()
            if quick and target_ok and (active or playing):
                item.meta["preempt"] = True
                preempt = True
                if active:
                    preempt_task = self._deliver_task
                else:
                    # 队列空闲、只是直接播放的视频还挂着：记住是哪一段，只停这一段
                    preempt_direct = True
                    preempt_seq = getattr(self.video, "_seq", None)
            heapq.heappush(self._heap, (-queue_priority, next(self._seq), item))
            if not manual:
                # 入队即占冷却位：同一波事件（尤其 AI 生成有几秒延迟）排队期间也不能再塞第二条，
                # 否则 _last_by_category 要等播完才更新，几条几乎同时的事件会一起穿过冷却。
                self._last_by_category[item.category] = time.time()
        # 叫醒主循环：空队列时它在 _wake 上睡着，不入队就永远醒不了（以前靠 50ms 轮询）。
        self._wake.set()
        try:
            (item.meta or {}).setdefault("enqueued_at", time.time())
        except Exception:  # noqa: BLE001
            pass
        self._recent.append((item.text, time.time()))
        try:
            # 可观测：弹幕/事件到「入队成功」这一段（chat 阶段）
            if not manual:
                metrics.inc("enqueued")
                metrics.observe("chat", max(0.0, time.time() - self._arrival_of(item)) * 1000.0)
        except Exception:  # noqa: BLE001
            pass
        bus.publish({"type": "queued", "item": item.to_dict(), "size": len(self._heap)})
        # Outbound.to_dict() 刻意不带 meta（队列接口只认 item 的字段），所以「回的是哪一条消息」
        # 单独推一条 reply：kind 是前端表格里要贴回的那一行（chat / member / social / like / gift /
        # fansclub），media 说明这条播报念的是文字还是音频 / 视频（界面显示「音频回复」「视频回复」）。
        publish_reply(item)
        # 入队这一刻就给队首发起预取（2026-12 用户「AI 回复还是有一秒卡顿」）。
        # 以前只在「某一条开始播」时才 _start_prefetch：AI 回复是模型 1~3 秒后才入队的，
        # 多半落在**前一条正在播**的途中，那一刻没人再预取它，于是一直躺到轮到自己才合成，
        # 那 1~2 秒的 TTS 往返就直接变成两条播报之间的空白（话术轮播是成批入队，
        # 队首早就绪，所以只有 AI 回复明显）。这里补一把：合成藏在当前这条的播放时间里。
        # 只在这一刻确实有播报在跑时补：队列空着的时候主循环 50ms 内就会把它取走并立即合成，
        # 预取反而会白占 TTS 通道（「入队不分配通道」这条约定也就不用动）。
        if self._running and self._current is not None:
            self._start_prefetch()
        if preempt:
            if preempt_task is not None and not preempt_task.done():
                # 正在投递的那一条单独取消：_loop 会接住取消、做收尾（停声音 / 画面 / 数字人），
                # 然后下一轮从堆里优先弹出本条。
                preempt_task.cancel()
            elif preempt_direct:
                # 队列没在播、只是直接播放的视频还挂着：收掉它
                await self._preempt_current_video(expected_seq=preempt_seq)
        return True

    # ── TTS 通道池 ──
















    # ── 抑制 ──
    def suppressed(self) -> list[str]:
        """当前被抑制的播报类型（排序返回，界面直接拿去回填开关）。"""
        return sorted(self._suppressed)

    def suppress(self, kinds: Any, enabled: bool = True) -> list[str]:
        """打开/关闭某几类播报的抑制，返回操作后的完整抑制列表。"""
        if isinstance(kinds, str):
            kinds = [kinds]
        wanted = {str(k).strip() for k in (kinds or []) if str(k).strip()}
        if enabled:
            added = wanted - self._suppressed
            self._suppressed |= wanted
            if added:
                logger.info("已抑制播报类型：{}", "/".join(sorted(added)))
        else:
            removed = wanted & self._suppressed
            self._suppressed -= wanted
            if removed:
                logger.info("已恢复播报类型：{}", "/".join(sorted(removed)))
        kinds_now = self.suppressed()
        bus.publish({"type": "suppressed", "kinds": kinds_now})
        return kinds_now

    async def play_now(self, item: Outbound) -> bool:
        """不进队列、立刻合成并播放：试听 /「测试播报」在播报停止时也要能出声。

        必须和队列循环共用 _play_lock：以前这里直接调 _deliver，播报正在进行时
        点试听就是两路音频同时出声（叠音），长视频播报时还会抢 TTS 通道。
        """
        self._prepare_media(item)
        self._ensure_tts_target(item)
        self._adopt_cached_audio(item)
        try:
            await asyncio.wait_for(self._play_lock.acquire(), timeout=PREVIEW_LOCK_WAIT)
        except asyncio.TimeoutError:
            logger.warning("试听先跳过：当前有播报正在播放（等了 {:.0f} 秒）", PREVIEW_LOCK_WAIT)
            bus.publish({"type": "play_error", "item": item.to_dict(),
                         "error": "当前有播报正在播放，稍后再试听"})
            return False
        token = await self._acquire_speech(item, kind="preview", reason="preview")
        try:
            # 锁已在本函数开头拿到：这里必须走 _deliver_one，不能再调 _deliver——
            # _deliver 自己还会 async with self._play_lock，而 asyncio.Lock 不可重入，
            # 二次加锁会永久挂住（试听 /「测试播报」全都不出声，事件循环空转）。
            await self._deliver_one(item, token)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("即时播放失败：{}", exc)
            item.state = STATE_ERROR
            bus.publish({"type": "play_error", "item": item.to_dict(), "error": str(exc)})
            return False
        finally:
            self._release_speech(token)
            self._play_lock.release()

    def _gift_jump(self) -> bool:
        opts = getattr(self.cfg, "gift_options", None)
        return bool(getattr(opts, "jump_queue", False))

    def _evict_for_gift(self, item: Outbound) -> Outbound | None:
        """队列满时给礼物让位：挤掉优先级最低的一条关键词回复，返回被挤掉的条目。"""
        victims = [(i, entry) for i, entry in enumerate(self._heap)
                   if entry[2].category == "keyword_reply"]
        if not victims:
            return None
        # 堆里存的是 -priority：数值越大（越不负）优先级越低，正是队尾关键词
        idx, entry = max(victims, key=lambda pair: pair[1][0])
        victim = entry[2]
        self._heap.pop(idx)
        heapq.heapify(self._heap)
        return victim

    def _interval_ok(self, category: str) -> bool:
        key = INTERVAL_KEYS.get(category)
        if not key:
            return True
        conf = getattr(self.cfg.broadcast, key, None)
        if conf is None:
            return True
        min_interval = float(getattr(conf, "min_interval", 0) or 0)
        if min_interval <= 0:
            return True
        last = self._last_by_category.get(category, 0.0)
        return (time.time() - last) >= min_interval

    def _is_repeat(self, text: str) -> bool:
        now = time.time()
        for old, ts in self._recent:
            if old == text and (now - ts) < REPEAT_WINDOW:
                return True
        return False

    async def clear(self, reason: str = "手动清空") -> int:
        self._cancel_prefetch()
        async with self._lock:
            size = len(self._heap)
            self._heap.clear()
        if size:
            logger.info("已清空播报队列（{} 条）：{}", size, reason)
        bus.publish({"type": "queue_cleared", "size": 0, "reason": reason})
        return size

    async def remove(self, item_id: int, reason: str = "手动删除") -> bool:
        """按 Outbound.id 只删队列里的一条；正在播放的条目不在堆里，删不到。"""
        async with self._lock:
            index = next(
                (i for i, (_p, _s, it) in enumerate(self._heap) if it.id == item_id),
                None,
            )
            if index is None:
                return False
            item = self._heap.pop(index)[2]
            size = len(self._heap)
        # 删掉的正好是预取目标：把在飞的合成请求掐掉，别让它回到队列里
        self._drop_prefetch(item)
        logger.info("已从播报队列删除（剩 {} 条）：{}", size, item.text[:24])
        bus.publish({"type": "queue_removed", "id": item.id, "item": item.to_dict(),
                     "size": size, "reason": reason})
        return True

    def _drop_prefetch(self, item: Outbound) -> None:
        """把一个「已经离开队列」的条目的预取撤掉：任务、通道、界面状态一起收。

        被挤掉 / 被删掉的条目如果正预取着，不掐就会：合成结果落到一条永远不会播的
        条目上、白占一条 TTS 通道，队列里还可能留一行「已完成」的幽灵。cancel 之后
        _on_prefetch_done 这个 done_callback 会兜底释放通道。
        """
        if item is None:
            return
        item.meta["removed"] = True
        task = self._prefetch_tasks.pop(item.id, None)
        self._prefetch_items.pop(item.id, None)
        if task is not None and not task.done():
            task.cancel()

    def _pop(self) -> Outbound | None:
        if not self._heap:
            return None
        # 2026-12-25 用户：关键词回复 / 礼物动作来了就快速切换，不能排在别的待播后面。
        # 这种条目入队时打了 preempt（见 enqueue），弹堆时优先挑它；
        # 任意位置 pop 之后要 heapify 一次，否则堆序会被破坏。
        quick = [(i, entry) for i, entry in enumerate(self._heap)
                 if (entry[2].meta or {}).get("preempt")]
        if quick:
            idx, _ = min(quick, key=lambda pair: (pair[1][0], pair[1][1]))
            item = self._heap.pop(idx)[2]
            heapq.heapify(self._heap)
            if item.meta is not None:
                item.meta.pop("preempt", None)
            return item
        return heapq.heappop(self._heap)[2]

    def _peek_next(self) -> Outbound | None:
        """看一眼下一个会被 _pop 取走的条目（不弹出、不动 preempt 标记）。"""
        if not self._heap:
            return None
        quick = [(i, entry) for i, entry in enumerate(self._heap)
                 if (entry[2].meta or {}).get("preempt")]
        if quick:
            idx, _ = min(quick, key=lambda pair: (pair[1][0], pair[1][1]))
            return self._heap[idx][2]
        return self._heap[0][2]

    def queue_next_is_video(self) -> bool:
        """下一个要播的是不是视频 —— 绿幕窗口据此在两条队列视频之间保持上一帧。

        2026-12-25 用户：队列里多个关键词回复 / 礼物视频接连播放时，每条之间都会把
        覆盖层撤掉再盖回来，底下的初始画面闪一帧。这里只报「下一个还是视频」，
        窗口就留着上一段最后一帧等它接上；下一条是文本 / 音频（或队列空了）时照常回底图。
        """
        try:
            if not self._running or self._paused:
                return False
            item = self._peek_next()
            return item is not None and self._video_file(item) is not None
        except Exception:  # noqa: BLE001 - 探测失败按「没有」处理，别把窗口状态搞挂
            return False

    # ── 排队超时：互动一多就跳过旧消息，别越念越旧 ──
    def _max_wait(self) -> float:
        try:
            return max(0.0, float(getattr(getattr(self.cfg, "broadcast", None), "max_wait", 0) or 0))
        except (TypeError, ValueError):
            return 0.0

    def _arrival_of(self, item: Outbound) -> float:
        """这条内容对应的「事件到达时间」：优先 meta.arrive_at（弹幕时间），否则 item.ts。"""
        meta = getattr(item, "meta", None) or {}
        try:
            arrival = float(meta.get("arrive_at") or 0.0)
        except (TypeError, ValueError):
            arrival = 0.0
        if arrival <= 0:
            arrival = float(getattr(item, "ts", 0) or 0)
        return arrival

    def _budget_for(self, item: Outbound) -> float:
        """这条内容的年龄预算（秒）：meta.max_age 优先，0/缺省回落到 broadcast.max_wait。"""
        meta = getattr(item, "meta", None) or {}
        try:
            budget = float(meta.get("max_age") or 0.0)
        except (TypeError, ValueError):
            budget = 0.0
        if budget > 0:
            return budget
        return self._max_wait()

    def _assign_deadline(self, item: Outbound) -> None:
        """按「到达时间 + 年龄预算」给条目写 deadline；已有 deadline 或预算为 0 时不动。"""
        if item is None:
            return
        try:
            existing = float(getattr(item, "deadline", 0.0) or 0.0)
        except (TypeError, ValueError):
            existing = 0.0
        if existing > 0:
            return
        budget = self._budget_for(item)
        if budget <= 0:
            return
        try:
            item.deadline = self._arrival_of(item) + budget
        except Exception:  # noqa: BLE001 - 只读/替身对象写不进去时忽略
            pass

    def _expired(self, item: Outbound) -> bool:
        """这条自动播报是不是已经过了可播窗口（话术 / 素材 / 视频 / 手动播报永不超时）。

        优先用入队时算好的 deadline（从弹幕到达起算的绝对截止时刻，见 _assign_deadline）；
        老条目 / 测试替身没有 deadline 时退回原来的「item.ts + broadcast.max_wait」。
        """
        if item is None:
            return False
        if item.category in ("script", "file"):
            return False
        meta = item.meta or {}
        if meta.get("manual"):
            return False
        # 挂了视频 / 音频素材的条目（关键词回复视频、连续动作视频、进场素材…）等久了也必须播。
        # 队列里的视频是一条接一条播的，「一条十几秒」就超过 max_wait（默认 15 秒），
        # 后面的视频会全被当成「排太久」丢掉（2026-12 现场：关键词 888 连发视频只播了第一条）。
        if meta.get("video") or meta.get("path"):
            return False
        try:
            deadline = float(getattr(item, "deadline", 0.0) or 0.0)
        except (TypeError, ValueError):
            deadline = 0.0
        now = time.time()
        if deadline > 0:
            return now > deadline
        limit = self._max_wait()
        if limit <= 0:
            return False
        return (now - float(item.ts or 0)) > limit

    def _drop_expired(self, item: Outbound) -> None:
        item.state = "dropped"
        self._dropped += 1
        age = max(0.0, time.time() - self._arrival_of(item))
        try:
            metrics.inc("broadcast_dropped")
            metrics.inc("broadcast_dropped_expired")
            metrics.observe("queue", age * 1000.0)
        except Exception:  # noqa: BLE001
            pass
        logger.info("跳过排队过久的播报（{}，已等 {:.0f} 秒）：{}", item.category, age, item.text[:24])
        bus.publish({
            "type": "play_dropped",
            "id": item.id,
            "item": item.to_dict(),
            "reason": "expired",
            "wait": round(age, 1),
            "size": len(self._heap),
        })

    def pending_replies(self) -> int:
        """队列里还有多少条 AI 回复没出口（含正在念的那一条）。

        任务引擎拿它判断「还要不要为新弹幕调用模型」：弹幕速度远快于一句一句念的
        速度，不限量地回只会把队列越堆越长，最后念出来的是几分钟前的弹幕。
        """
        queued = sum(1 for _p, _s, it in self._heap if it.category == "ai_reply")
        current = self._current or {}
        return queued + (1 if str(current.get("category") or "") == "ai_reply" else 0)

    # ── 主循环 ──
    async def _loop(self) -> None:
        """取一条 → 播一条。队列空着 / 暂停时不轮询，睡在 _wake 上等人叫。

        **先 clear 再 pop**：入队是「先 push 进堆、再 set」，所以 clear 之后 pop 要么看到
        刚 push 的条目，要么说明堆本来就是空的；这时再等 _wake 也不会漏掉那次 set
        （它发生在 clear 之后 → 事件是 set 状态，wait 立刻返回）。以前空队列每 50ms 醒一次，
        新条目最多还要多等 50ms 才被取走；暂停时也一样 10Hz 空转。
        """
        while self._running:
            if self._paused:
                # 先等再 clear（不要先 clear 再等）：resume 的 set 万一落在「检查 paused」
                # 和 clear 之间也不会丢信号——醒来后重新走一遍循环顶部，paused 已经为假。
                await self._wake.wait()
                self._wake.clear()
                continue
            self._wake.clear()
            item = self._pop()
            if item is None:
                # IDLE_WAIT 只是兜底：正常入队会立刻 set，新条目不用再等半个轮询周期
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=IDLE_WAIT)
                except asyncio.TimeoutError:
                    pass
                continue
            if self._expired(item):
                # 互动太多时别再念几十秒前的：直接丢掉，跳到队列里更新的那条
                self._drop_expired(item)
                continue
            # 每条投递独立成一个子任务：关键词 / 礼物来了可以只取消这一条（见 enqueue），
            # 队列主循环继续跑，下一轮就弹出抢先的新条目（2026-12-25 用户：要快速切换）。
            deliver_task = asyncio.create_task(self._deliver(item), name="broadcast-deliver")
            self._deliver_task = deliver_task
            self._deliver_item = item
            preempted = False
            try:
                await deliver_task
                self._fail_streak = 0
            except asyncio.CancelledError:
                # 外层被取消（stop 停播）时把子任务也收掉；此时 _running 已为假，继续往外抛。
                if not deliver_task.done():
                    deliver_task.cancel()
                await asyncio.gather(deliver_task, return_exceptions=True)
                if not self._running:
                    raise
                # 投递子任务是被关键词 / 礼物取消的：收尾（停声音 / 画面 / 数字人），
                # 下一轮 _pop 会优先弹出带 preempt 标记的新条目。
                await self._handle_preempted(item)
                self._fail_streak = 0
                preempted = True
            except Exception as exc:
                self._fail_streak += 1
                self._log_failure(exc)
                item.state = STATE_ERROR
                # 失败也要把「当前条目」摘掉：不清的话界面停在最后一条上，
                # pending_replies() 还会一直多算一条 AI 回复。
                self._current = None
                bus.publish({"type": "play_error", "item": item.to_dict(), "error": str(exc)})
                if self._fail_streak >= 3:
                    # TTS 全挂时队列会一条接一条地失败：退一步，别把 CPU 和日志写满
                    await asyncio.sleep(1.0)
            finally:
                if self._deliver_task is deliver_task:
                    self._deliver_task = None
                    self._deliver_item = None
            # 队列已经空了就不必再睡：那点 gap 是两条播报之间的呼吸，不是空闲延迟；
            # 睡下去只会让「上一条刚念完就来的新条」白等一段。
            # 刚被关键词 / 礼物抢过的那一轮也不睡：新条目就在队首等着，越快切换越好。
            gap = max(0, int(getattr(self.cfg.audio, "gap_ms", 0) or 0)) / 1000.0
            if gap and self._heap and not preempted:
                await asyncio.sleep(gap)

    def _log_failure(self, exc: BaseException) -> None:
        """播报失败的日志策略：前 3 条给完整原因，之后每 10 条一条。

        以前是 logger.exception，每条失败都带 80 行 locals traceback（一天 900KB 日志），
        而写盘是同步的——失败反复出现时，日志 IO 本身就会把事件循环拖慢。
        完整堆栈只留一条 DEBUG，排查时调日志级别即可看到。
        """
        streak = self._fail_streak
        if streak <= 3 or streak % 10 == 0:
            logger.error("播报失败（连续第 {} 条）：{}", streak, exc)
            if streak == 1:
                logger.opt(exception=exc).debug("首条失败堆栈（DEBUG 级）")
        else:
            logger.debug("播报失败（连续第 {} 条）：{}", streak, exc)







    # ── 发言权：同一时刻只有持有令牌的那一条能出声 ──







    # ── 数字人 ──









    # ── 预取：播放这一条时，把下一条先合成好 ──























    # ── 状态 ──

