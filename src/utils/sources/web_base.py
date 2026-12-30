# -*- coding: UTF-8 -*-
"""网页采集类直播源的公共基类（浏览器 + 弹幕 DOM）。

设计目标：抖音 / 视频号 / 淘宝 / 美团 / 快手 / 小红书 / 京东 这几个平台的网页直播间，
结构大同小异（一个可滚动的弹幕列表 + 若干固定文案），所以把
「启动浏览器 → 注入 cookie → 打开直播页 → 定时读取弹幕 DOM 文本 →
解析成 LiveEvent → 去重 → 交给 self.emit() 发出」这一整套流程收敛到本文件，
子类只需要声明选择器、直播地址与 cookie。

浏览器有两条通道（见 `_collect`）：默认走 `sources/cdp.py` 的 CDP 直连
（普通子进程 + websocket，不依赖 node.exe，起浏览器在线程里跑）；CDP 的浏览器
起不来时才回退 Playwright。因为 Playwright 的 node 驱动用
`asyncio.create_subprocess_exec` 起进程，Windows 上会同步卡住事件循环约 1 秒。

三条硬约定：
1. playwright 是可选依赖，**只在运行时延迟导入**（见 _load_playwright），模块顶层
   不出现任何 playwright 符号，缺依赖时整个客户端仍能正常启动（走 CDP）。
2. 采集循环内部的所有异常都会被吞掉，转成 self._error + 退避重试（5 → 10 → 30 秒），
   绝不允许把异常抛到 asyncio 任务外层，否则直播源一挂整个服务跟着崩。
3. 事件类型只使用 core.events.EVENT_KINDS 里的值，事件统一带 source=self.name。
"""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import re
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from src.config import AppConfig
from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import cdp, ws_capture
from src.utils.sources.base import Handler, LiveSource

from src.utils.sources.web_base_support import *  # noqa: F401,F403
from src.utils.sources.web_base_support import (_GIFT_BRACKET_RE, _GIFT_COUNT_RE, _GIFT_SEND_RE, _ONLINE_RE, _SEP_ASCII_RE, _SEP_FULL_RE, _WINERROR_RE, _WS_RE, _launch_chromium, _launch_persistent_chromium, _load_playwright, _normalize, _pick_domain, _playwright_available, _playwright_unusable, _to_int, _winerror_code)  # noqa: F401



