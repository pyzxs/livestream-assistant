# -*- coding: UTF-8 -*-
"""队列播报投递与数字人链路（从 Broadcaster 拆出的方法组）。"""
from __future__ import annotations

import asyncio
import heapq
import itertools
import re
import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.app.broadcast.services.broadcast_support import *  # noqa: F401,F403
from src.app.video.services.video_sync import VIDEO_EXTS
from src.config import AUDIO_CACHE_DIR
from src.core import db
from src.core.events import Outbound, bus
from src.core.metrics import metrics
from src.core.utils import render_template
from src.utils.audio.player import convert_to_wav

class BroadcastDeliveryMixin:
    def _video_file(self, item: Outbound) -> Path | None:
        """队列条目挂的是视频文件就返回路径：视频不走 TTS / 本机播放器，交给绿幕窗口。"""
        raw = str((item.meta or {}).get("path") or "").strip()
        if not raw:
            return None
        path = Path(raw)
        if path.suffix.lower() not in VIDEO_EXTS or not path.is_file():
            return None
        return path

    async def _deliver_video(self, item: Outbound, video: Path) -> None:
        """队列里的视频：起播 → 等窗口 ended / stop → 收画面回数字人 → 标记播完。

        短视频也按「一条一条」走队列：播完才轮到下一条，不会和后面的声音叠在一起。
        例外是关键词回复 / 礼物动作：入队时会取消正在播的那一条并排到最前（见 enqueue 的 preempt）。
        """
        if self.video is None:
            raise RuntimeError("音画同步播放器不可用，视频无法播放")
        video_started = time.time()
        # 窗口在不在、露没露出来决定要不要起播 / 等多久。
        # 2026-12-23 用户现场：直播窗口被收起（数字人预热留下的隐藏窗口还在心跳），队列视频
        # 照样进「视频播报中」——wall.js 的 WALL_HIDDEN 不起播，ended 永远不来，界面干等
        # 180 秒超时，后面的关键词回复全排到过期（日志里只有「音画同步播放」和一次超时）。
        # 窗口藏着就不播：快速失败并带上原因，队列立刻走下一条。
        online = self.video.wall_online()
        visible_fn = getattr(self.video, "wall_visible", None)
        if online and callable(visible_fn) and not visible_fn():
            # 窗口藏着：wall.js 会把播放按住到窗口露出来，所以先给它 WALL_HIDDEN_GRACE 秒
            # （墙的可见性每 10 秒对一次账 / 心跳 3 秒一次，12 秒够它把误判的隐藏修回来）。
            logger.info("直播窗口已隐藏，等窗口显示后播放：{}（最多等 {:.0f} 秒）",
                        video.name, WALL_HIDDEN_GRACE)
            deadline = time.monotonic() + WALL_HIDDEN_GRACE
            while time.monotonic() < deadline:
                await asyncio.sleep(0.25)
                if not self.video.wall_online() or visible_fn():
                    break
            if not self.video.wall_online():
                online = False
                raise RuntimeError(
                    "直播窗口还没开，视频没播：{}".format(video.name))
            if not visible_fn():
                raise RuntimeError(
                    "直播窗口已隐藏，视频没有画面：{}（先显示直播窗口，这条视频已跳过）".format(video.name))
        self._last_by_category[item.category] = time.time()
        self._set_current(item, STATE_READY)
        self._start_prefetch()
        self._note_speech_source("video")
        if not self._set_playing(item):
            return
        try:
            now_playing = time.time()
            metrics.observe("speak", max(0.0, now_playing - video_started) * 1000.0)
            metrics.observe("end_to_end", max(0.0, now_playing - self._arrival_of(item)) * 1000.0)
        except Exception:  # noqa: BLE001
            pass
        db.record_broadcast(time.time(), item.text, item.category, item.source)
        # 窗口在不在决定等多久：绿幕窗口没开时永远等不到 ended，以前一律空等 180 秒，
        # 然后把这条记成「播完」（礼物视频看起来播了、其实没画面）。现在没有心跳就快速失败。
        timeout = VIDEO_WAIT_TIMEOUT if online else VIDEO_NO_WALL_TIMEOUT
        try:
            # 这条关键词 / 礼物视频自己的显示方式 + 入场转场（meta 里由 TaskEngine 带上）。
            # 先调 setter 而不是给 play() 加参数：测试里的假视频只实现 play(video, loop, source)。
            look = item.meta or {}
            setter = getattr(self.video, "set_next_video_look", None)
            if callable(setter):
                try:
                    setter(look.get("video_frame") or "", look.get("video_trans") or "none")
                except Exception as exc:  # noqa: BLE001
                    logger.debug("设置视频显示方式 / 转场失败（按默认继续）：{}", exc)
            started = await self.video.play(video, loop=False, source="video")
            if not started:
                raise RuntimeError(f"视频起播失败：{video.name}")
            finished = await self.video.wait_done(timeout=timeout)
            if not finished:
                raise RuntimeError(
                    "视频没播完就收了画面（{} 秒内没等到绿幕窗口的结束信号{}）：{}".format(
                        int(timeout), "" if online else "；窗口没连上", video.name))
        finally:
            # ended 时窗口自己会调 /api/video/stop；这里再兜一次，保证画面一定回到数字人
            try:
                await self.video.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("视频播完收画面失败：{}", exc)
        item.state = STATE_DONE
        self._played += 1
        record = item.to_dict()
        record["video"] = str(video)
        record["volume"] = 1.0
        record["ts"] = time.time()
        self.history.append(record)
        self._current = None
        bus.publish({"type": "play_done", "item": record})
        logger.info("队列视频播完，已回到数字人画面：{}", video.name)

    def _digital_needs_session(self) -> bool:
        """这类数字人服务商在开播前有没有「会话」可等。

        离线渲染型（Duix / LatentSync / Sonic / EchoMimic / Hallo3 / AniPortrait）根本没有实时
        会话——DigitalHuman.session 对它们恒返回空串——等它只是白等满 _wait_digital_ready 的
        12 秒，然后每条播报都当失败丢掉（2026-12 实测：这类服务商开视频播报整场没有声音）。
        """
        dh = self.dh
        if dh is None:
            return False
        try:
            caps = dh.caps() or {}
        except Exception:  # noqa: BLE001 - 拿不到能力表就按「有会话」处理，保持老行为
            return True
        if caps.get("render"):
            # 离线渲染型没有实时会话，等它只是白等满 12 秒再把播报丢掉（2026-12 实测）
            return False
        # 云端（Vidu）走「说话时才建会话」：开播前根本没有 session 可等，等下去同样是白等。
        # 只有 transport=live（LiveTalking 系 / 自建同协议）才需要等绿幕窗口把会话连上。
        try:
            transport = str((dh.meta() or {}).get("transport") or "live").strip() or "live"
        except Exception:  # noqa: BLE001 - 拿不到元数据按 LiveTalking 处理，保持老行为
            transport = "live"
        return transport == "live"

    def _digital_session_ready(self) -> bool:
        """数字人（LiveTalking 系）现在有没有可用会话。读内存字段，不发网络请求。"""
        try:
            return (bool(getattr(self.dh, "enabled", False))
                    and bool(str(getattr(self.dh, "session", "") or "").strip()))
        except Exception:  # noqa: BLE001 - 读不到按没连上处理
            return False

    async def _wait_digital_ready(self, timeout: float = 12.0) -> bool:
        """视频队列开播时绿幕窗口可能还在连 LiveTalking：等它把会话连上。

        这个等待现在和 TTS 合成**并行**（见 _deliver_one）：音频先好就最多再等
        DIGITAL_SESSION_GRACE 秒，不再像以前那样「先等 12 秒、再开始合成」。
        """
        if self.dh is None:
            return False
        deadline = time.time() + max(1.0, float(timeout))
        while time.time() < deadline:
            if self._digital_session_ready():
                return True
            await asyncio.sleep(0.2)
        return False

    def _fallback_session_missing(self, item: Outbound) -> None:
        """会话没连上：声音不能丢，改由本机扬声器出声，并让界面看到原因。"""
        logger.warning("视频队列：数字人窗口还没连上，这条改由本机扬声器出声：{}", item.text[:24])
        bus.publish({
            "type": "play_error",
            "item": item.to_dict(),
            "error": "数字人窗口没连上，已改由本机扬声器播报",
        })

    async def _acquire_speech(self, item: Outbound, kind: str = "queue", reason: str = "") -> SpeakingToken:
        """领取发言权令牌；之前持有者还没让位时先把旧音源收掉（音画一起原子切，防双声）。"""
        token = SpeakingToken(
            item_id=int(getattr(item, "id", 0) or 0),
            category=str(getattr(item, "category", "") or ""),
            kind=kind,
            reason=reason,
        )
        previous = getattr(self, "_speech_token", None)
        self._speech_token = token
        if previous is not None and previous.item_id != token.item_id:
            await self._silence_source(previous)
            bus.publish({
                "type": "speech_switched",
                "from": previous.item_id,
                "fromSource": previous.source,
                "to": token.item_id,
                "kind": kind,
                "reason": reason or "preempt",
                "at": token.acquired_at,
            })
        return token

    def _release_speech(self, token: SpeakingToken | None) -> None:
        if token is None:
            return
        if getattr(self, "_speech_token", None) is token:
            self._speech_token = None

    def _note_speech_source(self, source: str) -> None:
        token = getattr(self, "_speech_token", None)
        if token is not None:
            token.source = source

    async def _silence_source(self, token: SpeakingToken) -> None:
        """把上一任发言权留下的音源收掉：按它当时用的源（本地 / 数字人 / 绿幕视频）。"""
        source = str(getattr(token, "source", "") or "")
        if source in ("digital", "preset", "cached"):
            stop_player = getattr(getattr(self, "player", None), "stop", None)
            if callable(stop_player):
                try:
                    stop_player()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("切换发言权时停本机播放器失败：{}", exc)
            if self.dh is not None:
                try:
                    await self.dh.interrupt()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("切换发言权时打断数字人失败：{}", exc)
        if source in ("digital", "preset", "cached", "video"):
            await self._stop_video("切换声音源")

    def _set_playing(self, item: Outbound, token: SpeakingToken | None = None) -> bool:
        """只有持当前发言权令牌的条目才能进入「播放中」；否则拒绝并留下日志。"""
        current = token if token is not None else getattr(self, "_speech_token", None)
        if current is not None and current.item_id != int(getattr(item, "id", 0) or 0):
            logger.warning(
                "拒绝起播：条目 {}（{}）没有发言权，当前持有者是 {}（{}）",
                getattr(item, "id", None), getattr(item, "category", ""),
                current.item_id, current.category,
            )
            return False
        self._set_current(item, STATE_PLAYING)
        return True

    async def _deliver(self, item: Outbound) -> None:
        """出一条播报：同一时间只允许一条在播（_play_lock 串行化，见 __init__）。"""
        async with self._play_lock:
            token = await self._acquire_speech(item, kind="queue")
            try:
                await self._deliver_one(item, token)
            finally:
                self._release_speech(token)

    async def _deliver_one(self, item: Outbound, token: SpeakingToken | None = None) -> None:
        deliver_started = time.time()
        try:
            # 可观测：入队 → 出队开始投递（queue 阶段，含等通道/等会话前的纯排队）
            enq = float((item.meta or {}).get("enqueued_at") or 0.0)
            if enq > 0:
                metrics.observe("queue", max(0.0, deliver_started - enq) * 1000.0)
        except Exception:  # noqa: BLE001
            pass
        video = self._video_file(item)
        if video is not None:
            await self._deliver_video(item, video)
            return
        # 已经被合成 / 会话等待拖过期的（例如 AI 回复在 TTS 期间变老）：开播前最后查一次，
        # 不再把「晚到的回复」念出去，也不去动数字人。
        if self._expired(item):
            self._drop_expired(item)
            self._current = None
            self._note_speaking_kind("")
            return
        # 2026-12-03 用户：「在数字人中已经设置不渲染直播和回复了，但平台队列中还是交给数字人渲染」——
        # 图层上「直播播报 / 回复播报」关掉的那一类，别再把这条交给数字人：不占 LiveTalking、
        # 不等口型（等超时会把后面的播报拖掉），直接本机扬声器出声。画面那边绿幕窗口按同一个
        # 开关把人藏起来（speaking_kind 照样记，窗口才知道这一刻「在播但不出人」）。
        speak = speak_kind(item)
        use_dh = self.mode == "video" and self._digital_renders(speak)
        # 2026-12 用户：数字人播报先看视频缓存——有就直接播片（连 TTS 都不用跑），
        # 没有才轮到音频缓存 / 文本转语音。以前这里总是先拿到 wav 才在 dh.say() 里查缓存，
        # 音频缓存被清了的话，明明有视频缓存还会白合成一遍音频。
        if use_dh:
            cached_video = self._cached_digital_video(item)
            if cached_video is not None and await self._deliver_cached_digital(item, cached_video, speak):
                return
        if use_dh and self.dh is not None:
            # 云端（Vidu）是「开口才建会话」：趁 TTS 这段时间先建好，绿幕窗口才有机会提前入会。
            # 否则会话建好时句子已经开念，窗口还要 1~3 秒才出画，开头只有声音 / 画面里只有背景视频。
            # 2026-12 提速：预热不再 await（建会话要 1~3 秒，串着等等于每句白加一截延迟），
            # 挂后台和下面的 TTS 并行；Vidu ensure_session 自带锁，say() 会复用同一场。
            self._schedule_prewarm()
        # 数字人窗口没连上时，绝不能把这条播报整句吞掉（2026-12 用户：整场没声音，
        # 界面那条还一直挂在「请求中」、queueSize 也不掉）。画面可以让，声音不能丢——
        # 与下面 dh.say() 返回空串那条同一套降级：改由本机扬声器出声。
        #
        # 但**等待要和 TTS 并行**：以前这里先 await 满 12 秒会话、再去合成，会话没连上时
        # 第一句要 12 秒 + 合成时间才出声。现在先把等待挂成后台任务，音频一好最多再给
        # DIGITAL_SESSION_GRACE 秒；刚失败过（DIGITAL_SESSION_RETRY 内）则直接不等。
        need_session = self.mode == "video" and use_dh and self._digital_needs_session()
        category = item.category
        self._last_by_category[category] = time.time()
        # 这一条已经离开队列、成为「当前条目」，但此刻还没出声。先按真实状态挂上去：
        # 手上已有音频的（预取命中 / 素材 / 试听）直接是「请求完成」，其余先「请求中」。
        # 一上来就置 playing 的话，界面会在还没合成完时就看到「播放中」。
        # 请求时才领通道：已有预取任务在跑就沿用它占的通道（别重复合成）；
        # 没有预取任务才自己领一条空闲的；全忙时等，预取会让路（_channel_waiter）。
        channel_key = ""
        owned = False
        prefetch_task = self._prefetch_tasks.get(item.id)
        if not (prefetch_task is not None and not prefetch_task.done()):
            if self._enabled_channels():
                channel_key, owned = self._claim_channel(item)
                if channel_key is None:
                    self._channel_waiter = True
                    try:
                        deadline = time.monotonic() + CHANNEL_WAIT_TIMEOUT
                        while channel_key is None:
                            # 先 clear 再抢：抢到就 break，抢不到说明此刻确实没空闲通道，
                            # 接下来 set 的那一下不会被漏掉（否则 release 正好发生在
                            # 「抢失败」和「开始 wait」之间时，要白等一整个超时）。
                            self._channel_event.clear()
                            channel_key, owned = self._claim_channel(item)
                            if channel_key is not None:
                                break
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            try:
                                await asyncio.wait_for(self._channel_event.wait(), remaining)
                            except asyncio.TimeoutError:
                                break
                        if channel_key is None:
                            # 异常路径（任务还没跑就被 cancel 等）可能漏释放；
                            # 宁可清一次占用让播报继续，也不要整场永远卡在「等通道」。
                            logger.warning(
                                "等待空闲 TTS 通道超过 {:.0f} 秒，清理占用后继续；busy={}",
                                CHANNEL_WAIT_TIMEOUT, sorted(self._channel_busy),
                            )
                            self._channel_busy.clear()
                            channel_key, owned = self._claim_channel(item)
                    finally:
                        self._channel_waiter = False
                    channel_key = channel_key or ""

        self._set_current(item, STATE_READY if self._has_audio(item) else STATE_REQUESTING)

        # 数字人会话的等待挂成后台任务，和下一行的 TTS 合成同时跑（见上面 need_session 的说明）
        session_wait: asyncio.Task | None = None
        if need_session:
            if self._digital_session_ready():
                self._session_miss_at = 0.0
            elif (time.time() - self._session_miss_at) < DIGITAL_SESSION_RETRY:
                # 刚等过一次没连上：这一条别再白等，直接本机扬声器（过期后再试长等）
                self._fallback_session_missing(item)
                use_dh = False
            else:
                session_wait = asyncio.create_task(self._wait_digital_ready(),
                                                   name="digital-session-wait")

        tts_started = time.time()
        try:
            wav = await self._wav_for(item)
            try:
                metrics.observe("tts", max(0.0, time.time() - tts_started) * 1000.0)
            except Exception:  # noqa: BLE001
                pass
        except BaseException:
            # 合成失败 / 停播取消：这个后台等待也别留到 12 秒后才结束
            if session_wait is not None:
                session_wait.cancel()
            raise
        finally:
            if owned and channel_key:
                self._release_channel(channel_key)
            # 这一条已经出队：预取任务/条目表的记录到此为止，别留到清空队列时再误报状态。
            # 必须写在 finally 里——合成抛异常时也要清，否则界面上一直挂着一条「请求中」的
            # 幽灵行，pending_replies() 还会把它算进 AI 待播额度。
            self._prefetch_tasks.pop(item.id, None)
            self._prefetch_items.pop(item.id, None)
        # 音频已经好了：等待中的会话最多再给 DIGITAL_SESSION_GRACE 秒，连不上就扬声器出声
        if session_wait is not None:
            ready = False
            try:
                ready = await asyncio.wait_for(asyncio.shield(session_wait),
                                               timeout=DIGITAL_SESSION_GRACE)
            except asyncio.TimeoutError:
                ready = False
            finally:
                if not session_wait.done():
                    session_wait.cancel()
            if ready:
                self._session_miss_at = 0.0
            else:
                self._session_miss_at = time.time()
                self._fallback_session_missing(item)
                use_dh = False
        if self.mode == "video" and not use_dh:
            logger.info("这条播报不渲染数字人（{}），走本机扬声器：{}",
                        speak or "未分类", item.text[:24])
        # 语音到手 = 「请求完成」。记账、音画同步、起下一条的预取都排在这之后，
        # 界面才能完整看到「请求中 → 请求完成 → 播放中」这条链路。
        # 手上本来就有音频的（预取命中 / 素材）进来时已经是「请求完成」，不重复推一次。
        if item.state != STATE_READY:
            self._set_current(item, STATE_READY)
        # 这一条马上要出声：先把队列里下一条的预取发出去，别等数字人开口。
        # 2026-12 提速：Vidu 的 say() 要把整段 PCM 按实时节奏推完才返回（一占就是整句时长），
        # 以前预取排在 say() 之后等于「念完这句才开始合成下一句」，句间空白 1~2 秒。
        # 离线渲染型例外：say() 只是把本条挂进渲染队列（很快），下一条的渲染不能在
        # 本条入队前抢先（渲染严格串行，抢了本该先出片的这一条），所以留到 say() 之后再预取。
        prefetch_started = False
        if not use_dh or not self._dh_renders_offline():
            self._start_prefetch()
            prefetch_started = True
        volume = self._volume_for(item)
        # 音频队列只走本机扬声器；视频队列才交给数字人渲染。
        # 两条队列互斥，同一时间只跑一条，避免同一句话出两份声音。
        dh_mode = ""
        if use_dh:
            # 交给数字人前先把本机扬声器按停：两路声音源共用一条时间轴，不能同时出
            stop_player = getattr(self.player, "stop", None)
            if callable(stop_player):
                stop_player()
            digital_started = time.time()
            dh_mode = await self._digital_say(item, wav)
            try:
                metrics.observe("digital", max(0.0, time.time() - digital_started) * 1000.0)
            except Exception:  # noqa: BLE001
                pass
            if not dh_mode:
                # DigitalHuman.say() 的契约：返回空串 = 「这次没接管」（离线渲染型本来就没有实时
                # 声道、LiveTalking 掉线、缓存片播不了、这句 wav 读不出来）。以前这里直接标 error
                # 丢掉，主播侧看到的就是「视频播报整场没有声音」；正确做法是回落到本机扬声器——
                # 画面交给后台渲染 / 下一轮播片，声音不能丢。
                logger.warning("视频队列：数字人没接住这条，改由本机扬声器出声：{}", item.text[:24])
                use_dh = False
        if not use_dh:
            # 不出数字人画面（音频队列本来就只走本机扬声器；视频队列里是图层开关关掉的那一类）。
            # 先把「这一刻在播什么」记给绿幕窗口——它据同一个开关把数字人藏起来；
            # 视频队列这里别再调 dh.say，否则又变成数字人在念。
            self._note_speaking_kind(speak)
        # 记账点选在「播放起始」而不是 enqueue 成功时：入队的条目可能被清空/停止/
        # 合成失败吃掉，其实没出声；写在 player.play 之前，中途崩溃也留得下这一条。
        db.record_broadcast(time.time(), item.text, category, item.source)
        if not prefetch_started:
            # 离线渲染型：本条刚在 say() 里排进渲染队列，现在才把下一条的预取发出去。
            self._start_prefetch()
        self._note_speech_source("digital" if use_dh else "local")
        if not self._set_playing(item, token):
            # 没拿到发言权（理论上不会发生：_play_lock 已串行化）：不制造双声，直接收尾
            item.state = STATE_ERROR
            self._current = None
            self._note_speaking_kind("")
            return
        try:
            now_playing = time.time()
            metrics.observe("speak", max(0.0, now_playing - deliver_started) * 1000.0)
            metrics.observe("end_to_end", max(0.0, now_playing - self._arrival_of(item)) * 1000.0)
        except Exception:  # noqa: BLE001
            pass
        # 音画同步的起播放进 try 里（以前在 try 之前）：_sync_video 里 await 的是
        # 「起播 + 让数字人让位」，停播时任务正好 cancel 在这一步，finally 收不到画面，
        # 视频就留在绿幕窗口里继续循环（见 _sync_video 里的 video_started 注释）。
        try:
            if not use_dh and self.mode != "video":
                await self._sync_video(item)
            if dh_mode:
                # 数字人那条链路不经过本机播放器：等它念完（队列靠这个控制节奏）
                await self._digital_wait(item, dh_mode, wav)
            else:
                await self.player.play(wav, device=self.cfg.audio.output_device, volume=volume)
        finally:
            # 这条念完：勾了「念完这句就停视频」就把播放器收掉，免得画面比语音多留一段
            await self._stop_video_if_done(item)
            # 这一类播报结束（含异常）：清掉类别，窗口回到「队列空闲」的默认渲染
            self._note_speaking_kind("")

        item.state = STATE_DONE
        self._played += 1
        record = item.to_dict()
        record["wav"] = str(wav)
        record["volume"] = round(volume, 2)
        record["ts"] = time.time()
        self.history.append(record)
        self._current = None
        bus.publish({"type": "play_done", "item": record})

    def _note_speaking_kind(self, kind: str) -> None:
        """把「这一句是哪一类播报」记到数字人服务上，绿幕窗口读它决定渲不渲染数字人。

        只是界面提示用的一个字符串，写不进去（测试里的假 dh / 只读对象）也不影响播报。
        """
        if self.dh is None:
            return
        try:
            self.dh.speaking_kind = str(kind or "")
        except Exception:  # noqa: BLE001 - 记不上就算了，不能因此打断播报
            return
        # 立刻推一次窗口状态：绿幕窗口平时 3 秒才轮询一次，等轮询的话
        # 「这一条不渲染」要等两三秒才见效，短句等于整条都露着人。
        notify = getattr(self.video, "notify_state", None)
        if callable(notify):
            try:
                notify()
            except Exception as exc:  # noqa: BLE001
                logger.debug("窗口状态推送失败：{}", exc)

    def _digital_renders(self, kind: str) -> bool:
        """这一条该不该出数字人画面（读数字人图层上的「直播播报 / 回复播报」两个开关）。

        绿幕窗口用的是同一份判定（图层的 dhScript / dhReply）。这里先问一遍，是为了让
        「不渲染的类别」连数字人都别惊动：不占 LiveTalking、不等口型、不把队列拖到超时。
        没有 video 服务、拿不到图层、判定抛错，一律当成「渲染」——保持老行为。
        """
        if not kind:
            return True
        fn = getattr(self.video, "digital_renders", None)
        if not callable(fn):
            return True
        try:
            return bool(fn(kind))
        except Exception as exc:  # noqa: BLE001 - 判定失败不能影响播报
            logger.debug("数字人渲染判定失败，按渲染处理：{}", exc)
            return True

    def _dh_renders_offline(self) -> bool:
        """数字人是不是离线渲染型（没有实时声道，say() 只挂后台渲染、马上返回）。"""
        dh = self.dh
        if dh is None:
            return False
        try:
            return bool((dh.caps() or {}).get("render"))
        except Exception:  # noqa: BLE001 - 拿不到能力表按实时处理，保持老行为
            return False

    def _schedule_prewarm(self) -> None:
        """把数字人预热（Vidu 建会话）挂后台和 TTS 并行跑，失败只记日志。"""
        warmer = getattr(self.dh, "prewarm", None)
        if not callable(warmer):
            return

        async def _run() -> None:
            try:
                await warmer()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 预热失败不影响播报
                logger.debug("数字人预热失败（忽略）：{}", exc)

        try:
            task = asyncio.create_task(_run(), name="digital-prewarm")
        except RuntimeError:  # 没有运行中的事件循环（极少见）：不做预热也不影响播报
            return
        self._prewarm_tasks.add(task)
        task.add_done_callback(self._prewarm_tasks.discard)

    def _cached_digital_video(self, item: Outbound) -> Path | None:
        """这条有没有现成的数字人缓存片（有就跳过文本转语音，直接播片）。

        只认视频队列里「该渲染数字人」的那一类；音频队列 / 关掉数字人渲染的类别
        照旧走 TTS + 本机扬声器。缓存键按这一条会用到的音色算，所以音频缓存被清掉、
        只剩视频缓存的机器也能直接命中。
        """
        if self.mode != "video" or self.dh is None:
            return None
        if not bool(getattr(self.dh, "enabled", False)):
            return None
        if not self._digital_renders(speak_kind(item)):
            return None
        meta = item.meta or {}
        wav = str(meta.get("wav") or "").strip() or None
        if str(meta.get("path") or "") and not wav:
            # 素材条目按文件本身走（转出 wav 后 say() 里仍会按 wav 名找缓存片）；
            # 这里不做文字键推算，避免拿别的 TTS 音色录的片配这段素材
            return None
        fn = getattr(self.dh, "cached_video_for_text", None)
        if not callable(fn):
            return None
        voice = self._voice_for(item)
        text = item.text if not str(meta.get("path") or "") else ""
        try:
            return fn(text, wav=wav, service=voice.get("service"), voice=voice.get("voice"),
                      params_override=self._tts_override(voice),
                      speed=voice.get("speed"), volume=voice.get("volume"))
        except Exception as exc:  # noqa: BLE001 - 查缓存失败按没有处理，绝不打断播报
            logger.debug("查数字人缓存片失败（按没有处理）：{}", exc)
            return None

    async def _deliver_cached_digital(self, item: Outbound, cached: Path, speak: str) -> bool:
        """直接播数字人缓存片：不合成音频、不连数字人会话、不录新缓存。

        返回 False 时什么都没动，调用方照旧走「音频缓存 / TTS → 实时口型」。
        """
        if self.dh is None or self.video is None:
            return False
        preset_started = time.time()
        fn = getattr(self.dh, "play_cached", None)
        try:
            if callable(fn):
                started = await fn(cached)
            else:
                started = await self.video.play(cached, loop=False, source="digital")
        except Exception as exc:  # noqa: BLE001 - 起播失败回落正常链路
            logger.warning("数字人缓存片起播失败，改走实时合成：{}", exc)
            started = False
        if not started:
            return False
        self._last_by_category[item.category] = time.time()
        self._note_speaking_kind(speak)
        item.meta["digital_mode"] = "preset"
        item.meta["cached_video"] = str(cached)
        try:
            item.meta["dh_provider"] = str(self.dh.provider_label() or "")
        except Exception:  # noqa: BLE001
            item.meta["dh_provider"] = ""
        self._set_current(item, STATE_READY)
        db.record_broadcast(time.time(), item.text, item.category, item.source)
        logger.info("数字人缓存片直接播报（跳过文本转语音）：{}", cached.name)
        # 这一条在放片，把队列下一条的音频先合成好（若下一条也有缓存片会自己跳过）
        self._start_prefetch()
        self._note_speech_source("preset")
        if not self._set_playing(item):
            try:
                await self.video.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("数字人缓存片让位收画面失败：{}", exc)
            self._note_speaking_kind("")
            item.state = STATE_ERROR
            return True
        try:
            now_playing = time.time()
            metrics.observe("speak", max(0.0, now_playing - preset_started) * 1000.0)
            metrics.observe("end_to_end", max(0.0, now_playing - self._arrival_of(item)) * 1000.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            await self._digital_wait(item, "preset", cached)
        finally:
            self._note_speaking_kind("")
            # 播完 / 超时都把画面收回数字人待机，别让最后一帧一直挂着
            try:
                await self.video.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("数字人缓存片收画面失败：{}", exc)
        item.state = STATE_DONE
        self._played += 1
        record = item.to_dict()
        record["video"] = str(cached)
        record["volume"] = 1.0
        record["ts"] = time.time()
        self.history.append(record)
        self._current = None
        bus.publish({"type": "play_done", "item": record})
        return True

    async def _digital_say(self, item: Outbound, wav: Path) -> str:
        """把这条播报交给数字人，返回 "preset" / "realtime" / ""（没接管）。

        返回非空代表「声音由数字人窗口出」：往下必须跳过本机播放器，
        否则同一句话会出两份声音（这正是方案 A 的前提）。
        """
        if self.dh is None:
            return ""
        # 2026-11-28：这一段单独标成「数字人请求中」，队列里能和「转音频」分开看
        self._set_current(item, STATE_DIGITAL)
        # 2026-12-03：先记下这一句属于「直播播报」还是「回复播报」——绿幕窗口靠它
        # + 图层上的两个开关决定这一刻渲不渲染数字人（念完在 _deliver_one 的 finally 清掉）
        self._note_speaking_kind(speak_kind(item))
        try:
            # 把这条的文字一起交给数字人：实时口播顺手录缓存时要写进 meta（下次直接播片）
            mode = await self.dh.say(wav, item.text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("数字人播报失败：{}", exc)
            self._note_speaking_kind("")
            return ""
        if not mode:
            # 没接住（离线渲染型没有实时声道 / 会话掉线 / 缓存片播不了）：调用方会回落到
            # 本机扬声器出声；这里先把「这一刻在播什么」清掉，别让窗口一直按类别藏数字人
            self._note_speaking_kind("")
        if mode:
            self._note_speech_source("digital")
            item.meta["digital_mode"] = mode
            # 记下是哪家数字人接的：队列「服务商」列在口型同步 / 播放中显示它
            label = ""
            try:
                label = str(self.dh.provider_label() or "")
            except Exception:  # noqa: BLE001
                label = ""
            item.meta["dh_provider"] = label
            self._set_current(item, STATE_DIGITAL_READY)
            logger.info("这条播报交给数字人（{}）{}：{}", mode, label or "", item.text[:24])
        return mode or ""

    async def _digital_wait(self, item: Outbound, mode: str, wav: Path) -> None:
        """等数字人念完这一条：不等的话队列会一口气全推过去，数字人叠着说。"""
        if self.dh is None:
            return
        timeout = 0.0
        try:
            if mode == "preset":
                # 缓存片可能没有音频缓存（这正是「直接播视频缓存」的情形）：
                # 优先读 mp4 自己的时长，别再按 0 秒算成 20 秒把长句切掉
                fn = getattr(self.dh, "duration_of_video", None)
                seconds = float(fn(wav) or 0.0) if callable(fn) else 0.0
                if seconds <= 0:
                    seconds = float(self.dh.duration_of(wav) or 0.0)
            else:
                seconds = float(self.dh.duration_of(wav) or 0.0)
            timeout = seconds + 20.0
        except Exception:  # noqa: BLE001
            timeout = 40.0
        try:
            await self.dh.wait_done(mode, wav, timeout=timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("等数字人念完失败：{}", exc)

    async def _stop_video_if_done(self, item: Outbound) -> None:
        """念完这一条时收播放器（只在「本次播报真的起过视频」且配置为念完就停时）。"""
        meta = item.meta if item.meta is not None else {}
        if not meta.pop("video_started", False):
            return
        conf = getattr(self.cfg, "video_sync", None)
        if not bool(getattr(conf, "stop_with_speech", True)) or self.video is None:
            return
        try:
            await self.video.stop()
        except Exception as exc:
            logger.debug("停止音画同步失败：{}", exc)

