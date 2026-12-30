# -*- coding: UTF-8 -*-
"""播报调度器的共享常量与数据类型。

从 broadcast_service.py 拆出：队列状态、时间阈值、播报类别辅助函数和 SpeakingToken 等。
broadcast_service.py 与各 mixin 模块共同导入本模块。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from src.core.events import Outbound, bus

# category → config.broadcast 里的间隔段键
INTERVAL_KEYS = {
    "welcome": "welcome",
    "enter": "welcome",
    "follow": "follow",
    "fansclub": "fansclub",
    "like": "like",
    "gift": "gift",
    "timer": "timer",
}

# 队列条目的状态（Outbound.state）——界面上的四个状态就是前四个，顺序即生命周期：
# queued 排队中（还没轮到它，没发起请求）
# → requesting 请求中（文本转语音进行中：合成 / 转码）
# → ready 请求完成（语音已经生成，wav 就绪，等在播的那条用完）
# → playing 播放中（正在出声）
# 之后 done 已播完；另有 error 失败 / dropped 丢弃。
STATE_QUEUED = "queued"
# 2026-11-28：数字人这一段也单独一个状态，队列里能看出「转音频」和「口型同步」两段
STATE_DIGITAL = "digital"
STATE_DIGITAL_READY = "digital_ready"
STATE_REQUESTING = "requesting"
STATE_READY = "ready"
STATE_PLAYING = "playing"
STATE_DONE = "done"
STATE_ERROR = "error"

REPEAT_WINDOW = 60.0     # 同一句话的静默期（秒）
# 这几类是「有意重复」的内容：话术轮播就是把同一批话术反复播、关键词回复是主播主动
# 配的应答、file 是用户点的音频素材。给它们套 60 秒静默会让轮播看起来「没声」。
REPEAT_EXEMPT = {"script", "keyword_reply", "file"}
HISTORY_SIZE = 200

# 抽掉 {视频} 这类舞台提示后留下的中文之间的空格（「这款 特别好用」→「这款特别好用」）
CJK_GAP = re.compile(r"(?<=[\u4e00-\u9fff，。！？、；：])[ \t]+(?=[\u4e00-\u9fff])")
MAX_QUEUE = 200          # 队列上限：没人消费时不让它无限长
CHANNEL_WAIT_TIMEOUT = 30.0  # 等空闲 TTS 通道的上限；超时清一次占用，防止异常取消漏释放把播报永久卡住
# 视频队列等数字人会话：和 TTS 并行等，音频一好最多再给它 DIGITAL_SESSION_GRACE 秒。
# 以前是「先等满 12 秒会话、再去合成 TTS」，会话没连上时第一句要 12 秒 + 合成时间才出声。
DIGITAL_SESSION_GRACE = 2.0
# 刚等过一次没连上：接下来 20 秒别再为每条播报白等 12 秒（直接本机扬声器），过期后再试长等。
DIGITAL_SESSION_RETRY = 20.0
VIDEO_WAIT_TIMEOUT = 180.0   # 队列视频条目等窗口 ended 的上限；超时强制收画面，别卡住整条队列
VIDEO_NO_WALL_TIMEOUT = 8.0  # 绿幕窗口根本没在心跳时的等待上限：等下去只会白占队列（窗口不播就永远没有 ended）
WALL_HIDDEN_GRACE = 12.0     # 窗口被收起时等它露出来的上限：wall.js 藏着不起播，等不到就跳过这条视频（原来是干等 180 秒）
# 试听 / 「测试播报」等播放锁的上限：正在播报时它要排在后面，但不能无限等
# （队列里一条长视频能占到 180 秒），等不到就如实回「正忙」。
PREVIEW_LOCK_WAIT = 15.0
# 预取失败后同一句冷却这么久再重试（2026-12：预取改为扫整条队列后，失败项要隔开，
# 否则 done_callback 立刻再发起，遇到坏音色/坏地址会变成热循环刷屏）
PREFETCH_RETRY_DELAY = 15.0
# 队列空着时主循环等「有人入队」的兜底超时（秒）。正常路径由 _wake 事件叫醒（入队 / 继续队列
# 都 set 一次），这个超时只是防止将来某条路径绕过 enqueue 直接往堆里塞东西时永久睡死。
# 以前是每 50ms 轮询一次：空队列时每秒白醒 20 次，而且新条目最多要等 50ms 才被取走。
IDLE_WAIT = 1.0

# 「这条播报是在回哪一条消息」——直播平台页的「AI 回复」列靠它把播报贴回原来那一行。
# 值是那一行的事件类型（LiveEvent.kind）：聊天类贴回弹幕行，事件类贴回进场 / 关注 / 点赞 / 礼物行。
# 2026-12 用户：「队列处理完，进场、关注、点赞、礼物 AI回复都没有」——以前这里只有
# ai_reply / keyword_reply，事件类播报（模板话术、礼物的音视频）从来不推 reply，那一列永远空着。
# 不在表里的（话术轮播 script / 定时插播 timer / 素材试听 file）没有对应行，推了只会冒出孤立回复。
REPLY_KINDS = {
    "ai_reply": "chat",
    "keyword_reply": "chat",
    "welcome": "member",
    "follow": "social",
    "like": "like",
    "gift": "gift",
    "fansclub": "fansclub",
}


# 这一条播报算哪一类（绿幕窗口按数字人图层的「直播播报 / 回复播报」开关决定渲不渲染数字人）：
#   script = 实时话术（话术文件那条走 category=file / source=script，也归这里）
#   reply  = 回弹幕 / AI 回复 / 礼物 / 进场 / 关注 / 点赞
#   ""     = 都不是（试听、素材试播…）：两个开关都关也不影响它，照常渲染
# 2026-12-03 用户：「如果都不选择，就是在队列中不渲染数字人；如果直播播报开启，播报实时话术；
# 如果回复播报开启，回复时渲染数字人」。
SPEAK_SCRIPT = "script"
SPEAK_REPLY = "reply"
_REPLY_CATEGORIES = frozenset({
    "ai_reply", "keyword_reply", "gift", "welcome", "follow", "like", "timer",
})


def speak_kind(item: Outbound) -> str:
    category = str(item.category or "")
    source = str(item.source or "")
    if category == "script" or source == "script":
        return SPEAK_SCRIPT
    if category in _REPLY_CATEGORIES:
        return SPEAK_REPLY
    return ""


def publish_reply(item: Outbound) -> None:
    """把「这条播报回的是哪一行」推给前端（直播平台页的 AI 回复列）。

    入队（Broadcaster.enqueue）成功时自动推；不经队列、直接放画面的那几条
    （音频播报没开始时礼物 / 关键词视频走 runtime.video.play）由调用方补推，
    否则界面上那一行还是空的。
    """
    row_kind = REPLY_KINDS.get(item.category, "")
    if not row_kind:
        return
    meta = item.meta or {}
    # media 只看「素材本身就是音频 / 视频」，不用 item.media() 的原样结果：它会把
    # meta.wav（这句话 TTS 缓存命中）也算成 audio，念的明明是合成的语音，界面却冒出「音频回复」。
    media = item.media()
    if media == "audio" and not (meta.get("path") or meta.get("audio") or item.category == "file"):
        media = "text"
    bus.publish({
        "type": "reply",
        "id": item.id,
        "category": item.category,
        "kind": str(meta.get("event_kind") or row_kind),
        "user": str(meta.get("user") or meta.get("用户名") or ""),
        "message": str(meta.get("message") or ""),
        "text": item.text,
        "media": media,
    })


@dataclass
class SpeakingToken:
    """发言权令牌：整条播报链路上「同一时刻只有这一条能出声」的唯一凭据。

    队列、预取、并发 AI 生成都可以同时准备内容，但真正把声音 / 画面切到「播放中」
    必须持有当前令牌；切换时旧的音源先被收掉（本地播放器 / 数字人 / 绿幕视频），
    避免两路声音叠在一起。
    """

    item_id: int = 0
    category: str = ""
    kind: str = "queue"          # queue 队列播报 | preview 试听/即时播放
    source: str = ""             # local 本机扬声器 | digital 数字人实时 | preset 预合成片 | video 绿幕视频
    acquired_at: float = field(default_factory=time.time)
    reason: str = ""


@dataclass
class _RegistryChannel:
    """调度器注册中心里的一台 TTS worker 展开出来的一条虚拟通道。

    它和 cfg.tts.channels 里的通道长得一样（service/voice/url/concurrency），
    所以发言条目挑选、占用计数、端点熔断都不用区分来源。
    """
    id: str = ""
    name: str = ""
    service: str = ""
    voice: str = ""
    url: str = ""
    concurrency: int = 1
    enabled: bool = True
    registry_worker: str = ""


def _cap_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [part.strip() for part in re.split(r"[,，;；\s]+", value)]
        return [item for item in items if item]
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if text and text not in out:
                out.append(text)
        return out
    text = str(value or "").strip()
    return [text] if text else []
