# -*- coding: UTF-8 -*-
"""直播源管理：界面选哪个就起哪个，抓到的消息统一 emit 给上层。

所有源都是延迟导入的 —— 缺 playwright 或者某个平台模块写坏了，
不应该让整个客户端起不来，只是那个源不可用而已。
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Callable, Awaitable

from loguru import logger

from src.config import save_config
from src.config.settings import (
    LISTEN_MODE_LABELS,
    SHIPINHAO_LISTEN_LABELS,
    normalize_listen_mode,
    normalize_shipinhao_mode,
)
from src.core.events import LiveEvent, bus
from src.utils.sources import douyin_login
from src.utils.sources.base import LiveSource

Handler = Callable[[LiveEvent], Awaitable[None]]

# 抖音页签在界面上只有「抖音」和「抖音（网页）」两个入口，两者都发 name="douyin"，
# 真正起哪个源由配置里的 listen_mode 决定（见 resolve_build_name）。
DOUYIN_LINE_SOURCES: dict[str, str] = {
    "hook": "douyin_web",                    # 线路1
    "wss": "douyin",                         # 线路2
    "companion": "douyin_companion",         # 线路3
    "companion_hook": "douyin_companion_hook",  # 线路4
}

# 键 → (显示名, 说明)
SOURCE_INFO: dict[str, tuple[str, str]] = {
    "mock": ("演示数据", "本地生成的假弹幕，用来验证播报链路"),
    "douyin": ("抖音（网页 · 线路2）", "旁路直播间 websocket 解 protobuf，无头浏览器采集（线路2）"),
    "douyin_web": ("抖音（网页 · 线路1）", "注入 JS hook 页面消息对象（线路1），DOM 轮询兜底"),
    "douyin_companion": (
        "抖音（伴侣 · 线路3）",
        "自起直播伴侣的调试端口，抓直播间 WSS 帧解 protobuf（线路3）",
    ),
    "douyin_companion_hook": (
        "抖音（伴侣 · 线路4）",
        "接管已用调试端口启动的直播伴侣，注入 JS hook 抓页面消息（线路4）",
    ),
    "shipinhao": ("视频号（中控台接口旁路 · 推荐）", "无头浏览器打开视频号中控台，旁路读取 live/msg 弹幕接口（DOM 兜底）"),
    "shipinhao_http": ("视频号（HTTP 直连）", "不启浏览器，用登录 Cookie 直接轮询中控台 live/msg 接口"),
    "bilibili": ("B站（协议直连）", "官方 web 弹幕 WebSocket 协议，免 Cookie 也能听，不占浏览器"),
    "taobao": ("淘宝直播（网页采集）", "无头浏览器采集淘宝直播弹幕"),
    "meituan": ("美团直播（网页采集）", "按通信方式取：pike 直连 / 浏览器 DOM / pullmsg 轮询"),
    "kuaishou": ("快手（网页采集）", "无头浏览器采集快手直播弹幕，填快手号或直播间链接"),
    "xiaohongshu": ("小红书（网页采集）", "无头浏览器采集小红书直播弹幕，只认完整链接（中控台/直播页）"),
    "jd": ("京东（网页采集）", "无头浏览器采集京东直播弹幕，填直播间链接或场次号"),
    "push": ("外部推送", "由外部抓取程序 POST /api/live/push 推进来"),
}

ORDER = [
    "mock",
    "douyin",
    "douyin_web",
    "douyin_companion",
    "douyin_companion_hook",
    "shipinhao",
    "bilibili",
    "taobao",
    "meituan",
    "kuaishou",
    "xiaohongshu",
    "jd",
    "push",
]

# 老名字：曾经「快手 / 拼多多」是一个合并源 kspdd。拼多多源已下线，配置迁移
# （config.settings.split_legacy_kspdd）只把 kspdd 折成 kuaishou；老前端或老脚本仍可能
# 直接发 kspdd，这里再兜一层。当前配置若还指着 pdd，迁移会改回 mock，不会悄悄起别的平台。
LEGACY_SOURCES: dict[str, str] = {"kspdd": "kuaishou"}


def douyin_listen_mode(cfg) -> str:
    """抖音当前选的监听方式（已归一，空值/未知值都是 hook）。"""
    conf = getattr(getattr(cfg, "sources", None), "douyin", None)
    return normalize_listen_mode(getattr(conf, "listen_mode", "hook"))


def shipinhao_listen_mode(cfg) -> str:
    """视频号当前选的通信方式：web（中控台浏览器）/ http（纯 HTTP 直连）。"""
    conf = getattr(getattr(cfg, "sources", None), "shipinhao", None)
    return normalize_shipinhao_mode(getattr(conf, "listen_mode", "web"))


def shipinhao_line_label(cfg) -> str:
    return SHIPINHAO_LISTEN_LABELS.get(shipinhao_listen_mode(cfg), "")


def douyin_line_label(cfg) -> str:
    """当前抖音线路的中文名（界面顶部状态卡 / 日志用）。"""
    return LISTEN_MODE_LABELS.get(douyin_listen_mode(cfg), "")


def resolve_build_name(cfg, name: str) -> str:
    """把界面传来的源名解析成真正要构建的源。

    "douyin" 按 listen_mode 改道到线路1/2/3/4；"shipinhao" 按 listen_mode 改道到
    web（中控台浏览器）/ http（纯 HTTP 直连）。其余源原样返回。
    老配置里抖音可能还叫 "douyin_web"（原来的「抖音（网页）」tab），同样按 listen_mode 改道。
    注意：只影响 _build()，cfg.sources.current 与 _current_name 仍是界面那个名字，
    否则界面回显的选中平台就会丢掉。
    """
    if name == "shipinhao":
        # 界面仍只有一个「视频号」入口，通信方式由 listen_mode 决定
        return "shipinhao_http" if shipinhao_listen_mode(cfg) == "http" else "shipinhao"
    if name not in ("douyin", "douyin_web"):
        return name
    return DOUYIN_LINE_SOURCES.get(douyin_listen_mode(cfg), "douyin_web")


class PushProxySource(LiveSource):
    name = "push"
    label = "外部推送"

    async def _start(self) -> None:
        logger.info("外部推送模式已就绪，等待 POST /api/live/push")

    async def _stop(self) -> None:
        pass


class SourceManager:
    def __init__(self, cfg, handler: Handler) -> None:
        self.cfg = cfg
        self._raw_handler = handler
        # 所有源都拿着这一个 handler：先过健康统计，再交给 runtime.on_event。
        self.handler = self._on_source_event
        self._current: LiveSource | None = None
        self._current_name = ""
        self._lock = asyncio.Lock()
        self._error = ""
        # 这次错误是哪个源留下的：界面切到别的平台时不该再显示别人的错误
        self._error_source = ""
        self._started_at = 0.0
        self._watchdog: asyncio.Task | None = None
        self._last_signal: tuple[Any, ...] = ()
        # ── 可观测性（P1-2）：事件计数、断流检测、重连次数、自动切换、礼物漏收告警 ──
        self._events = 0
        self._chat_events = 0
        self._gift_events = 0
        self._chat_since_gift = 0
        self._last_event_at = 0.0
        self._last_gift_at = 0.0
        self._reconnects = 0
        self._ever_connected = False
        self._connected_prev = False
        self._stall_alerted = False
        self._gift_alert_at = 0.0
        self._alerts: deque[dict[str, Any]] = deque(maxlen=12)
        self._fallback_tried = False
        self._in_fallback = False

    # ── 健康统计 / 告警 ──
    def _reset_health(self) -> None:
        self._events = 0
        self._chat_events = 0
        self._gift_events = 0
        self._chat_since_gift = 0
        self._last_event_at = 0.0
        self._last_gift_at = 0.0
        self._reconnects = 0
        self._ever_connected = False
        self._connected_prev = False
        self._stall_alerted = False
        self._gift_alert_at = 0.0

    async def _on_source_event(self, event: LiveEvent) -> None:
        now = time.time()
        self._events += 1
        self._last_event_at = now
        kind = getattr(event, "kind", "") or ""
        if kind == "gift":
            self._gift_events += 1
            self._last_gift_at = now
            self._chat_since_gift = 0
            if not str(getattr(event, "gift_name", "") or "").strip():
                self._alert("gift", "收到礼物事件但没解析出礼物名，可能漏收或平台改版")
        elif kind == "chat":
            self._chat_events += 1
            self._chat_since_gift += 1
        try:
            await self._raw_handler(event)
        except Exception as exc:  # noqa: BLE001 - 上层异常不该回传给直播源
            logger.warning("处理直播事件失败：{}", exc)

    def _alert(self, kind: str, message: str) -> None:
        item = {"ts": time.time(), "kind": kind, "message": message, "source": self._current_name}
        self._alerts.append(item)
        try:
            bus.publish({"type": "alert", "kind": kind, "message": message, "source": self._current_name})
        except Exception:  # noqa: BLE001
            pass
        log = logger.warning if kind in ("stall", "fallback", "gift", "down") else logger.info
        log("直播源告警（{}）：{}", kind, message)

    def health(self) -> dict[str, Any]:
        source = self._current
        running = bool(source is not None and source.status().get("running"))
        connected = bool(source is not None and source.status().get("connected"))
        error = str(self._error or "")
        conf = getattr(self.cfg, "sources", None)
        stall_seconds = float(getattr(conf, "stall_seconds", 120.0) or 0.0)
        now = time.time()
        if self._last_event_at:
            idle = max(0.0, now - self._last_event_at)
        elif self._started_at:
            idle = max(0.0, now - self._started_at)
        else:
            idle = 0.0
        if not running or error:
            level = "down"
        elif not connected or self._stall_alerted:
            level = "warn"
        else:
            level = "ok"
        return {
            "level": level,
            "source": self._current_name,
            "running": running,
            "connected": connected,
            "error": error,
            "events": self._events,
            "chats": self._chat_events,
            "gifts": self._gift_events,
            "reconnects": self._reconnects,
            "lastEventAt": self._last_event_at,
            "lastGiftAt": self._last_gift_at,
            "idleSeconds": round(idle, 1),
            "stallSeconds": stall_seconds,
            "stalled": bool(self._stall_alerted),
            "alerts": list(self._alerts),
            "fallback": self._fallback_attempted(),
        }

    def _fallback_attempted(self) -> str:
        conf = getattr(self.cfg, "sources", None)
        if not bool(getattr(conf, "auto_fallback_enabled", False)):
            return ""
        return str(getattr(conf, "fallback_source", "") or "")

    def apply_config(self, cfg) -> None:
        """整份配置下发时，也把新 cfg 交给正在跑的源。

        2026-12 用户：演示数据产生的实时消息流要按「系统提示词」设置走、切合直播设置。
        MockSource._questions() 读的是 self.cfg；只换管理器自己的 self.cfg 的话，
        正在跑的演示源还拿着旧配置，提示词改完不会生效（必须重连才变）。
        """
        self.cfg = cfg
        current = self._current
        if current is not None:
            current.cfg = cfg

    # ── 构建 ──
    def _build(self, name: str) -> LiveSource:
        name = name or "mock"
        name = LEGACY_SOURCES.get(name, name)
        try:
            if name == "mock":
                from src.utils.sources.mock import MockSource
                return MockSource(self.cfg, self.handler)
            if name == "douyin":
                from src.utils.sources.douyin import DouyinSource
                return DouyinSource(self.cfg, self.handler)

            if name == "douyin_web":
                from src.utils.sources.douyin_web import DouyinWebSource
                return DouyinWebSource(self.cfg, self.handler)
            if name == "douyin_companion":
                from src.utils.sources.douyin_companion import DouyinCompanionSource
                return DouyinCompanionSource(self.cfg, self.handler)
            if name == "douyin_companion_hook":
                from src.utils.sources.douyin_companion import DouyinCompanionHookSource
                return DouyinCompanionHookSource(self.cfg, self.handler)
            if name == "shipinhao":
                from src.utils.sources.shipinhao import ShipinhaoSource
                return ShipinhaoSource(self.cfg, self.handler)
            if name == "shipinhao_http":
                from src.utils.sources.shipinhao_http import ShipinhaoHttpSource
                return ShipinhaoHttpSource(self.cfg, self.handler)
            if name == "bilibili":
                from src.utils.sources.bilibili import BilibiliSource
                return BilibiliSource(self.cfg, self.handler)
            if name == "taobao":
                from src.utils.sources.taobao import TaobaoSource
                return TaobaoSource(self.cfg, self.handler)
            if name == "meituan":
                from src.utils.sources.meituan import MeituanSource
                return MeituanSource(self.cfg, self.handler)
            if name == "kuaishou":
                from src.utils.sources.kuaishou import KuaishouSource
                return KuaishouSource(self.cfg, self.handler)
            if name == "xiaohongshu":
                from src.utils.sources.xiaohongshu import XiaohongshuSource
                return XiaohongshuSource(self.cfg, self.handler)
            if name == "jd":
                from src.utils.sources.jd import JdSource
                return JdSource(self.cfg, self.handler)
        except ImportError as exc:
            raise RuntimeError(f"{SOURCE_INFO.get(name, (name, ''))[0]} 不可用：{exc}") from exc
        if name == "push":
            return PushProxySource(self.cfg, self.handler)
        # 以前这里静默兜底成"外部推送"，前端会显示"已连接 · 外部推送"却什么都不发生；
        # 名字写错时必须明确报错。
        raise RuntimeError(f"未知的直播源：{name}（可选：{'、'.join(ORDER)}）")

    # ── 生命周期 ──
    async def start(self, name: str | None = None) -> dict[str, Any]:
        target = (name or getattr(self.cfg.sources, "current", "") or "mock").strip()
        # 老名字（kspdd）折成 kuaishou：老前端/老脚本仍可能发旧名
        target = LEGACY_SOURCES.get(target, target)
        if target not in ORDER:
            raise RuntimeError(f"未知的直播源：{target}（可选：{'、'.join(ORDER)}）")
        # 用户手动切源（不是自动兜底）时，重新允许下一次断流兜底。
        if not self._in_fallback:
            self._fallback_tried = False
        async with self._lock:
            await self._stop_locked()
            # 抖音：界面只发 "douyin"，线路由 listen_mode 决定（线路1→douyin_web 等）
            build_name = resolve_build_name(self.cfg, target)
            source = self._build(build_name)
            try:
                await source.start()
            except Exception as exc:
                self._error = str(exc)
                # errorSource 仍记界面那个名字（"douyin"），前端按它对上号
                self._error_source = target
                if target == "douyin":
                    mode_label = douyin_line_label(self.cfg)
                elif target == "shipinhao":
                    mode_label = shipinhao_line_label(self.cfg)
                else:
                    mode_label = ""
                logger.warning(
                    "直播源 {}{} 启动失败：{}",
                    target,
                    f"（{mode_label}）" if mode_label else "",
                    exc,
                )
                raise
            self._current = source
            self._current_name = target
            self._error = ""
            self._error_source = ""
            self._started_at = time.time()
            self._reset_health()
            # 记住用户的选择：刷新页面、重启客户端后还停在这个平台，
            # GET /api/sources 的 selected 也靠它，不再出现"选了视频号但界面说没选"。
            try:
                self.cfg.sources.current = target
                save_config(self.cfg)
                bus.publish({"type": "config_updated"})
            except Exception as exc:
                logger.warning("保存直播源选择失败：{}", exc)
            self._start_watchdog()
            logger.info(
                "直播源已切换到：{}",
                getattr(source, "label", "") or SOURCE_INFO.get(target, (target, ""))[0],
            )
        return self.status()

    async def stop(self) -> dict[str, Any]:
        async with self._lock:
            await self._stop_locked()
        return self.status()

    async def _stop_locked(self) -> None:
        self._stop_watchdog()
        source = self._current
        self._current = None
        self._current_name = ""
        self._started_at = 0.0
        if source is None:
            return
        try:
            await source.stop()
        except Exception as exc:
            logger.debug("停止直播源异常：{}", exc)

    # ── 采集状态的实时上报 ──
    def _start_watchdog(self) -> None:
        """网页源在后台重试时 running 仍是 True，只有 error/connected 会变。

        没有推送的话，前端一直停在"已连接"。这里每 2 秒对比一次状态，
        有变化就通过 WebSocket 告诉界面。
        """
        self._stop_watchdog()
        self._last_signal = self._signal()
        self._watchdog = asyncio.create_task(self._watch_loop(), name="source-watchdog")

    def _stop_watchdog(self) -> None:
        task = self._watchdog
        self._watchdog = None
        if task is not None and not task.done():
            task.cancel()

    def _signal(self) -> tuple[Any, ...]:
        source = self._current
        if source is None:
            return ("", False, False, "")
        state = source.status()
        return (
            self._current_name,
            bool(state.get("running")),
            bool(state.get("connected")),
            str(state.get("error") or ""),
        )

    async def _watch_loop(self) -> None:
        while True:
            await asyncio.sleep(2.0)
            signal = self._signal()
            changed = signal != self._last_signal
            if changed:
                self._last_signal = signal
            self._track_connection(signal)
            self._check_health(signal)
            if changed:
                try:
                    bus.publish({"type": "source", "status": self.status()})
                except Exception as exc:
                    logger.debug("推送直播源状态失败：{}", exc)

    def _track_connection(self, signal: tuple[Any, ...]) -> None:
        """记录连上/断开跳变：断过一次再连上算一次重连。"""
        connected = bool(signal[2]) if len(signal) > 2 else False
        if connected and not self._connected_prev:
            if self._ever_connected:
                self._reconnects += 1
            self._ever_connected = True
        self._connected_prev = connected

    def _check_health(self, signal: tuple[Any, ...]) -> None:
        """每 2 秒跑一次：断流判定、礼物漏收告警、自动切换源。"""
        source = self._current
        if source is None:
            return
        now = time.time()
        running = bool(signal[1]) if len(signal) > 1 else False
        connected = bool(signal[2]) if len(signal) > 2 else False
        conf = getattr(self.cfg, "sources", None)
        stall_seconds = float(getattr(conf, "stall_seconds", 120.0) or 0.0)
        idle = now - self._last_event_at if self._last_event_at else (now - self._started_at if self._started_at else 0.0)
        stalled = bool(running and stall_seconds > 0 and idle >= stall_seconds and self._started_at)
        if stalled and not self._stall_alerted:
            self._stall_alerted = True
            self._alert("stall", f"直播源超过 {int(stall_seconds)} 秒没有收到任何消息，疑似断流")
            self._maybe_fallback()
        elif not stalled and self._stall_alerted:
            self._stall_alerted = False
        if not running and self._started_at and self._last_signal and not self._fallback_tried:
            # 源自己停了（没报错但 running=False）也按断流处理
            if not self._stall_alerted:
                self._stall_alerted = True
                self._alert("down", "直播源已停止采集")
                self._maybe_fallback()
        # 礼物漏收：这轮直播收到过礼物，之后弹幕一直有、礼物却长时间为 0
        gift_alert = float(getattr(conf, "gift_alert_seconds", 300.0) or 0.0)
        if (running and bool(getattr(conf, "gift_alert_enabled", True)) and gift_alert > 0
                and self._gift_events > 0 and self._chat_since_gift >= 20
                and now - max(self._last_gift_at or self._started_at, self._started_at) >= gift_alert
                and now - self._gift_alert_at >= gift_alert):
            self._gift_alert_at = now
            self._alert("gift", f"最近 {int(gift_alert)} 秒有 {self._chat_since_gift} 条弹幕但没收到礼物，请检查是否漏收")

    def _maybe_fallback(self) -> None:
        conf = getattr(self.cfg, "sources", None)
        if not bool(getattr(conf, "auto_fallback_enabled", False)) or self._fallback_tried:
            return
        fallback = str(getattr(conf, "fallback_source", "") or "").strip()
        if not fallback or fallback == self._current_name or fallback not in ORDER:
            return
        self._fallback_tried = True
        try:
            asyncio.create_task(self._do_fallback(fallback), name="source-fallback")
        except RuntimeError as exc:
            logger.debug("无法创建自动切换任务：{}", exc)

    async def _do_fallback(self, fallback: str) -> None:
        label = SOURCE_INFO.get(fallback, (fallback, ""))[0]
        self._in_fallback = True
        try:
            await self.start(fallback)
            self._alert("fallback", f"直播源疑似断流，已自动切换到 {label}")
        except Exception as exc:  # noqa: BLE001
            self._alert("fallback", f"自动切换直播源 {label} 失败：{exc}")
        finally:
            self._in_fallback = False

    # ── 状态 ──
    def sources(self) -> list[dict[str, Any]]:
        items = []
        for key in ORDER:
            label, desc = SOURCE_INFO[key]
            items.append({"name": key, "label": label, "desc": desc,
                          "active": key == self._current_name,
                          "selected": key == getattr(self.cfg.sources, "current", "")})
        return items

    def set_mock_auto(self, enabled: bool) -> bool:
        """演示数据源是否自动造事件。当前跑的源不支持时返回 False。"""
        fn = getattr(self._current, "set_auto", None)
        if fn is None:
            return False
        fn(bool(enabled))
        return True

    def set_mock_interval(self, seconds: Any) -> float | None:
        """演示数据源自动造事件的间隔（秒）。当前不是演示源时返回 None。

        立即生效：_loop 每轮 sleep 时读的就是这个值，不用重连直播源。
        """
        fn = getattr(self._current, "set_interval", None)
        if fn is None:
            return None
        return float(fn(seconds))

    def status(self) -> dict[str, Any]:
        source = self._current
        base = source.status() if source is not None else {
            "name": self._current_name, "label": SOURCE_INFO.get(self._current_name, ("未启动", ""))[0],
            "running": False, "connected": False, "startedAt": 0, "events": 0,
            "error": self._error, "errorSource": self._error_source, "lastEvent": None,
        }
        # 显示名统一取 SOURCE_INFO，避免源自己写"模拟直播间"、列表里却是"演示数据"。
        if base.get("name") in SOURCE_INFO:
            base["label"] = SOURCE_INFO[base["name"]][0]
        # 视频号两种方式共用 name="shipinhao"，状态卡用源自己的 label 区分 HTTP/网页
        if base.get("name") == "shipinhao" and source is not None:
            base["label"] = getattr(source, "label", "") or base["label"]
        base["available"] = self.sources()
        base["active"] = self._current_name
        base["configured"] = getattr(self.cfg.sources, "current", "")
        # 界面只有 "douyin" 一个入口，线路3/4 靠这两个字段显示到底连的是哪条路
        if "douyin" in (self._current_name, base["configured"], self._error_source):
            base["listenMode"] = douyin_listen_mode(self.cfg)
            base["lineLabel"] = douyin_line_label(self.cfg)
            # 游客身份收不到礼物：线路1/2 都成立，接口里也给出同一句话，
            # 前端和日志用同一份文案（线路3/4 直播伴侣自带登录态，不提示）
            if douyin_listen_mode(self.cfg) in ("hook", "wss", "visible", "guest"):
                conf = getattr(getattr(self.cfg, "sources", None), "douyin", None)
                hint = douyin_login.guest_gift_hint(getattr(conf, "cookie", ""))
                if hint:
                    base["cookieHint"] = hint
        if "shipinhao" in (self._current_name, base["configured"], self._error_source):
            base["listenMode"] = shipinhao_listen_mode(self.cfg)
            base["lineLabel"] = shipinhao_line_label(self.cfg)
        base["uptime"] = round(time.time() - self._started_at, 1) if self._started_at else 0
        base["health"] = self.health()
        return base
