# -*- coding: UTF-8 -*-
"""TTS 通道选择与占用（从 Broadcaster 拆出的方法组）。"""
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

class BroadcastChannelMixin:
    def _enabled_channels(self) -> list[Any]:
        """cfg.tts.channels 里启用、且填了服务的通道（按界面顺序）+ 注册中心里的 TTS worker。

        **本机通道不按 API 地址去重**：2026-11 用户明确要求新建/编辑通道走弹窗、不受 URL 限制，
        同一个地址可以有多条通道（比如临时把同一个 MOSS 端口开两条做对照）。

        第四步（跨主机全局调度器）：注册中心里的每台 TTS worker 按它上报的能力
        （services / voices）展开成虚拟通道；本机通道排在前面，同一个「服务+地址+音色」
        已被本机通道覆盖的就不再重复展开。注册中心为空时结果与以前完全一致。
        """
        channels = getattr(self.cfg.tts, "channels", None) or []
        local = [
            ch for ch in channels
            if bool(getattr(ch, "enabled", True)) and str(getattr(ch, "service", "") or "").strip()
        ]
        try:
            remote = self._registry_channels()
        except Exception:  # noqa: BLE001 —— 注册中心异常绝不能拖垮本机通道
            remote = []
        if not remote:
            return local
        merged = list(local)
        for ch in remote:
            service = self._normalize_service(getattr(ch, "service", ""))
            url = str(getattr(ch, "url", "") or "").strip().rstrip("/")
            voice = str(getattr(ch, "voice", "") or "").strip()
            covered = False
            for have in merged:
                if self._normalize_service(getattr(have, "service", "")) != service:
                    continue
                have_url = str(getattr(have, "url", "") or "").strip().rstrip("/")
                if url and have_url != url:
                    continue
                have_voice = str(getattr(have, "voice", "") or "").strip()
                if not voice or not have_voice or have_voice == voice:
                    covered = True
                    break
            if not covered:
                merged.append(ch)
        return merged

    def _registry_channels(self) -> list[_RegistryChannel]:
        """把注册中心里 type=tts 的 worker 展开成通道（能力未声明按通配）。"""
        registry = getattr(self, "registry", None)
        if registry is None:
            return []
        workers = registry.workers("tts")
        out: list[_RegistryChannel] = []
        for worker in workers or []:
            if not isinstance(worker, dict):
                continue
            url = str(worker.get("url") or "").strip()
            if not url:
                continue
            caps = worker.get("capabilities") or {}
            if not isinstance(caps, dict):
                caps = {}
            services = (_cap_list(caps.get("services")) or _cap_list(caps.get("service"))
                        or _cap_list(caps.get("engines")) or _cap_list(caps.get("engine")))
            if not services:
                continue
            voices = _cap_list(caps.get("voices")) or _cap_list(caps.get("voice"))
            wid = str(worker.get("id") or url)
            try:
                conc = max(1, int(worker.get("concurrency") or 1))
            except (TypeError, ValueError):
                conc = 1
            for service in services:
                for voice in (voices or [""]):
                    out.append(_RegistryChannel(
                        id="worker:%s:%s:%s" % (wid, service, voice or "*"),
                        name=str(wid),
                        service=service,
                        voice=voice,
                        url=url,
                        concurrency=conc,
                        enabled=True,
                        registry_worker=str(wid),
                    ))
        return out

    def _channel_key(self, channel: Any) -> str:
        """通道的唯一键：优先 id，老配置没 id 就用 服务|地址|名称。"""
        cid = str(getattr(channel, "id", "") or "").strip()
        if cid:
            return cid
        return "|".join([
            str(getattr(channel, "service", "") or ""),
            str(getattr(channel, "url", "") or ""),
            str(getattr(channel, "name", "") or ""),
        ])

    def _normalize_service(self, name: Any) -> str:
        raw = str(name or "").strip()
        if not raw:
            return ""
        norm = getattr(getattr(self, "tts", None), "_normalize", None)
        if callable(norm):
            try:
                normalized = str(norm(raw) or "").strip()
                if normalized:
                    return normalized
            except Exception:  # noqa: BLE001
                pass
        return raw.lower()

    def _service_default_voice(self, service: str) -> str:
        services = getattr(getattr(self.cfg, "tts", None), "services", None) or {}
        if not service or not isinstance(services, dict):
            return ""
        conf = services.get(service)
        if conf is None:
            wanted = self._normalize_service(service)
            for name, item_conf in services.items():
                if self._normalize_service(name) == wanted:
                    conf = item_conf
                    break
        return str(getattr(conf, "voice", "") or "").strip() if conf is not None else ""

    def _channel_matches(self, channel: Any, service: str, voice: str) -> bool:
        if self._normalize_service(getattr(channel, "service", "")) != self._normalize_service(service):
            return False
        channel_voice = str(getattr(channel, "voice", "") or "").strip()
        if not channel_voice:
            return True
        return not voice or channel_voice == voice

    def _channel_matches_service(self, channel: Any, service: str) -> bool:
        return self._normalize_service(getattr(channel, "service", "")) == self._normalize_service(service)

    def _channel_capacity(self, channel: Any) -> int:
        try:
            cap = int(getattr(channel, "concurrency", 1) or 1)
        except (TypeError, ValueError):
            cap = 1
        return max(1, cap)

    def _channel_used(self, key: str) -> int:
        value = self._channel_busy.get(key, 0)
        if isinstance(value, bool):
            return 1 if value else 0
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    def _channel_healthy(self, channel: Any) -> bool:
        check = getattr(getattr(self, "tts", None), "endpoint_broken", None)
        if not callable(check):
            return True
        try:
            return not bool(check(str(getattr(channel, "service", "") or ""),
                                  str(getattr(channel, "url", "") or "")))
        except Exception:  # noqa: BLE001
            return True

    def _channel_fails(self, channel: Any) -> int:
        read = getattr(getattr(self, "tts", None), "endpoint_fail_count", None)
        if not callable(read):
            return 0
        try:
            return max(0, int(read(str(getattr(channel, "service", "") or ""),
                                    str(getattr(channel, "url", "") or "")) or 0))
        except Exception:  # noqa: BLE001
            return 0

    def _pick_channel_voice(self, service: str, channels: list[Any]) -> str:
        same = [ch for ch in channels if self._channel_matches_service(ch, service)]
        if not same:
            return ""
        global_voice = str(getattr(self.cfg.tts, "voice", "") or "").strip()
        channel_voices = [str(getattr(ch, "voice", "") or "").strip() for ch in same]
        if global_voice and global_voice in channel_voices:
            return global_voice
        service_voice = self._service_default_voice(service)
        if service_voice and service_voice in channel_voices:
            return service_voice
        non_empty = [voice for voice in channel_voices if voice]
        if non_empty:
            return non_empty[0]
        if service_voice:
            return service_voice
        if global_voice:
            return global_voice
        current = getattr(getattr(self, "tts", None), "current_voice", None)
        if callable(current):
            try:
                picked = str(current(service) or "").strip()
                if picked:
                    return picked
            except Exception:  # noqa: BLE001
                pass
        return ""

    def _ensure_tts_target(self, item: Outbound | None) -> None:
        """入队/开播那一刻定下这条的目标：引擎 / 音色 / 语速 / 音量 / 端点。

        目标定了之后缓存命中、通道匹配、熔断判定都按它走，不再走到哪里看全局配置。
        """
        if item is None or item.category == "file":
            return
        meta = item.meta if item.meta is not None else {}
        item.meta = meta
        if str(meta.get("tts_target_service") or "").strip():
            return
        cfg_tts = self.cfg.tts
        channels = self._enabled_channels()
        explicit_service = str(meta.get("tts_service") or "").strip()
        explicit_voice = str(meta.get("tts_voice") or "").strip()
        reply_alt = ""
        if item.category in ("ai_reply", "keyword_reply"):
            alt = str(getattr(cfg_tts, "reply_service", "") or "").strip()
            if alt and not self._engine_off(alt):
                reply_alt = alt

        service = ""
        voice = ""
        used_fallback = False
        if explicit_service:
            service = explicit_service
            if not explicit_voice:
                voice = self._pick_channel_voice(service, channels)
                if not voice:
                    current = getattr(getattr(self, "tts", None), "current_voice", None)
                    if callable(current):
                        try:
                            voice = str(current(service) or "").strip()
                        except Exception:  # noqa: BLE001
                            voice = ""
                    if not voice:
                        voice = self._service_default_voice(service) or str(
                            getattr(cfg_tts, "voice", "") or "")
        elif reply_alt:
            service = reply_alt
            voice = explicit_voice or self._pick_channel_voice(service, channels)
            # 回复引擎没配自定义通道时 voice 留空：让 TTSManager 按该服务自己的音色解析（保持旧行为）
        elif channels:
            default = None
            get_default = getattr(getattr(self, "tts", None), "default_channel", None)
            if callable(get_default):
                try:
                    default = get_default()
                except Exception:  # noqa: BLE001
                    default = None
            service = str(getattr(default, "service", "") or "").strip() if default is not None else ""
            if not service:
                service = str(getattr(channels[0], "service", "") or "").strip()
            voice = explicit_voice or self._pick_channel_voice(service, channels)
        else:
            service = str(getattr(cfg_tts, "current_service", "") or "").strip()
            if service and self._engine_off(service):
                fallback = self._fallback_voice()
                if fallback:
                    service = str(fallback.get("service") or "")
                    voice = str(fallback.get("voice") or "")
                    used_fallback = True
            if not voice and not used_fallback:
                voice = explicit_voice or str(getattr(cfg_tts, "voice", "") or "")
        if explicit_voice:
            voice = explicit_voice
        if not service:
            fallback = self._fallback_voice()
            if fallback:
                service = str(fallback.get("service") or "")
                if not voice:
                    voice = str(fallback.get("voice") or "")
        # 端点：匹配该目标的启用通道里健康的第一条（缓存键与熔断都按端点走）
        target_url = ""
        if service:
            matches = [ch for ch in channels if self._channel_matches(ch, service, voice)]
            healthy = [ch for ch in matches if self._channel_healthy(ch)]
            pool = healthy or matches
            if pool:
                target_url = str(getattr(pool[0], "url", "") or "").strip()
        speed = meta.get("tts_speed")
        if speed is None:
            speed = getattr(cfg_tts, "speed", 1.0)
        volume = meta.get("tts_volume")
        if volume is None:
            volume = getattr(cfg_tts, "volume", 1.0)
        meta["tts_target_service"] = service
        meta["tts_target_voice"] = voice
        meta["tts_target_speed"] = speed
        meta["tts_target_volume"] = volume
        meta["tts_target_url"] = target_url

    def _apply_channel(self, item: Outbound, channel: Any, key: str, target_voice: str = "") -> None:
        meta = item.meta
        meta["tts_channel_key"] = key
        meta["tts_channel"] = str(getattr(channel, "id", "") or getattr(channel, "service", ""))
        meta["tts_channel_name"] = str(getattr(channel, "name", "") or getattr(channel, "service", ""))
        meta["tts_channel_service"] = str(getattr(channel, "service", "") or "")
        channel_voice = str(getattr(channel, "voice", "") or "").strip() or str(target_voice or "").strip()
        meta["tts_channel_voice"] = channel_voice
        meta["tts_channel_url"] = str(getattr(channel, "url", "") or "")

    def _claim_channel(self, item: Outbound | None) -> tuple[str | None, bool]:
        """请求时领取通道：按目标(引擎/音色)过滤 → 健康度/空闲度/LRU 挑一条。

        返回 (key, owned)：
        - key = ""     没有启用通道 / 没有能服务该目标的通道 / 该目标的端点全熔断，
                       走目标引擎（reply_service 或全局/Edge 兜底）；
        - key = None   有匹配通道但全忙，调用方应等待或跳过；
        - owned=True   这次新占用，合成结束必须 _release_channel(key)。
        已预取好音频的条目保留原通道，但不再占用（owned=False）。
        """
        if item is None or item.category == "file":
            return "", False
        if str(item.meta.get("path") or "") or str(item.meta.get("wav") or ""):
            return "", False                       # 现成音频 / 缓存命中不占 TTS 通道
        channels = self._enabled_channels()
        if not channels:
            return "", False
        # 预取完成 / 缓存命中：已有音频就不用再占通道；有原通道就沿用，没有就显示全局/—
        if self._has_audio(item):
            existing = str(item.meta.get("tts_channel_key") or "")
            return (existing, False) if existing else ("", False)
        self._ensure_tts_target(item)
        meta = item.meta or {}
        service = str(meta.get("tts_target_service") or "")
        voice = str(meta.get("tts_target_voice") or "")
        matched = [(idx, ch) for idx, ch in enumerate(channels) if self._channel_matches(ch, service, voice)]
        if not matched:
            return "", False
        healthy = [(idx, ch) for idx, ch in matched if self._channel_healthy(ch)]
        if not healthy:
            # 能服务这个音色的端点全被熔断：交给上层按目标引擎降级（reply_service / Edge）
            return "", False
        candidates: list[tuple[tuple[int, float, float, int], Any, str, int]] = []
        for idx, channel in healthy:
            key = self._channel_key(channel)
            used = self._channel_used(key)
            cap = self._channel_capacity(channel)
            if used >= cap:
                continue
            fails = self._channel_fails(channel)
            last = float(self._channel_last_used.get(key, 0.0) or 0.0)
            candidates.append(((fails, used / cap, last, idx), channel, key, used))
        if not candidates:
            return None, False
        candidates.sort(key=lambda entry: entry[0])
        _, chosen, key, used = candidates[0]
        self._channel_busy[key] = used + 1
        self._channel_last_used[key] = time.monotonic()
        self._apply_channel(item, chosen, key, target_voice=voice)
        return key, True

    def _release_channel(self, key: str) -> None:
        if not key:
            return
        used = self._channel_used(key)
        if used <= 1:
            self._channel_busy.pop(key, None)
        else:
            self._channel_busy[key] = used - 1
        # 叫醒正在等空闲通道的条目（见 _deliver_one 里的等待循环）
        self._channel_event.set()

