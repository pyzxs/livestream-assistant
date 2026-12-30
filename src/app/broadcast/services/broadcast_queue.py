# -*- coding: UTF-8 -*-
"""队列查询、预取与 TTS 资源解析（从 Broadcaster 拆出的方法组）。"""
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

class BroadcastQueueMixin:
    def _peek(self) -> Outbound | None:
        """看一眼队列里的下一条（不弹出）；堆为空返回 None。"""
        try:
            return self._heap[0][2]
        except IndexError:
            return None

    def _ready_wav(self, item: Outbound) -> Path | None:
        """预取已经准备好的 wav；文件被清缓存 / 备份还原删掉了就当没有。"""
        raw = str(item.meta.get("ready_wav") or "")
        if not raw:
            return None
        path = Path(raw)
        return path if path.exists() else None

    def _adopt_cached_audio(self, item: Outbound) -> None:
        """文本条目：这句在当前音色下已经有音频，就当成「现成音频」入队。

        普通播放（非 AI 模式）念的就是这条原文，只要以前合成过，播报时本来也会命中
        TTS 缓存。这里在入队那一刻就把缓存 wav 挂到 meta["wav"]，于是：
        - 队列里的类型图标直接是「声」，不再是「文」；
        - 播到时 _has_audio 直接为真，不再挂「请求中」，也不发 TTS 请求。
        状态仍按排队中走（谁在等队列还是看得见的），只有轮到自己时才变「请求完成」。
        AI 改写模式念的是改写句，缓存对不上，自然还是「文本」。

        只做加法：已经带 wav / path 的条目不动；查缓存出任何问题都当没有，绝不影响入队。
        """
        if item.category == "file":
            return
        if str(item.meta.get("path") or "") or str(item.meta.get("wav") or ""):
            return
        tts = getattr(self, "tts", None)
        cached = getattr(tts, "cached_file", None)
        if cached is None:
            return
        voice_conf = self._voice_for(item)
        # 地址覆盖也要带下去：MOSS 多端口 / Index 多实例上，同一句话在不同端点的
        # 缓存是两个文件，跟着全局地址查会「明明合成过却当没音频」
        override = self._tts_override(voice_conf)
        try:
            wav = cached(item.text, voice_conf.get("service"), voice_conf.get("voice"),
                         params_override=override,
                         speed=voice_conf.get("speed"), volume=voice_conf.get("volume"))
        except Exception:                # noqa: BLE001 —— 查缓存失败就当没音频
            logger.debug("查 TTS 缓存失败，按待合成处理：{}", item.text[:24], exc_info=True)
            return
        if wav is None:
            return
        item.meta["wav"] = str(wav)
        # 标一下「这是按当前音色从缓存挂上的」：TTS 配置一改，refresh_tts 要能把它摘掉
        item.meta["wav_cached"] = True
        logger.debug("这句已有音频，播的时候直接放现成的：{}", item.text[:24])

    def _has_audio(self, item: Outbound) -> bool:
        """手上有没有现成音频（不用再发一次请求）：调用方给的 wav，或预取结果。"""
        if str(item.meta.get("wav") or ""):
            return True
        return self._ready_wav(item) is not None

    def _notify_queue_item(self, item: Outbound) -> None:
        """把单条状态变化推给界面（列表里那一行：排队中 → 请求中 → 请求完成）。"""
        bus.publish({"type": "queue_update", "item": item.to_dict(), "size": len(self._heap)})

    def _set_current(self, item: Outbound, state: str) -> None:
        """当前条目换状态：落 item.state / self._current，并把这一刻推给界面。

        事件类型只有两种，前端一眼能分清：
        - ``current``：当前条目的状态变了（请求中 / 请求完成），那一行就地改状态；
        - ``play_start``：真的开始出声（播放中）。
        """
        if state == STATE_PLAYING:
            token = getattr(self, "_speech_token", None)
            if token is not None and token.item_id != int(getattr(item, "id", 0) or 0):
                logger.warning(
                    "拒绝把条目 {} 置为播放中：它没有发言权（当前 {}）",
                    getattr(item, "id", None), token.item_id,
                )
                return
        item.state = state
        self._current = item.to_dict()
        bus.publish({
            "type": "play_start" if state == STATE_PLAYING else "current",
            "item": self._current,
            "state": state,
            "size": len(self._heap),
        })

    def refresh_tts(self) -> None:
        """TTS 配置变了（启用的通道 / 服务商 / 音色 / 地址）：队列里还没播的条目按新配置重来。

        2026-12 用户：「moss_tts 我把启用改成停用了，播报中还是调用它」。原因是条目入队时
        就领好了通道（meta["tts_channel_*"]）、预取还把那句 wav 合成了；配置改了以后它们
        照旧按旧通道播 / 旧音频放，界面上那个开关看着像没生效。正在播的这一条不动
        （声音已经出去了，硬切只会断句），其余的清掉通道绑定与已合成音频，重排待合成。
        """
        self._cancel_prefetch()
        # 熔断计数也作废：用户可能刚把地址改对 / 换成别的引擎，别让它继续等 30 秒
        clear = getattr(self.tts, "clear_fail", None)
        if callable(clear):
            try:
                clear()
            except Exception:  # noqa: BLE001 - 清熔断失败不影响重排
                logger.debug("清 TTS 熔断失败", exc_info=True)
        touched = 0
        for _prio, _seq, item in list(self._heap):
            if item.state == STATE_PLAYING:
                continue
            changed = False
            for key in ("tts_channel_service", "tts_channel_voice",
                        "tts_channel_url", "tts_channel_name",
                        "tts_channel_key", "tts_channel"):
                if item.meta.pop(key, None) is not None:
                    changed = True
            for key in ("tts_target_service", "tts_target_voice", "tts_target_speed",
                        "tts_target_volume", "tts_target_url"):
                if item.meta.pop(key, None) is not None:
                    changed = True
            if item.meta.pop("ready_wav", None) is not None:
                changed = True
            item.meta.pop("ready_at", None)
            item.meta.pop("prefetch_failed_at", None)
            if item.meta.pop("wav_cached", None):
                item.meta.pop("wav", None)      # 入队时从缓存挂上的旧音色音频
                changed = True
            if not changed:
                continue
            if not str(item.meta.get("path") or "") and item.category != "file":
                self._ensure_tts_target(item)    # 按新配置重定目标，再查新音色缓存
                self._adopt_cached_audio(item)
            item.state = STATE_READY if self._has_audio(item) else STATE_QUEUED
            self._notify_queue_item(item)
            touched += 1
        if touched:
            logger.info("TTS 配置已变，{} 条待播按新通道重排", touched)

    def _cancel_prefetch(self) -> None:
        """停播 / 清空队列时把在飞的预取掐掉，别让句柄和请求悬着。"""
        tasks = list(self._prefetch_tasks.values())
        self._prefetch_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        items = list(self._prefetch_items.values())
        self._prefetch_items.clear()
        for item in items:
            # 已经合成好的别退回「排队中」：wav 还在，它仍然是「请求完成」
            item.state = STATE_READY if self._ready_wav(item) is not None else STATE_QUEUED
            self._notify_queue_item(item)

    def _prefetch_depth(self) -> int:
        """同时预取几条：至少 1，最多 4（跟下面的上限常量保持一致）。

        配置里 `tts.prefetch` 仍然生效；界面上不再单独调它以后，默认按**启用通道数**
        自动并行（2 个端口就预取 2 条），多通道才能真正同时合成。
        """
        try:
            configured = int(getattr(self.cfg.tts, "prefetch", 1) or 1)
        except (TypeError, ValueError):
            configured = 1
        auto = len(self._enabled_channels())
        # 2026-11-28（并行管线第 1 步）：上限从 3 放到 4——克隆端口开到 4 个时就能
        # 同时合成 4 条，队列积压时「下一句」早就绪、开口间隔≈0。
        # 仍然以「启用通道数」为准，不会比通道多（多发的请求只会互相排队）。
        return max(1, min(4, max(configured, auto)))

    def _next_items(self, count: int) -> list[Outbound]:
        """按堆顺序取接下来的 count 条（不弹出）。"""
        try:
            entries = heapq.nsmallest(count, self._heap, key=lambda entry: (entry[0], entry[1]))
        except Exception:                # noqa: BLE001 - 堆状态异常时宁可少预取
            return []
        return [entry[2] for entry in entries]

    def _sorted_items(self) -> list[Outbound]:
        """整条队列按堆顺序排好（不弹出）。"""
        try:
            entries = sorted(self._heap, key=lambda entry: (entry[0], entry[1]))
        except Exception:                # noqa: BLE001 - 堆状态异常时宁可少预取
            return []
        return [entry[2] for entry in entries]

    def _start_prefetch(self) -> None:
        """在播一条时，为队列里的下一条（或多条）发起合成（状态先置「请求中」）。

        只有真正在跑播报时才预取：试听（play_now）也会走 _deliver，但播报停止时
        队列里的东西不会播，预取纯属浪费。

        2026-12 提速：以前只扫队首 depth 条，队首已经是「现成音频 / 视频 / 缓存片」
        时照样占满名额，排在后面的 AI 回复根本轮不到预取（轮到它才现合成）。现在
        扫完整条队列：已就绪的跳过，真正需要合成的筹满 depth 条（正在预取的也占位）。
        """
        if not self._running:
            return
        depth = self._prefetch_depth()
        scheduled = 0
        for item in self._sorted_items():
            if scheduled >= depth:
                break
            running = self._prefetch_tasks.get(item.id)
            if running is not None and not running.done():
                scheduled += 1           # 已经在预取的占一个并行位，别叠请求
                continue
            if self._expired(item):
                continue                 # 轮到它时也会被跳过，别白合成一遍
            if self._video_file(item) is not None:
                continue                 # 视频直接交绿幕窗口，不预取 TTS
            if self._cached_digital_video(item) is not None:
                # 数字人缓存片：轮到它时直接放片，先合成一遍音频纯属浪费
                continue
            if str(item.meta.get("wav") or "") or self._ready_wav(item) is not None:
                continue                 # 已经给了现成音频 / 已经预取过
            failed_at = float(item.meta.get("prefetch_failed_at") or 0.0)
            if failed_at and time.time() - failed_at < PREFETCH_RETRY_DELAY:
                continue                 # 刚预取失败过：冷却一会儿，别热循环重试
            if self._channel_waiter:
                break                    # 当前条目在等空闲通道，预取别抢
            key, owned = self._claim_channel(item)
            if key is None:
                break                    # 通道全忙，等某条预取结束释放后再继续
            self._prefetch_items[item.id] = item
            self._prefetch_channels[item.id] = (key, owned)
            item.state = STATE_REQUESTING
            self._notify_queue_item(item)
            task = asyncio.create_task(self._prefetch(item, key, owned), name="broadcast-prefetch")
            self._prefetch_tasks[item.id] = task
            task.add_done_callback(lambda _t, iid=item.id: self._on_prefetch_done(iid))
            scheduled += 1
            logger.debug("开始预取（{}）：{}", item.category, item.text[:24])

    def _on_prefetch_done(self, item_id: int) -> None:
        """预取任务结束：释放任务表 / 通道，并尝试用刚空出来的通道继续预取下一条。

        done_callback 一定会跑（包括任务还没开始就被 cancel 的情况），
        所以这里是预取通道的最终兜底释放点。
        """
        self._prefetch_tasks.pop(item_id, None)
        key, owned = self._prefetch_channels.pop(item_id, ("", False))
        if owned and key:
            self._release_channel(key)
        if self._running:
            self._start_prefetch()

    async def _prefetch(self, item: Outbound, channel_key: str = "", owned: bool = False) -> Path | None:
        """把一条合成好挂在 item.meta["ready_wav"] 上；失败只记日志，不打扰界面。

        channel_key/owned 是 _claim_channel 的占用结果；无论成功、失败还是取消，
        finally 都会把通道还给池子，界面上的「请求中」也随之结束。
        """
        try:
            try:
                wav = await self._wav_for(item, allow_prefetch=False)
            except asyncio.CancelledError:
                item.state = STATE_QUEUED
                if not (item.meta or {}).get("removed"):
                    self._notify_queue_item(item)
                raise
            except Exception as exc:  # noqa: BLE001 - 预取失败不许影响正在播的那条
                item.meta["prefetch_failed_at"] = time.time()
                item.state = STATE_QUEUED
                logger.warning("预取失败（{}），轮到它时再试：{}", item.text[:24], exc)
                self._notify_queue_item(item)
                return None
            item.meta["ready_wav"] = str(wav)
            item.meta["ready_at"] = time.time()
            item.meta.pop("prefetch_failed_at", None)
            item.state = STATE_READY
            self._notify_queue_item(item)
            logger.debug("预取完成（{}）：{}", item.category, item.text[:24])
            # 2026-11-28（并行管线，第 4 步）：数字人是「离线渲染型」时，趁这条还在队列里等
            # 就把口播片渲染好——轮到它时缓存已命中，直接播片、开口零等待；
            # 播放阶段仍然严格串行（同一时刻只有一路出声）。
            try:
                dh = self.dh
                if dh is not None and getattr(dh, "enabled", False) and dh.caps().get("render"):
                    dh._queue_render(wav, item.text)
            except Exception as exc:  # noqa: BLE001 - 预渲染失败只影响「要不要现算」，不影响播报
                logger.debug("队列里预渲染失败（忽略）：{}", exc)
            return wav
        finally:
            if owned and channel_key:
                self._release_channel(channel_key)
            self._prefetch_channels.pop(item.id, None)

    async def _wav_for(self, item: Outbound, allow_prefetch: bool = True) -> Path:
        """这条要播的 wav：现成文件 > 预取结果 > 本地文件转码 > TTS 合成。

        预取没回来时**等它**而不是再发一次请求：引擎多半是串行的，重发只会更慢，
        还会多推进一次音色轮播。
        """
        ready = str(item.meta.get("wav") or "")
        if ready:                        # 调用方给好的 wav（试听 / 素材 / 命中缓存）：直接播
            wav = Path(ready)
            if wav.exists():
                return wav
            if str(item.meta.get("path") or ""):
                # 素材/试听：给的文件没了就是没了，报错比静音好
                raise RuntimeError(f"音频文件不存在：{ready}")
            # 缓存命中时挂上的 wav 被清掉了：丢掉它，退回正常合成，别让这条播报失败
            item.meta.pop("wav", None)
            logger.info("缓存音频已不在，改走合成：{}", item.text[:24])
        prefetched = self._ready_wav(item)
        if prefetched is not None:
            return prefetched
        if allow_prefetch:
            task = self._prefetch_tasks.get(item.id)
            if task is not None and not task.done():
                result = await task        # 预取自己吞异常并返回 None
                if result is not None and Path(result).exists():
                    return Path(result)
        source_file = str(item.meta.get("path") or "")
        if source_file:
            return await self._file_wav(source_file)
        voice_conf = self._voice_for(item)
        override = self._tts_override(voice_conf)
        synth_kwargs: dict[str, Any] = {
            "service": voice_conf.get("service"),
            "voice": voice_conf.get("voice"),
        }
        # 入队时定下的语速/音量快照：这条播报的声音不随中途改配置而漂移
        if voice_conf.get("speed") is not None:
            synth_kwargs["speed"] = voice_conf.get("speed")
        if voice_conf.get("volume") is not None:
            synth_kwargs["volume"] = voice_conf.get("volume")
        if override is not None:
            # 通道池里的 URL/端口覆盖（MOSS 多实例 / Index 多实例）；空 {} 表示「已绑定目标端点，
            # 但该端点就是服务默认地址」——必须传，避免 TTSManager 又按 default_channel 串到别处。
            synth_kwargs["params_override"] = override
        wav = await self.tts.synthesize_wav(item.text, **synth_kwargs)
        if wav is None:
            raise RuntimeError("合成失败，没有拿到音频")
        return Path(wav)

    async def _file_wav(self, source: str):
        """直接播本地音频文件：先转成统一 wav（顺便按「整体语速」变速）。

        **语速必须进缓存名**：只按「路径 + mtime」命名的话，第一次按 1.0 转过之后，
        主播再把「整体语速」改成 0.6 还是放那条老 wav —— 表现就是「设置像没生效」。
        音量**不在这里烧**：`_volume_for()` 在播放时统一乘一次 `audio.effects.volume`，
        这里再烧一次就成了平方（0.5 → 0.25）。TTS 那边是「合成音量 × 播放音量」两层，
        素材这条路保持同样的两层口径。
        """
        from pathlib import Path
        import hashlib
        src = Path(source)
        if not src.exists():
            raise RuntimeError(f"音频文件不存在：{source}")
        speed = float(self.cfg.audio.effects.get("speed", 1.0) or 1.0)
        speed = max(0.5, min(2.0, speed))
        cache = AUDIO_CACHE_DIR
        cache.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(str(src.resolve()).encode("utf-8")).hexdigest()[:16]
        mtime = int(src.stat().st_mtime)
        target = cache / f"file-{digest}-{mtime}-s{speed:.2f}.wav"
        if target.exists() and target.stat().st_size > 0:
            return target
        return await convert_to_wav(src, target, speed=speed)

    def _voice_for(self, item: Outbound) -> dict[str, Any]:
        """这条播报用哪个引擎 / 音色 / 端口。

        优先级：入队时分配的通道（cfg.tts.channels）> reply_service（仅回复类）> 全局。
        通道池存在时所有播报类型共用；没启用通道时保持原来的两通道行为。
        """
        meta = item.meta or {}
        target_service = str(meta.get("tts_target_service") or "").strip()
        if not target_service and item.category != "file":
            # 旧条目（例如恢复前入队的）还没定目标：现在补定一次
            self._ensure_tts_target(item)
            meta = item.meta or {}
        target_service = str(meta.get("tts_target_service") or "").strip()
        speed = meta.get("tts_target_speed")
        volume = meta.get("tts_target_volume")
        channel_service = str(meta.get("tts_channel_service") or "").strip()
        if channel_service:
            conf: dict[str, Any] = {
                "service": channel_service,
                "voice": str(meta.get("tts_channel_voice") or ""),
                "url": str(meta.get("tts_channel_url") or ""),
                "channel": str(meta.get("tts_channel_name") or ""),
                "bound": True,
            }
            if speed is not None:
                conf["speed"] = speed
            if volume is not None:
                conf["volume"] = volume
            return conf
        if target_service:
            conf = {
                "service": target_service,
                "voice": str(meta.get("tts_target_voice") or ""),
                "url": str(meta.get("tts_target_url") or ""),
                "channel": "",
                "bound": True,
            }
            if speed is not None:
                conf["speed"] = speed
            if volume is not None:
                conf["volume"] = volume
            return conf
        service = getattr(self.cfg.tts, "current_service", "")
        voice = getattr(self.cfg.tts, "voice", "")
        if item.category in ("ai_reply", "keyword_reply"):
            alt = str(getattr(self.cfg.tts, "reply_service", "") or "").strip()
            if alt and not self._engine_off(alt):
                return {"service": alt, "voice": ""}
        if service and self._engine_off(service):
            # 这个引擎的通道已经被主播全停用了：别再拿 current_service 去请求它。
            # 2026-12 用户：「moss_tts 我把启用改成停用了，播报中还是调用它」——
            # 界面上的启用只写通道池，current_service 是老字段，谁也不会去改它。
            fallback = self._fallback_voice()
            if fallback:
                return fallback
        return {"service": service, "voice": voice}

    @staticmethod
    def _tts_override(voice_conf: dict[str, Any]) -> dict[str, str] | None:
        """把「这条播报会用到的通道地址」包成 TTS 的 params_override。

        合成（_wav_for）和查缓存（_has_audio / 数字人缓存片）必须用同一套参数，
        否则 key 永远对不上：界面显示「已合成」，播的时候还要再合成一遍。
        """
        conf = voice_conf or {}
        url = str(conf.get("url") or "").strip()
        if url:
            return {"server_url": url, "api_url": url}
        if conf.get("bound"):
            # 目标端点就是服务默认地址：传空 dict，让 TTSManager 不再套 default_channel 的 URL
            return {}
        return None

    def _engine_off(self, service: str) -> bool:
        """这个引擎在通道池里是不是被全部停用了（判定在 TTSManager.channel_off）。"""
        check = getattr(getattr(self, "tts", None), "channel_off", None)
        if not callable(check):
            return False
        try:
            return bool(check(service))
        except Exception:  # noqa: BLE001 - 选音色不能因为判定失败就抛
            return False

    def _fallback_voice(self) -> dict[str, Any] | None:
        pick = getattr(getattr(self, "tts", None), "fallback_voice", None)
        if not callable(pick):
            return None
        try:
            picked = pick()
        except Exception:  # noqa: BLE001
            return None
        if isinstance(picked, dict) and picked.get("service"):
            return {"service": str(picked.get("service")), "voice": str(picked.get("voice") or "")}
        return None

    def _play_voice(self) -> dict[str, str]:
        """状态里报的服务 / 音色：插槽没接 TTS 时退回配置字段，不让状态页报错。"""
        tts = getattr(self, "tts", None)
        try:
            voice = tts.play_voice() if tts is not None else None
        except Exception:  # noqa: BLE001 - 状态接口不能因为取音色失败就整个挂掉
            voice = None
        if not isinstance(voice, dict) or not voice.get("service"):
            return {
                "service": str(getattr(self.cfg.tts, "current_service", "") or ""),
                "voice": str(getattr(self.cfg.tts, "voice", "") or ""),
            }
        return {"service": str(voice.get("service") or ""),
                "voice": str(voice.get("voice") or "")}

    def _volume_for(self, item: Outbound) -> float:
        base = float(self.cfg.audio.effects.get("volume", 1.0) or 1.0)
        duck = self.cfg.audio.duck
        if duck.enabled and self.mic.running:
            reduction = max(0, min(95, int(duck.reduction or 0))) / 100.0
            # delay = 说完话之后再继续压低多少秒，避免尾音被自己的播报盖住
            hold = max(0.35, float(duck.delay or 0))
            if self.mic.speaking(float(duck.threshold or -30), hold=hold):
                base *= max(0.05, 1.0 - reduction)
                logger.debug("音频回避生效，音量 {:.2f}", base)
        return max(0.0, min(2.0, base))

    async def _sync_video(self, item: Outbound) -> None:
        """出声前切画面：话术里的 {视频变量} 优先，其次按 用户名/礼物名 的值挑片，
        最后认「这条播报是哪条弹幕激发的」—— 弹幕正文里点了变量名也算（观众/主播发一条「视频」）。"""
        if self.video is None:
            return
        try:
            # 必须写回 item.meta 本身：meta 是空 {} 时 "item.meta or {}" 会造一个临时 dict，
            # video_started 写进临时对象就丢了，念完 / 停播时 _stop_video_if_done 看不到标记，
            # 于是这条循环视频一直留在窗口里（2026-12 用户：「打赏视频一直循环」）。
            if item.meta is None:
                item.meta = {}
            meta = item.meta
            context = {
                "用户名": meta.get("user") or meta.get("用户名") or "",
                "礼物名": meta.get("gift") or meta.get("礼物名") or "",
            }
            video = self.video.pick(
                context,
                variables=list(meta.get("video_vars") or []),
                text=str(meta.get("message") or ""),
            )
            if video is None:
                return
            # 先记「这条起过视频」再真正起播：起播要 await（让数字人让位那段网络请求可能
            # 卡住几秒），这期间如果停播把任务 cancel 掉，没有这个标记的话
            # _stop_video_if_done 会以为「没起过视频」直接返回，画面就留在窗口里一直循环。
            meta["video_started"] = True
            started = await self.video.play(video)
            meta["video_started"] = bool(started)
        except Exception as exc:
            logger.debug("音画同步失败：{}", exc)

    def light_status(self) -> dict[str, Any]:
        """心跳用的极简快照：只有界面每 3 秒真正会看的三个字段。

        `status()` 要 sorted 整个堆、把前 50 条逐个 `to_dict()`、再切 history[-30:]，
        而 /status/light 只用 paused / queueSize / current —— 别每 3 秒白算一份大对象。
        """
        return {"paused": self._paused, "queueSize": len(self._heap), "current": self._current}

    def status(self) -> dict[str, Any]:
        pending = sorted(
            ({"priority": -p, "item": it.to_dict()} for p, _s, it in self._heap),
            key=lambda x: -x["priority"],
        )
        return {
            "running": self._running,
            "paused": self._paused,
            "mode": self.mode,
            "current": self._current,
            "queue": pending[:50],
            "queueSize": len(self._heap),
            "history": list(self.history)[-30:],
            "played": self._played,
            "dropped": self._dropped,
            "speech": ({
                "itemId": self._speech_token.item_id,
                "category": self._speech_token.category,
                "kind": self._speech_token.kind,
                "source": self._speech_token.source,
                "acquiredAt": self._speech_token.acquired_at,
            } if getattr(self, "_speech_token", None) is not None else None),
            "suppressed": self.suppressed(),
            "sink": getattr(self.player, "current_sink_name", lambda: "")() or "",
            "ttsEnabled": bool(self.cfg.tts.enabled),
            # 报「真正在用的」那一对：配了通道池时全局 current_service 可能早就过期，
            # 界面上显示 moss_tts 而实际念的是 Edge 会让人以为配错了
            **self._play_voice(),
            "priority": dict(self.cfg.audio.priority),
        }

