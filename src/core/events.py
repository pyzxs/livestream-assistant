# -*- coding: UTF-8 -*-
"""直播事件与播报任务的统一数据结构 + 异步事件总线。"""
from __future__ import annotations

import asyncio
import itertools
import time
from dataclasses import dataclass, field
from typing import Any

CHAT = "chat"
GIFT = "gift"
LIKE = "like"
SOCIAL = "social"       # 关注 / 分享
MEMBER = "member"       # 进入直播间
FANSCLUB = "fansclub"   # 粉丝团
ROOM_STATS = "room_stats"
ONLINE_STATS = "online_stats"
EMOJI = "emoji"

EVENT_KINDS = (CHAT, GIFT, LIKE, SOCIAL, MEMBER, FANSCLUB, ROOM_STATS, ONLINE_STATS, EMOJI)

_event_seq = itertools.count(1)


@dataclass
class LiveEvent:
    """一条来自直播间的原始消息。"""

    kind: str = CHAT
    user: str = ""
    user_id: str = ""
    content: str = ""
    gift_name: str = ""
    gift_count: int = 0
    # 这一次上报的点赞数（抖音 count / B站 like_count；拿不到就是 0）。
    # 单独一个字段而不是塞进 content：content 是「观众说了什么」，
    # 点赞没有说话，界面用 like_count 拼「为主播点赞 ×N」。
    like_count: int = 0
    source: str = "mock"
    ts: float = field(default_factory=time.time)
    raw: dict[str, Any] = field(default_factory=dict)
    id: int = field(default_factory=lambda: next(_event_seq))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "user": self.user,
            "user_id": self.user_id,
            "content": self.content,
            "gift_name": self.gift_name,
            "gift_count": self.gift_count,
            "like_count": self.like_count,
            "source": self.source,
            "ts": self.ts,
        }


@dataclass
class Outbound:
    """一条待播报的内容（会经过 TTS 合成后播放）。"""

    category: str            # script / ai_reply / welcome / follow / gift / like / keyword_reply / timer / file
    text: str
    priority: int = 3
    source: str = "local"
    meta: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    # queued 排队中 | requesting 请求中（文本转语音中）
    # | ready 请求完成（语音已生成，等播放）| playing 播放中
    # | done 已播完 | error 失败 | dropped 丢弃
    state: str = "queued"
    id: int = field(default_factory=lambda: next(_event_seq))
    # 这条播报最晚可以开播的绝对时间（epoch 秒）；0 = 不按 deadline 老化（仍兼容旧的排队超时）。
    # 由 Broadcaster.enqueue 按 meta.arrive_at / meta.max_age / broadcast.max_wait 计算并写回。
    deadline: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "deadline": float(self.deadline or 0.0),
            "text": self.text,
            "priority": self.priority,
            "source": self.source,
            "state": self.state,
            "ts": self.ts,
            # 界面「音频队列」的类型图标就靠它：audio = 手上就是音频文件，入队后直接
            # 播；text = 还要走一次文本转语音。看 category / meta.path / meta.wav 三样，
            # 绝不掺 ready_wav——那是预取的产物，一条文本在合成完成的那一刻图标会自己
            # 翻面，看着像播报串了。meta.wav 是入队那一刻就定好的（Broadcaster 查 TTS
            # 缓存命中后挂上），只增不减，所以图标不会中途变。
            "media": self.media(),
            # 这条播报回的是谁、哪条弹幕（AI 回复入队时 meta 里就带着 user / message）。
            # 中控台「队列管理」要在 AI 回复这一行同时看到「用户弹幕」和「回复内容」，
            # 所以队列接口必须把这两个字段带出来（以前 meta 只在 publish_reply 里读，
            # 队列行只有回复文本，主播不知道这句话是在回哪条弹幕）。
            "user": str(self.meta.get("user") or self.meta.get("用户名") or ""),
            "userMessage": str(self.meta.get("message") or ""),
            # 这条用哪个 TTS 通道（多通道池时中控台队列里显示；空 = 全局/reply_service）。
            # 中控台「克隆通道」列同时展示服务 / 音色，排队时就能看出这条会走哪个克隆。
            # 2026-11-28 用户：队列「服务商」列要分阶段显示——
            # 排队中显示大模型、转音频时显示声音克隆服务商、口型同步时显示数字人服务商。
            "aiModel": str(self.meta.get("ai_model") or ""),
            "aiProvider": str(self.meta.get("ai_provider") or ""),
            "dhProvider": str(self.meta.get("dh_provider") or ""),
            "digitalMode": str(self.meta.get("digital_mode") or ""),
            "channel": str(self.meta.get("tts_channel_name") or ""),
            "channelService": str(self.meta.get("tts_channel_service") or ""),
            "channelVoice": str(self.meta.get("tts_channel_voice") or ""),
            "channelUrl": str(self.meta.get("tts_channel_url") or ""),
            # 话术轮播的取材来源（pool / items / library / auto）：中控台队列的「事件」
            # 列原来一律显示「直播话术」，用户看不出这条是轮播池的还是某个话术文件的
            # （2026-12 用户反馈：改了轮播池，队列里却是老话术，分不清是不是自己的设置没生效）。
            "scriptFrom": str(self.meta.get("from") or ""),
        }

    _VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv")

    def media(self) -> str:
        """这条播报的类型：text / audio / video。

        - text：入队后还要走一次文本转语音；
        - audio：meta.path / meta.wav 是现成音频文件；
        - video：meta.path 是视频文件（队列里只标记类型，画面由绿幕窗口播）。
        ready_wav 是预取产物，不参与判定，避免文本合成完成时类型翻面。
        """
        path = str(self.meta.get("path") or "")
        if path and path.lower().endswith(self._VIDEO_EXTS):
            return "video"
        if self.category == "file":
            return "audio"
        if path or str(self.meta.get("wav") or ""):
            return "audio"
        return "text"


class EventBus:
    """极简发布订阅：WebSocket 前端、日志、任务分发都走这里。"""

    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()
        # 诊断计数（不参与业务）：某个订阅者队列满时丢了一条最旧的消息。
        # 以前这里完全静默——前端「实时消息流」少几条，主播只能猜是采集漏了还是界面卡了
        # （2026-12-12 复审 B8）。计数会随 /status 与心跳下发。
        self.published = 0
        self.dropped = 0

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, payload: dict[str, Any]) -> None:
        self.published += 1
        for q in list(self._subs):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                self.dropped += 1
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass

    def status(self) -> dict[str, Any]:
        """给 /status 用的轻量快照：订阅者数 + 发布/丢弃计数。"""
        return {"subscribers": len(self._subs), "published": self.published,
                "dropped": self.dropped}


bus = EventBus()