class WebLiveSource(LiveSource):
    """网页采集类直播源的公共实现。

    子类必须覆盖：CONF_KEY（配置节名）、CHAT_SELECTORS（弹幕选择器）、room_url()。
    可选覆盖：cookie()、headless()、interval()、chat_selectors()、cookie_domain()。
    """

    # 弹幕容器的选择器（子类覆盖），多个选择器按文档顺序合并匹配
    CHAT_SELECTORS: list[str] = []
    # 配置里的子节点名，如 "douyin" 对应 cfg.sources.douyin
    CONF_KEY: str = ""
    DEFAULT_INTERVAL: float = 1.0

    # 弹幕文案里的特征词（顺序即优先级，长的放前面，避免被短词抢先命中）
    # ── 线路1（页面 JS Hook）─────────────────────────────────────────────
    # 子类给 HOOK_SCRIPT 赋值后，collect 时会在页面加载前注入它；脚本把消息用
    # console.log("DY_MSG:"+JSON) 打出来，这里接 console 事件转成 LiveEvent，DOM 轮询继续兜底。
    HOOK_SCRIPT: str = ""
    # 页面出现这些文案时写 error（子类给值；默认不探测）。每 PAGE_END_CHECK_SECONDS 秒查一次。
    PAGE_END_HINTS: tuple[str, ...] = ()
    PAGE_END_CHECK_SECONDS: float = 10.0

    # ── 线路3（WebSocket 帧采集）────────────────────────────────────────
    # 淘宝 / 美团 / 快手 / 小红书 / 京东的弹幕主通道是页面内的 WebSocket（视频号不是，
    # 它走页面自己的 HTTP 轮询，见下面的线路4），DOM 只是渲染出来的一部分
    # （虚拟列表还会回收旧节点）。
    # 打开 WS_CAPTURE 后，页面脚本运行之前会 patch window.WebSocket，把收发的帧用
    # console.debug("ZBWS:"+JSON) 打出来，再由 parse_ws_frame() 逐个还原成事件。
    # 与线路1（抖音 JS Hook）互不影响，可以同时开。
    WS_CAPTURE: bool = False
    # 只抓 URL 里含这些子串的 socket（小写比较；空元组 = 全抓）。
    # 页面上的埋点 / 客服 / 心跳 socket 很多，白名单能少掉大量无关帧。
    WS_URL_HINTS: tuple[str, ...] = ()

    # ── 线路4（HTTP 响应采集）─────────────────────────────────────────
    # 有些平台（如视频号中控台）的弹幕既不渲染进可查的 DOM（wujie/Shadow DOM），
    # 也不走 WebSocket，而是页面自己每秒 POST 一个「拉取消息」接口。这种平台
    # 只能旁路读接口响应：页面照常请求，我们从浏览器里把响应体捞出来解析。
    # 打开 NET_CAPTURE 后，Playwright 用 page.on("response")、CDP 用
    # Network.responseReceived + Network.getResponseBody，两条通道都在。
    NET_CAPTURE: bool = False
    # 只读 URL 里含这些子串的响应（小写比较；空元组 = 全读，别这么用）。
    NET_URL_HINTS: tuple[str, ...] = ()
    # 有些接口返回的是 JSONP / 纯文本（淘宝直播的 comment.query.latest 就是
    # callback({...})），不能走 response.json()。打开 NET_TEXT_CAPTURE 后，
    # 命中的响应先取 text，再交给子类的 parse_net_text()。
    NET_TEXT_CAPTURE: bool = False
    NET_TEXT_HINTS: tuple[str, ...] = ()

    MEMBER_HINTS: tuple[str, ...] = ("进入了直播间", "进入直播间", "进入房间", "来了直播间", "来了")
    SOCIAL_HINTS: tuple[str, ...] = ("关注了主播", "关注了你", "分享了直播间", "分享了直播")
    LIKE_HINTS: tuple[str, ...] = ("为主播点赞", "点赞了主播", "点了赞", "点亮了")

    def __init__(self, cfg: AppConfig, handler: Handler) -> None:
        super().__init__(cfg, handler)
        self._task: asyncio.Task | None = None
        self._seen: deque[str] = deque(maxlen=DEDUPE_WINDOW)
        self._seen_set: set[str] = set()
        self._url = ""
        self._polls = 0
        self._deduped = 0
        self._restarts = 0
        # 连续多少轮读页面失败：DOM 轮询是唯一兜底通道，页面报错时不能
        # 只打 debug 一直转下去（界面显示已连接、实际零弹幕）。连续失败
        # POLL_FAIL_LIMIT 次就抛错，让外层重开页面。
        self._poll_fails = 0
        # 浏览器通道："playwright" 或 "cdp"。有能直接启动的浏览器时默认走 CDP；
        # CDP 起不来或 Playwright 不可用时切换到另一条并记住，下次重连直接用能用的那条。
        self._engine = ""
        self._prefer_cdp = False
        self._hook_events = 0   # 线路1（JS Hook）收到并解析成功的事件数
        self._ws_frames = 0     # 线路3（WebSocket 帧采集）收到的下行帧数
        self._ws_out_frames = 0  # 线路3 抓到的上（页面发出的）行帧数，只作诊断，不参与解析
        self._ws_urls: set[str] = set()  # 页面建立的 WebSocket 地址（去重，排查地址变化用）
        self._ws_events = 0     # 线路3 解析出的事件数
        self._net_frames = 0    # 线路4（HTTP 响应采集）匹配到的响应数
        self._net_events = 0    # 线路4 解析出的事件数
        self._net_pending: dict[str, str] = {}  # CDP: requestId → url（等 loadingFinished 再取 body）
        # 页面打开时刻：WS 类源长时间零帧时用来给主播一个结论
        self._opened_at = 0.0
        # 跨通道去重：fingerprint → 最近一次发出的时间
        self._recent_events: dict[str, float] = {}
        # 页面级「已经看不了」的探测（直播已结束 / 房间不存在）：记命中的那句，恢复时清掉
        self._page_end_hint = ""
        self._next_page_check = 0.0

    # ── 子类可覆盖的配置读取 ──
    @property
    def conf(self) -> Any:
        """返回 cfg.sources 下对应的子配置对象，取不到返回 None。"""
        if not self.CONF_KEY:
            return None
        return getattr(self.cfg.sources, self.CONF_KEY, None)

    def room_url(self) -> str:
        """直播页地址（子类覆盖）；返回空串表示未配置。"""
        raise NotImplementedError

    async def prepare_url(self, url: str) -> tuple[str, str]:
        """把用户填的地址/房间号规范化；返回 (真正要打开的地址, 给日志的说明)。

        子类可以覆盖，例如抖音要先把 19 位内部 room_id 换成网页房间号 web_rid。
        """
        return url, ""

    def cookie(self) -> str:
        """原始 cookie 串 "k1=v1; k2=v2"（没有就返回空串）。"""
        return str(getattr(self.conf, "cookie", "") or "")

    def listen_mode(self) -> str:
        """界面「通信方式」选的值（淘宝/快手等是 web/visible；美团是 pike/browser/pullmsg）。"""
        return str(getattr(self.conf, "listen_mode", "") or "").strip().lower()

    def headless(self) -> bool:
        """是否无头运行。

        优先级：界面选的「可见浏览器」> 配置里的 headless 字段 > 默认 True。
        选「可见浏览器」就一定弹出窗口——它的用途就是无头被拦（登录 / 滑块 / 验证码）时
        让主播自己在窗口里过一遍，这时再套一层无头就完全失去意义了。
        """
        if self.listen_mode() == "visible":
            return False
        enabled = getattr(self.conf, "headless", True)
        return True if enabled is None else bool(enabled)

    def interval(self) -> float:
        """DOM 轮询间隔（秒），限制在 0.2 ~ 30 秒之间。"""
        raw = getattr(self.conf, "interval", 0) or self.DEFAULT_INTERVAL
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = self.DEFAULT_INTERVAL
        return min(max(value, 0.2), 30.0)

    def parse_console_message(self, text: str):
        """线路1：把注入脚本打在 console 上的一行消息转成 LiveEvent（子类实现）。"""
        return None

    # ── 线路3：WebSocket 帧采集 ──
    def console_watched(self) -> bool:
        """是否需要挂 console 回调（线路1 或线路3 任一条开着就要挂）。"""
        return bool(self.HOOK_SCRIPT or self.WS_CAPTURE)

    def ws_script(self) -> str:
        """生成 WebSocket 抓帧脚本（要在页面脚本之前注入）。"""
        return ws_capture.ws_hook_script(self.WS_URL_HINTS)

    def _note_ws_url(self, url: Any) -> None:
        """页面建立了一条 WebSocket：记下地址（去重），供排查「地址变了抓不到」用。"""
        full = str(url or "").strip()
        if not full:
            return
        # 日志里不带 query（有些平台把 token 放在 query 上）
        shown = full.split("#", 1)[0].split("?", 1)[0]
        if shown in self._ws_urls:
            return
        self._ws_urls.add(shown)
        logger.debug(f"{self.label}页面 WebSocket：{shown}")

    def parse_ws_frame(self, frame: dict[str, Any]) -> list[LiveEvent]:
        """线路3：一帧 WS 消息 → 事件列表。

        默认实现是「宽松模式」：在 JSON 里递归找「昵称 + 正文」形状的记录。
        平台协议明确的（快手 protobuf）在子类里覆盖成精确解析。
        """
        kind, payload = ws_capture.decode_frame(frame)
        if kind != "json":
            return []
        events: list[LiveEvent] = []
        for item in ws_capture.extract_chats(payload):
            text = item["content"]
            events.append(
                LiveEvent(
                    kind=ev.CHAT,
                    user=item["user"] or "观众",
                    content=text,
                    source=self.name,
                    raw={
                        "text": f"{item['user']}：{text}" if item["user"] else text,
                        "platform": self.name,
                        "channel": "ws",
                        "msgId": item.get("id", ""),
                    },
                )
            )
        return events

    # ── 线路4：HTTP 响应采集 ──
    def net_watched(self) -> bool:
        """是否旁路读取接口响应。"""
        return bool(self.NET_CAPTURE)

    def net_url_wanted(self, url: Any) -> bool:
        """响应 URL 是否命中白名单（小写子串比较；空白名单 = 全读）。"""
        if not self.NET_CAPTURE:
            return False
        text = str(url or "").lower()
        hints = tuple(str(item).strip().lower() for item in self.NET_URL_HINTS if str(item).strip())
        if not hints:
            return True
        return any(hint in text for hint in hints)

    def net_text_wanted(self, url: Any) -> bool:
        """响应 URL 是否命中「按文本读」的白名单。"""
        if not self.NET_TEXT_CAPTURE:
            return False
        text = str(url or "").lower()
        hints = tuple(str(item).strip().lower() for item in self.NET_TEXT_HINTS if str(item).strip())
        if not hints:
            return False
        return any(hint in text for hint in hints)

    def parse_net_text(self, url: str, text: str) -> list[LiveEvent]:
        """线路4（文本）：JSONP / 纯文本响应 → 事件列表（子类实现）。"""
        return []

    def parse_net_payload(self, url: str, payload: Any) -> list[LiveEvent]:
        """线路4：一个接口响应体 → 事件列表（子类实现）。"""
        return []

    async def _handle_net_payload(self, url: str, payload: Any) -> None:
        """记录响应并发出解析出的事件；解析失败只记 debug，不能打断页面。"""
        self._net_frames += 1
        try:
            events = self.parse_net_payload(url, payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}接口响应解析失败（{str(url)[:100]}）：{exc}")
            return
        await self._emit_net_events(events)

    async def _handle_net_text(self, url: str, text: str) -> None:
        """JSONP / 纯文本响应：解析失败只记 debug。"""
        self._net_frames += 1
        try:
            events = self.parse_net_text(url, str(text or ""))
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}文本响应解析失败（{str(url)[:100]}）：{exc}")
            return
        await self._emit_net_events(events)

    async def _emit_net_events(self, events: Any) -> None:
        for event in events or []:
            if event is None:
                continue
            self._net_events += 1
            try:
                await self.emit(event)
            except Exception:  # noqa: BLE001 - 后台任务里的异常不能静默丢失
                logger.exception(f"{self.label}接口事件交给上层失败")

    def _on_pw_response(self, response: Any) -> None:
        """Playwright 的 response 回调是同步的，转成任务去读 body。"""
        try:
            url = str(response.url)
        except Exception:  # noqa: BLE001
            return
        if not (self.net_url_wanted(url) or self.net_text_wanted(url)):
            return
        try:
            asyncio.get_running_loop().create_task(self._read_pw_response(response, url))
        except RuntimeError:
            pass

    async def _read_pw_response(self, response: Any, url: str) -> None:
        if self.net_text_wanted(url):
            try:
                text = await response.text()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"{self.label}读取文本响应失败（{url[:100]}）：{exc}")
                return
            await self._handle_net_text(url, text)
            return
        try:
            payload = await response.json()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}读取接口响应失败（{url[:100]}）：{exc}")
            return
        await self._handle_net_payload(url, payload)

    def _remember_cdp_response(self, params: dict) -> None:
        """CDP：先记下 requestId → url，等 loadingFinished 时再取 body。

        这里必须是同步回调：CDP 事件是逐条到达的，异步排队会让
        loadingFinished 抢在 responseReceived 前面，body 就取不到了。
        """
        try:
            response = params.get("response") or {}
            url = str(response.get("url") or "")
            if not (self.net_url_wanted(url) or self.net_text_wanted(url)):
                return
            status = _to_int(response.get("status"), 0)
            if status and not (200 <= status < 300):
                return
            request_id = str(params.get("requestId") or "")
            if not request_id:
                return
            if len(self._net_pending) > 400:
                self._net_pending.clear()
            self._net_pending[request_id] = url
        except Exception as exc:  # noqa: BLE001 - 单个事件解析失败不能打断收包
            logger.debug(f"{self.label} CDP 响应事件解析失败：{exc}")

    async def _on_cdp_finished(self, page: Any, params: dict) -> None:
        request_id = str(params.get("requestId") or "")
        url = self._net_pending.pop(request_id, None)
        if not url:
            return
        try:
            result = await page.send("Network.getResponseBody", {"requestId": request_id})
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}读取接口响应体失败（{url[:100]}）：{exc}")
            return
        body = result.get("body") or ""
        if not body or len(body) > NET_BODY_LIMIT:
            return
        if result.get("base64Encoded"):
            try:
                body = base64.b64decode(body).decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                return
        if self.net_text_wanted(url):
            await self._handle_net_text(url, body)
            return
        try:
            payload = json.loads(body.lstrip("\ufeff"))
        except (TypeError, ValueError):
            return
        await self._handle_net_payload(url, payload)

    def check_quiet(self) -> bool:
        """页面已打开但长时间没有任何数据时的诊断钩子（子类按需覆盖）。"""
        return False

    # ── 跨通道去重 ──
    _DEDUPE_STRIP = re.compile(r"[\s　]+")
    _DEDUPE_TRIM = " \t\r\n：:，,。.！!？?~～\"\"'“”‘’[]【】()（）"

    @classmethod
    def _fingerprint_text(cls, text: Any) -> str:
        """去重要用的文本指纹：抹掉空白与首尾标点，长句只留前 60 字。

        Hook 给的是干净 JSON，DOM 抓的是 innerText——同一条弹幕两边可能差一个
        空格、一个冒号、一个「[粉丝团]」前缀，所以先归一化再比。
        """
        value = cls._DEDUPE_STRIP.sub("", str(text or ""))
        value = value.strip(cls._DEDUPE_TRIM)
        return value[:60]

    @classmethod
    def _event_fingerprint(cls, event: LiveEvent) -> str:
        """同一件事在 Hook 与 DOM 两条通道里的指纹（统计类事件返回空 = 不去重）。"""
        if event is None or event.kind in (ev.ONLINE_STATS, ev.ROOM_STATS):
            return ""
        return "\x1f".join([
            str(event.kind or ""),
            cls._fingerprint_text(event.user),
            cls._fingerprint_text(event.content),
            cls._fingerprint_text(event.gift_name),
            str(event.gift_count or 0),
        ])

    def _duplicate_event(self, event: LiveEvent) -> bool:
        key = self._event_fingerprint(event)
        if not key:
            return False
        now = time.time()
        last = self._recent_events.get(key)
        # 字典别无限长：顺手清掉过期项
        if len(self._recent_events) > 400:
            self._recent_events = {
                k: ts for k, ts in self._recent_events.items() if now - ts < EVENT_DEDUPE_SECONDS
            }
        if last is not None and (now - last) < EVENT_DEDUPE_SECONDS:
            return True
        self._recent_events[key] = now
        return False

    async def emit(self, event: LiveEvent) -> None:
        """所有事件的总出口：先做跨通道去重，再交给上层。

        - JS Hook + DOM 轮询会重复收到同一条消息（截图里一条弹幕出现两行就是它）；
        - 完全空的聊天行也丢（DOM 里偶尔只剩用户名/头像的残行）；
        - 在线人数 / 观看统计不去重（数字本来就会反复更新）。
        """
        if event is not None:
            if event.kind == ev.CHAT and not str(event.content or "").strip():
                self._deduped += 1
                return
            if self._duplicate_event(event):
                self._deduped += 1
                logger.debug(f"{self.label}跨通道去重：{event.kind} / {event.user} / {event.content[:20]}")
                return
        await super().emit(event)

    async def _emit_hook_event(self, text: str) -> None:
        """console → 事件；解析失败只当普通日志，不能打断页面。"""
        if not text or not text.startswith("DY_MSG:"):
            return
        try:
            event = self.parse_console_message(text[len("DY_MSG:"):])
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label} JS Hook 消息解析失败：{exc}")
            return
        if event is None:
            return
        self._hook_events += 1
        await self._on_hook_event(event)

    async def _on_hook_event(self, event: LiveEvent) -> None:
        """线路1/4 的 Hook 事件出口：子类可以在这里先暂存（抖音字节礼物要等连击涨完）。"""
        await self.emit(event)

    async def _emit_ws_frame(self, text: str) -> None:
        """console 里的 ZBWS: 行 → 帧解析 → 事件；解析失败只记 debug，不能打断页面。"""
        prefix = ws_capture.FRAME_PREFIX
        try:
            frame = json.loads(text[len(prefix):])
        except (TypeError, ValueError):
            return
        if not isinstance(frame, dict):
            return
        if frame.get("dir") == "out":
            # 上行帧（进房 / 心跳 / 发弹幕）不是收到的事件，也不能算「已收到帧」，
            # 否则零帧检测和「弹幕通道已恢复」都会被自己的心跳骗过去。
            self._ws_out_frames += 1
            return
        self._ws_frames += 1
        try:
            events = self.parse_ws_frame(frame)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label} WS 帧解析失败：{exc}")
            return
        for event in events or []:
            if event is None:
                continue
            self._ws_events += 1
            await self.emit(event)

    def _route_console(self, text: str) -> None:
        """console 行按前缀分发：DY_MSG 走线路1，DY_DBG 只是诊断，ZBWS 走线路3。"""
        if not text:
            return
        if text.startswith("DY_MSG:"):
            asyncio.create_task(self._emit_hook_event(text))
        elif text.startswith("DY_DBG:"):
            # 注入脚本认不出某类消息时打的诊断（目前只有礼物名解析失败）：
            # 只写日志，不进事件流，也不弹界面。
            logger.info(f"{self.label} 页面 Hook 诊断：{text[len('DY_DBG:'):][:400]}")
        elif text.startswith(ws_capture.FRAME_PREFIX):
            asyncio.create_task(self._emit_ws_frame(text))

    def _on_console_playwright(self, msg: Any) -> None:
        """Playwright 的 console 回调是同步的，转成任务去发事件。"""
        try:
            text = msg.text if hasattr(msg, "text") else str(msg)
        except Exception:  # noqa: BLE001
            return
        self._route_console(text)

    def _on_console_cdp(self, params: dict) -> None:
        """CDP 的 Runtime.consoleAPICalled：args 里取字符串参数。"""
        for arg in params.get("args") or []:
            if isinstance(arg, dict) and arg.get("type") == "string":
                self._route_console(str(arg.get("value") or ""))

    def chat_selectors(self) -> list[str]:
        """当前生效的弹幕选择器列表（子类各自覆盖 CHAT_SELECTORS，基类不做平台判断）。"""
        return [item for item in self.CHAT_SELECTORS if item]

    def cookie_domain(self) -> str:
        """cookie 归属域名，默认取直播地址的主机名（带前导点）。"""
        return _pick_domain(self._url or self.room_url())

    def browser_profile_dir(self) -> Path | None:
        """采集要复用的持久化浏览器配置目录；默认 None = 每次用全新临时目录。

        有些平台（小红书）会把「只有 Cookie、没有设备指纹 / 本地状态」的新 profile
        判成环境异常直接跳安全验证页，这类源要覆盖成登录浏览器用的那份目录。
        """
        return None

    # ── 生命周期 ──
    async def _start(self) -> None:
        """校验依赖与配置，然后起后台采集任务（不阻塞调用方）。"""
        has_playwright = _playwright_available()
        browser = await asyncio.to_thread(cdp.find_browser, headless=self.headless())
        # 2026-12-16 用户日志：Playwright 的 node 驱动用 asyncio.create_subprocess_exec
        # 起进程，Windows 上的 CreateProcess 会同步卡住事件循环 1 秒。有能直接启动的
        # 浏览器就优先走 CDP（普通子进程在线程里起），Playwright 留作 CDP 起不来时的回退。
        self._prefer_cdp = browser is not None
        if not has_playwright or self._prefer_cdp:
            self._engine = "cdp"
        if not has_playwright and browser is None:
            self._error = (
                "网页采集需要浏览器：本机既没装 playwright，也没找到 Chrome / Edge。"
                "请安装 Chrome 或 Edge，或执行 python -m playwright install chromium"
            )
            logger.warning(f"{self.label}：{self._error}")
            return
        url = (self.room_url() or "").strip()
        if not url:
            raise RuntimeError(f"{self.label}未配置直播地址，请先在配置里填写直播间链接或房间号")
        if not url.startswith(("http://", "https://")):
            raise RuntimeError(f"{self.label}直播地址必须以 http:// 或 https:// 开头：{url}")
        restricted = restricted_environment()
        if restricted:
            # 受限令牌里 Chromium 连自己的进程间通道都建不起来：Playwright 与 CDP 都白搭。
            self._error = f"{self.label}采集不可用：{restricted}"
            logger.warning(f"{self.label}：{restricted}")
            return
        blocked = environment_block()
        if blocked:
            # 自检探的是 asyncio 的命名管道（Playwright 的 node 驱动要走它）。
            # CDP 直连只用普通子进程 + TCP，自检失败不代表它也起不来；有浏览器就继续。
            if browser is None:
                self._error = f"{self.label}采集不可用：{blocked}"
                logger.warning(f"{self.label}：{blocked}")
                return
            logger.warning(f"{self.label}：{blocked}（CDP 直连不受影响，继续尝试）")
        url, note = await self.prepare_url(url)
        if note:
            logger.info(f"{self.label}：{note}")
        self._url = url
        self._error = ""
        self._task = asyncio.create_task(self._loop())
        logger.info(f"{self.label}开始采集：{url}（headless={self.headless()}，间隔 {self.interval()} 秒）")

    async def _stop(self) -> None:
        """取消采集任务；任务的 finally 里会关闭浏览器上下文。"""
        task = self._task
        self._task = None
        if task is None:
            logger.info(f"{self.label}未在采集，无需停止")
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}停止时出现异常：{exc}")
        logger.info(f"{self.label}已停止采集")

    # ── 采集主循环 ──
    async def _loop(self) -> None:
        """外层循环：异常 → 记录 self._error → 退避 5/10/30 秒后重开浏览器。"""
        step = 0
        while True:
            try:
                await self._collect()
                step = 0
                # _collect 正常返回说明页面自己没了，短暂等待后再重开
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error = describe_source_error(self.label, exc)
                self._connected = False
                delay = BACKOFF_STEPS[min(step, len(BACKOFF_STEPS) - 1)]
                step += 1
                self._restarts += 1
                raw = f"{type(exc).__name__}: {exc}"[:300]
                logger.warning(f"{self.label}采集异常（第 {step} 次），{delay:.0f} 秒后重试：{self._error}（原始异常：{raw}）")
                restricted = restricted_environment()
                if restricted:
                    self._error = f"{self.label}采集已停止：{restricted}"
                    logger.warning(self._error)
                    return
                blocked = environment_block()
                if blocked and cdp.find_browser(self.headless()) is None:
                    # 环境本身不允许（Playwright 的管道起不来）且没有 CDP 兜底：
                    # 重试 100 次也是同一个错，只会在日志里刷屏，直接把结论抛给界面。
                    self._error = f"{self.label}采集已停止：{blocked}"
                    logger.warning(self._error)
                    return
                await asyncio.sleep(delay)

    async def _collect(self) -> None:
        """开一次浏览器会话，直到页面被关掉或任务被取消。

        有浏览器可用时默认走 CDP（普通子进程 + websocket，起浏览器在线程里，不堵事件循环）；
        只有 CDP 浏览器起不来才回退 Playwright。Playwright 驱动/内核在本机起不来
        （WinError 50 / 没有内核 / 没装）时照老规矩切到 CDP，并记住能用的那条。
        """
        if self._engine == "cdp":
            try:
                await self._collect_cdp()
            except cdp.CDPLaunchError as exc:
                if not self._prefer_cdp or not _playwright_available():
                    raise
                self._engine = "playwright"
                self._prefer_cdp = False
                logger.warning(
                    f"{self.label}：CDP 浏览器起不来（{str(exc)[:160]}），改用 Playwright"
                )
                await self._collect_playwright()
            return
        try:
            await self._collect_playwright()
        except Exception as exc:  # noqa: BLE001
            if self._engine or not _playwright_unusable(exc):
                raise
            self._engine = "cdp"
            self._prefer_cdp = False
            logger.warning(
                f"{self.label}：Playwright 起不来（{str(exc)[:160]}），改用 CDP 直连 Chromium"
            )
            await self._collect_cdp()

    async def _collect_playwright(self) -> None:
        """Playwright 通道（老路线，能跑就优先用它）。"""
        async_playwright = _load_playwright()
        browser: Any = None
        context: Any = None
        try:
            async with async_playwright() as pw:
                args = [
                    "--mute-audio",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--autoplay-policy=no-user-gesture-required",
                    # 别让后台节流把中控台每秒一次的 live/msg 轮询降频
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                ]
                profile = self.browser_profile_dir()
                if profile is not None:
                    context = await _launch_persistent_chromium(
                        pw, self.headless(), args, profile
                    )
                    browser = None
                    logger.debug(f"{self.label}复用持久化浏览器配置：{profile}")
                else:
                    browser = await _launch_chromium(pw, self.headless(), args)
                    context = await browser.new_context(
                        viewport={"width": 1280, "height": 800},
                        locale="zh-CN",
                        user_agent=USER_AGENT,
                    )
                # 抹掉 webdriver 痕迹，降低被判定为自动化的概率
                await context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                if self.HOOK_SCRIPT:
                    # 线路1：必须在页面脚本之前注入，晚了一步 Array.prototype.push 已经被抖音自己缓存了
                    await context.add_init_script(self.HOOK_SCRIPT)
                if self.WS_CAPTURE:
                    # 线路3：同样要赶在页面脚本之前（晚了 socket 已经建好、帧开始收了）
                    await context.add_init_script(self.ws_script())
                await self._apply_cookies(context)
                page = await context.new_page()
                if self.WS_CAPTURE:
                    page.on("websocket", lambda ws: self._note_ws_url(getattr(ws, "url", "")))
                page.set_default_timeout(POLL_TIMEOUT_MS)
                if self.console_watched():
                    page.on("console", self._on_console_playwright)
                if self.net_watched():
                    # 线路4：页面自己的轮询请求照常发，我们只旁路读响应
                    page.on("response", self._on_pw_response)
                logger.info(f"{self.label}打开直播页：{self._url}")
                await page.goto(self._url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                # 页面打开了才算真的连上（之前只看 running，失败了界面也显示"已连接"）
                self._connected = True
                self._opened_at = time.monotonic()
                # 首屏弹幕是异步渲染的，先给页面一点时间
                await asyncio.sleep(2.0)
                await self._poll_loop(page)
        finally:
            self._connected = False
            if context is not None:
                try:
                    await context.close()
                except Exception:  # noqa: BLE001
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _collect_cdp(self) -> None:
        """CDP 直连通道：普通子进程起 Chromium + websocket 控制，不经过 node.exe。"""
        browser: cdp.Browser | None = None
        try:
            profile = self.browser_profile_dir()
            if profile is not None:
                logger.debug(f"{self.label}复用持久化浏览器配置：{profile}")
            browser = await cdp.Browser.launch(
                headless=self.headless(),
                user_data_dir=profile,
                # UA 必须和 Playwright 那条路一致：默认 headless 的 UA 带 HeadlessChrome，
                # 抖音会按自动化页面处理，播放器和弹幕通道根本不初始化（线路1 页面开了零事件）。
                extra_args=(f"--user-agent={USER_AGENT}", "--lang=zh-CN"),
            )
            page = await browser.new_page()
            if self.WS_CAPTURE:
                page.on(
                    "Network.webSocketCreated",
                    lambda params: self._note_ws_url((params or {}).get("url")),
                )
            await page.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            if self.HOOK_SCRIPT:
                await page.add_init_script(self.HOOK_SCRIPT)
            if self.WS_CAPTURE:
                await page.add_init_script(self.ws_script())
            if self.console_watched():
                page.on("Runtime.consoleAPICalled", self._on_console_cdp)
            if self.net_watched():
                # 线路4：CDP 的事件回调是同步的，读 body 需要 await，转成任务
                self._net_pending.clear()
                page.on("Network.responseReceived", self._remember_cdp_response)
                page.on(
                    "Network.loadingFinished",
                    lambda params, p=page: asyncio.create_task(self._on_cdp_finished(p, params)),
                )
            await self._apply_cookies(page)
            logger.info(f"{self.label}打开直播页（CDP）：{self._url}")
            await page.goto(self._url, timeout=NAV_TIMEOUT_MS / 1000)
            self._connected = True
            self._opened_at = time.monotonic()
            await asyncio.sleep(2.0)
            await self._poll_loop(page)
        finally:
            self._connected = False
            if browser is not None:
                try:
                    await browser.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _poll_loop(self, page: Any) -> None:
        """按间隔轮询 DOM，把新出现的弹幕解析成事件发出。"""
        script = self._evaluate_script()
        interval = self.interval()
        self._next_page_check = time.monotonic() + self.PAGE_END_CHECK_SECONDS
        while True:
            await asyncio.sleep(interval)
            if page.is_closed():
                raise RuntimeError("直播页已被关闭，准备重新打开")
            if self.PAGE_END_HINTS and time.monotonic() >= self._next_page_check:
                self._next_page_check = time.monotonic() + self.PAGE_END_CHECK_SECONDS
                await self._check_page_end(page)
            try:
                lines = await page.evaluate(script)
            except Exception as exc:  # noqa: BLE001
                if page.is_closed():
                    raise RuntimeError("直播页已被关闭，准备重新打开") from exc
                self._poll_fails += 1
                if self._poll_fails >= POLL_FAIL_LIMIT:
                    raise RuntimeError(
                        f"{self.label}连续 {self._poll_fails} 轮读不出弹幕（{exc}），重开直播页"
                    ) from exc
                logger.debug(f"{self.label}读取弹幕失败（本轮跳过）：{exc}")
                continue
            self._poll_fails = 0
            self._polls += 1
            await self._tick()
            if isinstance(lines, list):
                await self._dispatch(lines)
            self.check_quiet()
            # check_quiet() 给出的「零帧/零数据」结论不能被下一轮直接抹掉；
            # 子类真正恢复（例如收到第一帧）时会自己清 _quiet_error。
            if self._error and not getattr(self, "_quiet_error", False):
                self._error = ""
                self._connected = True
                logger.info(f"{self.label}采集已恢复正常")

    async def _check_page_end(self, page: Any) -> None:
        """页面文案提示直播已结束 / 房间不存在时写 error，恢复后清掉。

        抖音网页版对下播房间仍会保留页面和心跳 WebSocket，但一条弹幕都不推；只靠
        「120 秒零消息」的断流告警太晚，也看不出根因。这里在原有 DOM 轮询里每 10 秒
        顺带判一次页面文案，界面直接显示「直播间当前无法采集」。
        """
        hint = await page_end_hint(page, self.PAGE_END_HINTS)
        if hint:
            if self._page_end_hint != hint:
                self._page_end_hint = hint
                self._quiet_error = True
                self._connected = False
                self._error = (
                    f"{self.label}：直播间当前无法采集（页面提示「{hint}」）。"
                    "请确认直播间正在直播、链接/房间号正确；开播后再重新开始监听"
                )
                logger.warning(self._error)
            return
        if self._page_end_hint:
            self._page_end_hint = ""
            self._quiet_error = False
            self._connected = True
            self._error = ""
            logger.info(f"{self.label}：直播间页面已恢复正常，继续采集")

    async def _tick(self) -> None:
        """每秒一次的钩子：留给子类做「等一等再发」的收尾（抖音连击礼物的静默结算）。"""
        return None

    async def _dispatch(self, lines: list[Any]) -> None:
        """逐行解析并发出事件，同一行文本只发一次。"""
        emitted = 0
        for raw in lines[-MAX_LINES_PER_POLL:]:
            text = _normalize(raw)
            if not text or len(text) > MAX_LINE_LEN:
                continue
            if self._is_seen(text):
                self._deduped += 1
                continue
            for event in self._parse_line(text):
                await self.emit(event)
                emitted += 1
        if emitted:
            logger.debug(f"{self.label}本轮发出 {emitted} 条事件")

    # ── 浏览器侧细节 ──
    def _evaluate_script(self) -> str:
        """生成在页面里执行的抓取脚本（返回最近若干行弹幕文本）。"""
        selectors = self.chat_selectors()
        if not selectors:
            raise RuntimeError(f"{self.label}未配置弹幕选择器，无法采集")
        payload = json.dumps(selectors, ensure_ascii=False)
        window = MAX_LINES_PER_POLL * 3
        return (
            "() => {"
            "  try {"
            f"    const selectors = {payload};"
            "    const nodes = document.querySelectorAll(selectors.join(','));"
            "    const out = [];"
            f"    for (const el of Array.from(nodes).slice(-{window})) {{"
            "      const text = (el.innerText || el.textContent || '').trim();"
            "      if (text) out.push(text);"
            "    }"
            f"    return out.slice(-{window});"
            "  } catch (err) { return []; }"
            "}"
        )

    def _cookie_items(self) -> list[dict[str, Any]]:
        """把 "k1=v1; k2=v2" 拆成 cookie 字典列表（Playwright / CDP 都认这个形状）。"""
        raw = (self.cookie() or "").strip()
        if not raw:
            return []
        domain = self.cookie_domain()
        items: list[dict[str, Any]] = []
        for part in raw.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            if not name:
                continue
            item: dict[str, Any] = {"name": name, "value": value.strip()}
            if domain:
                item["domain"] = domain
                item["path"] = "/"
            else:
                item["url"] = self._url
            items.append(item)
        return items

    def guest_cookie_hint(self) -> str:
        """游客身份下"会少收哪类消息"的提示文案；不需要提示的源返回空串。

        抖音网页版是典型案例：没有登录 cookie 时聊天/点赞/进场照常，礼物一条都不推。
        文案由子类给（原因各不相同），基类只负责在启动时把它写进日志。
        """
        return ""

    async def _apply_cookies(self, context: Any) -> None:
        """注入配置里粘贴的 cookie 原文，失败只告警不影响采集。"""
        if self.browser_profile_dir() is not None:
            # 复用登录浏览器配置时，配置里那份 cookie 可能是旧的（登录后浏览器又刷新过
            # web_session / RWP token），再注入会把新登录态覆盖回旧值。登录态以这份
            # profile 为准，「自动获取Cookie」写的也是它。
            logger.debug(f"{self.label}复用浏览器配置，跳过 Cookie 注入（登录态以浏览器配置为准）")
            return
        items = self._cookie_items()
        if not items:
            logger.debug(f"{self.label}未配置 cookie，以游客身份打开直播页")
            hint = self.guest_cookie_hint()
            if hint:
                # 用 warning 而不是 debug：这是"界面看着正常但少一类消息"的唯一线索
                logger.warning(f"【游客身份】{self.label}{hint}")
            return
        try:
            await context.add_cookies(items)  # type: ignore[arg-type]
            logger.debug(f"{self.label}已注入 {len(items)} 个 cookie")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"{self.label}cookie 注入失败（继续以游客身份采集）：{exc}")

    # ── 文案解析 ──
    def _parse_line(self, line: str) -> list[LiveEvent]:
        """把一行弹幕文本解析成事件列表；解析不出特征就按普通聊天处理。"""
        text = _normalize(line)
        if not text:
            return []
        user, content = self._split_user(text)
        # 形如「用户名：内容」的行，正文里出现「来了」大多只是真聊天，
        # 所以要求特征词必须正好落在正文开头，避免把普通弹幕误判成进场/关注。
        strict = bool(user)
        body = content or text
        gift = self._match_gift(text, body, user)
        if gift:
            return gift
        for hints, kind, action in (
            (self.MEMBER_HINTS, ev.MEMBER, ""),
            (self.SOCIAL_HINTS, ev.SOCIAL, "follow"),
            (self.LIKE_HINTS, ev.LIKE, ""),
        ):
            hit = self._find_hint(body, hints, strict)
            if hit is None:
                continue
            index, hint = hit
            name = user or self._user_before(body, index) or self._name_from_rest(body, hint)
            raw: dict[str, Any] = {"text": text, "platform": self.name}
            if action:
                raw["action"] = action
            return [LiveEvent(kind=kind, user=name or "观众", source=self.name, raw=raw)]
        online = self._match_online(body)
        if online:
            return online
        return [
            LiveEvent(
                kind=ev.CHAT,
                user=user or "观众",
                content=body,
                source=self.name,
                raw={"text": text, "platform": self.name},
            )
        ]

    @staticmethod
    def _split_user(text: str) -> tuple[str, str]:
        """拆「用户名 / 正文」：全角冒号优先（用户名里可以带时间戳里的 ASCII 冒号与空格），
        再退到 ASCII 冒号；拆不出就返回 ("", 原文)。"""
        match = _SEP_FULL_RE.match(text) or _SEP_ASCII_RE.match(text)
        if not match:
            return "", text
        user = (match.group("user") or "").strip()
        content = (match.group("content") or "").strip()
        if not user or not content or len(user) > 24:
            return "", text
        return user, content

    @staticmethod
    def _user_before(text: str, index: int) -> str:
        """取特征词前面的最后一个词当作用户名。"""
        prefix = text[: max(0, index)].strip(" ，,。!！:：[]【】\t")
        if not prefix:
            return ""
        return prefix.split(" ")[-1].strip(" ，,。!！:：[]【】")

    @staticmethod
    def _name_from_rest(text: str, hint: str) -> str:
        """特征词在行首时（如「来了 小可爱」），从剩余文本里猜用户名。"""
        candidate = text.replace(hint, " ").strip(" ，,。!！:：[]【】\t")
        if 0 < len(candidate) <= 20 and " " not in candidate:
            return candidate
        return ""

    @staticmethod
    def _find_hint(body: str, hints: tuple[str, ...], strict: bool) -> tuple[int, str] | None:
        """找特征词位置；strict=True 时只认正文开头出现的情况。"""
        for hint in hints:
            index = body.find(hint)
            if index < 0:
                continue
            if strict and index != 0:
                continue
            return index, hint
        return None

    def _match_gift(self, text: str, body: str, user: str) -> list[LiveEvent]:
        """识别送礼物：优先「送出了 X ×N」，其次「[礼物] X」。"""
        match = _GIFT_SEND_RE.search(body)
        if match:
            name = (match.group("name") or "").strip(" ，,。!！:：[]【】")
            count = max(1, _to_int(match.group("count"), 1))
            owner = user or self._user_before(body, match.start())
            return [
                LiveEvent(
                    kind=ev.GIFT,
                    user=owner or "观众",
                    gift_name=name or "礼物",
                    gift_count=count,
                    source=self.name,
                    raw={"text": text, "platform": self.name},
                )
            ]
        if not _GIFT_BRACKET_RE.search(body):
            return []
        rest = _GIFT_BRACKET_RE.sub(" ", body).strip()
        count = 1
        counted = _GIFT_COUNT_RE.search(rest)
        if counted:
            count = max(1, _to_int(counted.group("count"), 1))
            rest = rest[: counted.start()].strip()
        name = rest.strip(" ，,。!！:：[]【】") or "礼物"
        owner = user or self._user_before(body, 0)
        return [
            LiveEvent(
                kind=ev.GIFT,
                user=owner or "观众",
                gift_name=name,
                gift_count=count,
                source=self.name,
                raw={"text": text, "platform": self.name},
            )
        ]

    def _match_online(self, body: str) -> list[LiveEvent]:
        """识别在线人数文案（只在短行里匹配，避免把聊天内容当人数）。"""
        if len(body) > 24:
            return []
        match = _ONLINE_RE.search(body)
        if not match:
            return []
        count = _to_int(match.group("count"), 0)
        if count <= 0:
            return []
        return [
            LiveEvent(
                kind=ev.ONLINE_STATS,
                user="",
                content=str(count),
                source=self.name,
                raw={"text": body, "online": count, "platform": self.name},
            )
        ]

    # ── 去重 ──
    def _is_seen(self, text: str) -> bool:
        """最近 500 行里出现过就返回 True，同时把这一行登记进去。"""
        if text in self._seen_set:
            return True
        if self._seen.maxlen and len(self._seen) >= self._seen.maxlen:
            oldest = self._seen[0]
            self._seen_set.discard(oldest)
        self._seen.append(text)
        self._seen_set.add(text)
        return False

    def status(self) -> dict[str, Any]:
        """在基类状态上补充采集侧指标，方便前端排查。"""
        base = super().status()
        base.update(
            {
                "url": self._url,
                "headless": self.headless(),
                "interval": self.interval(),
                "selectors": self.chat_selectors(),
                "polls": self._polls,
                "deduped": self._deduped,
                "restarts": self._restarts,
                "hookEvents": self._hook_events,
                "wsFrames": self._ws_frames,
                "wsOutFrames": self._ws_out_frames,
                "wsEvents": self._ws_events,
                "netFrames": self._net_frames,
                "netEvents": self._net_events,
            }
        )
        return base
