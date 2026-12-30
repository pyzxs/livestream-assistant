# -*- coding: UTF-8 -*-
"""抖音直播间弹幕抓取（实验性）。

做法：用浏览器打开直播间网页（默认 CDP 直连，起不来才回退 Playwright），
通过 CDP 的 Network.webSocketFrameReceived 旁路页面自身的弹幕 WebSocket
（签名交给页面里的 webmssdk 完成），
再用极简 protobuf 解析 PushFrame / Response / 各类 Message。

优点：不依赖 X-Bogus 算法，页面能播就能抓；缺点：需要浏览器，
且抖音 protobuf 字段偶有调整，解析失败时会记录原始帧便于排查。

**2026-11 实测**：抖音网页端在部分会话里不再建经典弹幕推送连接
（`/webcast/im/push`、PushFrame + protobuf），页面上只剩
`wss://frontier-*.douyin.com/ws/v2`（新的 IM 网关），且未登录页面还会被降级成游客态。
这时整条链路「连上了、但 frames 一直是 0」，界面却显示"已连接"，主播根本不知道
互动消息没进来。所以这里加了「连上却没有任何弹幕通道数据」的判定（见 NO_DATA_AFTER），
把结论写进 error，让界面如实显示采集中断和原因。
"""
from __future__ import annotations

import asyncio
import base64
import time
from typing import Any

from loguru import logger

from src.config import DATA_DIR
from src.utils.sources import cdp as cdp_browser
from src.utils.sources import douyin_login, douyin_room
from src.utils.sources.base import LiveSource
from src.utils.sources.web_base import (
    BACKOFF_STEPS,
    PAGE_END_CHECK_SECONDS,
    USER_AGENT,
    _playwright_unusable,
    _playwright_available,
    describe_source_error,
    environment_block,
    page_end_hint,
    restricted_environment,
)

PROFILE_DIR = DATA_DIR / "douyin_profile"

# 连上页面后多久还没收到**任何** websocket 帧，就判定"弹幕通道没通"。
# 正常直播间即使没人说话，服务端也会每几秒推心跳/统计帧；25 秒一条都没有，
# 说明页面压根没把弹幕通道建起来（未登录被降级 / 抖音改了通道 / 被风控），
# 继续显示"已连接"就是在骗主播。
NO_DATA_AFTER = 25.0

# 页面「开起来撑过这么久」才算正常会话，退避计数清零。
# 短于这个时长就返回（房间不存在、登录墙、被风控立刻关页）说明重开也不会好，
# 必须走 BACKOFF_STEPS，否则就是每 1 秒重开一个 Chromium。
STABLE_SECONDS = 60.0

# 连续多少次读不到页面标题就判定页面失联、拆掉重连（循环每秒一探）。
TITLE_FAIL_LIMIT = 5


def no_data_hint(label: str, seconds: float) -> str:
    """「页面打开了但一条弹幕数据都没有」时给用户看的结论（界面按 error 显示）。"""
    return (
        f"{label}已打开直播间页面，但 {seconds:.0f} 秒内没有收到任何弹幕通道数据"
        "（正常直播间即使没人发言也会有心跳/统计帧）。"
        "常见原因：① 登录 Cookie 失效、页面被降级成游客态（抖音现在对未登录页面不下发弹幕）；"
        "② 抖音改了网页弹幕通道（页面只剩 frontier IM 连接）。"
        "请先重新「自动获取Cookie」再试；仍无数据请改用「抖音（网页）」源。"
    )


def _parse_cookie(cookie: str) -> list[dict[str, Any]]:
    out = []
    for part in (cookie or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name, value = name.strip(), value.strip()
        if not name:
            continue
        out.append({"name": name, "value": value, "domain": ".douyin.com", "path": "/"})
    return out


from src.utils.sources.douyin_proto import DouyinDecoder  # noqa: E402  (字段解析统一放这里，伴侣/网页两个源共用)


class DouyinSource(LiveSource):
    name = "douyin"
    label = "抖音直播间"

    def __init__(self, cfg, handler) -> None:
        super().__init__(cfg, handler)
        self._task: asyncio.Task | None = None

        self._decoder = DouyinDecoder()
        self._stop_flag = asyncio.Event()
        self._frames = 0
        self._decoded = 0
        self._restarts = 0
        # "playwright" / "cdp"：有浏览器时默认走 CDP，起不来才回退 Playwright
        self._engine = ""
        self._prefer_cdp = False
        self._has_browser = False
        # 连上页面的时刻（monotonic）与"已经报过没有弹幕数据"的标记
        self._connected_at = 0.0
        self._no_data = False
        # 页面显示「直播已结束 / 直播间不存在」时的结论（和 _no_data 分开：下播房间心跳帧照样来，
        # frames > 0，零帧判定不会触发，但一条弹幕都没有）
        self._ended_hint = ""
        self._next_end_check = 0.0

    def _live_url(self) -> str:
        conf = self.cfg.sources.douyin
        url = (conf.live_url or "").strip()
        # 界面上的"直播间 ID"写在 sources.douyin.live_room_id，老配置也有人写在顶层 live_room_id，
        # 两个都认；只填房间号也直接拼成直播间地址。
        room = (getattr(conf, "live_room_id", "") or "").strip()
        if not room:
            room = str(getattr(self.cfg, "live_room_id", "") or "").strip()
        if not url and room:
            url = room
        if url and "://" not in url:
            if not url.isdigit():
                raise RuntimeError(
                    f"抖音直播间地址格式不对：{url}（应形如 https://live.douyin.com/123456789，或直接填房间号）"
                )
            url = f"https://live.douyin.com/{url}"
        if not url:
            raise RuntimeError("请先填写抖音直播间地址或房间号，例如 https://live.douyin.com/123456789")
        if not url.startswith(("http://", "https://")):
            raise RuntimeError(f"抖音直播间地址必须以 http:// 或 https:// 开头：{url}")
        return url

    async def _start(self) -> None:
        conf = self.cfg.sources.douyin
        headless = bool(getattr(conf, "headless", True))
        browser = await asyncio.to_thread(cdp_browser.find_browser, headless=headless)
        self._has_browser = browser is not None
        has_playwright = _playwright_available()
        # 2026-12-16 用户日志：Playwright 的 node 驱动用 asyncio.create_subprocess_exec
        # 起进程，Windows 上的 CreateProcess 会同步卡住事件循环 1 秒。有浏览器就优先 CDP
        # （普通子进程在线程里起），CDP 起不来再回退 Playwright。
        self._prefer_cdp = self._has_browser
        if not has_playwright or self._prefer_cdp:
            self._engine = "cdp"
        if not has_playwright and not self._has_browser:
            raise RuntimeError(
                "抖音抓取需要浏览器：本机既没装 playwright，也没找到 Chrome / Edge。"
                "请安装 Chrome 或 Edge（Windows 自带 Edge 即可），"
                "或执行 python -m playwright install chromium"
            )
        url = self._live_url()
        restricted = restricted_environment()
        if restricted:
            # 受限令牌（沙箱 / 低完整性）里 Chromium 自己都起不来：
            # Playwright 与 CDP 是同一个死结，别再开任务无限重试。
            self._error = f"{self.label}采集不可用：{restricted}"
            logger.warning(f"{self.label}：{restricted}")
            return
        blocked = environment_block()
        if blocked:
            if not self._has_browser:
                self._error = f"{self.label}采集不可用：{blocked}"
                logger.warning(f"{self.label}：{blocked}")
                return
            logger.warning(f"{self.label}：{blocked}（CDP 直连不受影响，继续尝试）")
        url, note = await self.prepare_url(url)
        if note:
            logger.info(f"{self.label}：{note}")
        # 游客身份（没有登录 cookie）时抖音不下发 WebcastGiftMessage：
        # 聊天/点赞/进场照常，礼物一条都不来。启动时说一句，否则界面只显示「礼物 0」，
        # 看起来像解码坏了（2026-12 排查了一整天，见 douyin_login 模块注释）。
        gift_hint = douyin_login.guest_gift_hint(getattr(conf, "cookie", ""))
        if gift_hint:
            logger.warning(f"【游客身份】{self.label}：{gift_hint}")
        self._stop_flag.clear()
        self._task = asyncio.create_task(self._run(url), name="douyin-source")

    async def prepare_url(self, url: str) -> tuple[str, str]:
        """19 位内部 room_id → 网页房间号 web_rid（地址里的号填错时页面只会报「服务器开小差」）。"""
        room = douyin_room.extract_digits(url)
        if douyin_room.is_room_id(room):
            web_rid = await douyin_room.to_web_rid(room)
            return (
                f"https://live.douyin.com/{web_rid}",
                f"填的是 19 位 room_id {room}，已换成网页房间号 {web_rid}",
            )
        return url, ""

    async def _stop(self) -> None:
        self._stop_flag.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self, url: str) -> None:
        """外层重试：浏览器/网络抖动时退避后重开，并把原因写进 _error 供界面显示。

        以前这里没有 try/except，任务里抛的异常被直接丢掉，界面一直显示"已连接"
        但 frames 永远是 0。
        """
        step = 0
        while not self._stop_flag.is_set():
            started = time.monotonic()
            try:
                if self._engine == "cdp":
                    try:
                        await self._run_once_cdp(url)
                    except cdp_browser.CDPLaunchError as exc:
                        if not self._prefer_cdp or not _playwright_available():
                            raise
                        self._engine = "playwright"
                        self._prefer_cdp = False
                        logger.warning(
                            f"{self.label}：CDP 浏览器起不来（{str(exc)[:160]}），改用 Playwright"
                        )
                        await self._run_once_playwright(url)
                else:
                    await self._run_once_playwright(url)
                # _run_once 正常返回说明页面被关掉了（或被静默关掉）。
                # 只有「撑过一段时间」的会话才把退避清零；页面一开就退的
                # 死循环（登录墙、房间不存在）必须走退避，否则就是每 1 秒
                # 重开一个 Chromium，把机器拖死。
                if time.monotonic() - started >= STABLE_SECONDS:
                    step = 0
                    await asyncio.sleep(1.0)
                else:
                    delay = BACKOFF_STEPS[min(step, len(BACKOFF_STEPS) - 1)]
                    step += 1
                    self._restarts += 1
                    logger.warning(
                        f"抖音直播页开了 {time.monotonic() - started:.0f} 秒就退出，"
                        f"{delay:.0f} 秒后重开（第 {step} 次）"
                    )
                    await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._connected = False
                self._error = describe_source_error(self.label, exc)
                delay = BACKOFF_STEPS[min(step, len(BACKOFF_STEPS) - 1)]
                step += 1
                self._restarts += 1
                raw = f"{type(exc).__name__}: {exc}"[:300]
                logger.warning(f"抖音采集异常（第 {step} 次），{delay:.0f} 秒后重试：{self._error}（原始异常：{raw}）")
                if not self._engine and _playwright_unusable(exc):
                    # Playwright 的 node 驱动本机起不来：下一轮直接走 CDP 直连
                    self._engine = "cdp"
                    self._prefer_cdp = False
                    logger.warning(f"{self.label}：Playwright 起不来，改用 CDP 直连 Chromium")
                restricted = restricted_environment()
                if restricted:
                    self._error = f"抖音采集已停止：{restricted}"
                    logger.warning(self._error)
                    return
                blocked = environment_block()
                if blocked and not self._has_browser:
                    # 环境级失败（复制 stderr 句柄被拒等）：重试不会变好，别再刷日志
                    self._error = f"抖音采集已停止：{blocked}"
                    logger.warning(self._error)
                    return
                await asyncio.sleep(delay)

    async def _run_once_playwright(self, url: str) -> None:
        from playwright.async_api import async_playwright

        conf = self.cfg.sources.douyin
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as p:
            launch_extra: dict[str, Any] = {}
            if not cdp_browser.has_local_chromium():
                # 没内置内核时用系统 Edge（安装包不带 Chromium）
                launch_extra["channel"] = "msedge"
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=bool(conf.headless),
                **launch_extra,
                # 和网页通道同一套伪装：headless 默认 UA（HeadlessChrome/...）+ navigator.webdriver
                # 会被抖音认成自动化页面，播放器和弹幕通道根本不初始化（表现为「页面开了、25 秒零帧」）
                args=[
                    "--mute-audio",
                    "--autoplay-policy=no-user-gesture-required",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                ],
                viewport={"width": 1280, "height": 800},
                locale="zh-CN",
                user_agent=USER_AGENT,
            )
            try:
                await context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                cookies = _parse_cookie(conf.cookie)
                if cookies:
                    await context.add_cookies(cookies)  # type: ignore[arg-type]
                page = await context.new_page()
                cdp = await context.new_cdp_session(page)
                await cdp.send("Network.enable")

                async def on_frame(params: dict[str, Any]) -> None:
                    if params.get("response", {}).get("opcode") != 2:
                        return
                    payload = params["response"].get("payloadData") or ""
                    try:
                        raw = base64.b64decode(payload)
                    except Exception:
                        return
                    self._frames += 1
                    if self._no_data:
                        # 通道恢复出数据了，撤掉之前"没有弹幕数据"的结论
                        self._no_data = False
                        self._connected = True
                        self._error = ""
                    try:
                        items = self._decoder.decode_frame(raw)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(f"抖音帧解析异常：{exc}")
                        return
                    for item in items:
                        self._decoded += 1
                        await self.emit(item)

                cdp.on("Network.webSocketFrameReceived", on_frame)
                logger.info(f"打开抖音直播间：{url}")
                await page.goto(url, timeout=45000, wait_until="domcontentloaded")
                self._connected = True
                self._error = ""
                self._connected_at = time.monotonic()
                self._no_data = False
                self._next_end_check = time.monotonic() + PAGE_END_CHECK_SECONDS
                # 页面需要用户手势才会自动播放，这里点一下视频区域并静音
                try:
                    await page.mouse.click(640, 400)
                except Exception:
                    pass
                title_fails = 0
                while not self._stop_flag.is_set():
                    await asyncio.sleep(1.0)
                    if time.monotonic() >= self._next_end_check:
                        self._next_end_check = time.monotonic() + PAGE_END_CHECK_SECONDS
                        self._set_page_end(await page_end_hint(page))
                    self._check_quiet()
                    await self._settle_gifts()
                    try:
                        title = await page.title()
                        if not title:
                            logger.debug("页面标题为空，可能被风控")
                        title_fails = 0
                    except Exception as exc:  # noqa: BLE001
                        # 一次读不到标题就拆掉整个浏览器代价太大（CDP 偶发超时很常见），
                        # 连续多次都问不到才是页面真的失联，并把原因写给界面看。
                        title_fails += 1
                        if title_fails >= TITLE_FAIL_LIMIT:
                            self._error = (
                                f"抖音直播页已失联（连续 {title_fails} 次读不到页面标题）：{exc}"
                            )
                            logger.warning(self._error)
                            break
            finally:
                await self._settle_gifts(force=True)
                self._connected = False
                try:
                    await context.close()
                except Exception:
                    pass

    def _set_page_end(self, hint: str) -> None:
        """页面文案提示直播已结束 / 房间不存在时的状态（恢复后自己清掉）。"""
        hint = str(hint or "")
        if hint:
            if self._ended_hint != hint:
                self._ended_hint = hint
                self._connected = False
                self._error = (
                    f"{self.label}：直播间当前无法采集（页面提示「{hint}」）。"
                    "请确认直播间正在直播、链接/房间号正确；开播后再重新开始监听"
                )
                logger.warning(self._error)
            return
        if self._ended_hint:
            self._ended_hint = ""
            self._error = ""
            self._connected = True
            logger.info(f"{self.label}：直播间页面已恢复正常，继续采集")

    def _check_quiet(self, now: float | None = None) -> bool:
        """连上页面却一条弹幕通道数据都没有时，给出结论并写进 error。

        正常直播间即使没人发言，服务端也会推心跳/统计帧；frames 长时间为 0 就说明
        弹幕通道压根没建起来。以前这种情况界面一直显示"已连接"、frames 永远是 0，
        主播只能看到互动消息一条没有却查不出原因。
        """
        if self._frames or not self._connected_at:
            return False
        stamp = time.monotonic() if now is None else float(now)
        if stamp - self._connected_at < NO_DATA_AFTER:
            return False
        if not self._no_data:
            self._no_data = True
            # 页面打开不等于采集成功：连接徽章也要跟着变成"采集中断"
            self._connected = False
            self._error = no_data_hint(self.label, NO_DATA_AFTER)
            logger.warning(self._error)
        return True

    async def _settle_gifts(self, force: bool = False) -> None:
        """把静默够久的连击礼物结算出来（每秒一次；收尾时 force=True 全部结掉）。

        礼物连击的结束帧（repeatEnd=1）丢了就不能永远等下去，见 DouyinDecoder.drain。
        """
        try:
            items = self._decoder.drain(force=force)
        except Exception as exc:  # noqa: BLE001 - 结算失败不许打断采集
            logger.debug(f"抖音礼物结算失败：{exc}")
            return
        for item in items:
            self._decoded += 1
            try:
                await self.emit(item)
            except Exception as exc:  # noqa: BLE001 - 单条礼物失败不拖垮采集
                logger.warning(f"抖音推送礼物事件失败：{exc}")

    async def _run_once_cdp(self, url: str) -> None:
        """CDP 直连：普通子进程起 Chromium，再用 websocket 旁路弹幕，不经过 node.exe。"""
        conf = self.cfg.sources.douyin
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        browser = None
        try:
            browser = await cdp_browser.Browser.launch(
                headless=bool(conf.headless),
                user_data_dir=PROFILE_DIR,
                extra_args=[f"--user-agent={USER_AGENT}", "--lang=zh-CN"],
            )
            page = await browser.new_page()
            await page.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            cookies = _parse_cookie(conf.cookie)
            if cookies:
                await page.add_cookies(cookies)
            await page.send("Network.enable")

            async def on_frame(params: dict[str, Any]) -> None:
                if params.get("response", {}).get("opcode") != 2:
                    return
                payload = params["response"].get("payloadData") or ""
                try:
                    raw = base64.b64decode(payload)
                except Exception:
                    return
                self._frames += 1
                if self._no_data:
                    # 通道恢复出数据了，撤掉之前"没有弹幕数据"的结论
                    self._no_data = False
                    self._connected = True
                    self._error = ""
                try:
                    items = self._decoder.decode_frame(raw)
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"抖音帧解析异常：{exc}")
                    return
                for item in items:
                    self._decoded += 1
                    await self.emit(item)

            page.on("Network.webSocketFrameReceived", on_frame)
            logger.info(f"打开抖音直播间（CDP）：{url}")
            await page.goto(url, timeout=45.0)
            self._connected = True
            self._error = ""
            self._connected_at = time.monotonic()
            self._no_data = False
            self._next_end_check = time.monotonic() + PAGE_END_CHECK_SECONDS
            # 页面需要用户手势才会自动播放，这里点一下视频区域（已静音）
            try:
                await page.click(640, 400)
            except Exception:  # noqa: BLE001
                pass
            title_fails = 0
            while not self._stop_flag.is_set():
                await asyncio.sleep(1.0)
                if time.monotonic() >= self._next_end_check:
                    self._next_end_check = time.monotonic() + PAGE_END_CHECK_SECONDS
                    self._set_page_end(await page_end_hint(page))
                self._check_quiet()
                await self._settle_gifts()
                try:
                    if not await page.title():
                        logger.debug("页面标题为空，可能被风控")
                    title_fails = 0
                except Exception as exc:  # noqa: BLE001
                    title_fails += 1
                    if title_fails >= TITLE_FAIL_LIMIT:
                        self._error = (
                            f"抖音直播页已失联（连续 {title_fails} 次读不到页面标题）：{exc}"
                        )
                        logger.warning(self._error)
                        break
        finally:
            await self._settle_gifts(force=True)
            self._connected = False
            if browser is not None:
                try:
                    await browser.close()
                except Exception:  # noqa: BLE001
                    pass

    def status(self) -> dict[str, Any]:
        base = super().status()
        base.update(
            {
                "frames": self._frames,
                "decoded": self._decoded,
                "restarts": self._restarts,
                "online": self._decoder.online,
                # 礼物：收到的礼物帧数 + 还在等结束帧的连击笔数（界面/排查都能看出礼物有没有进来）
                "gifts": self._decoder.gift_frames,
                "giftPending": self._decoder.pending_gifts,
                "unknownMethods": sorted(self._decoder.unknown_methods)[:10],
                # 页面连上了但一条弹幕通道数据都没有（见 NO_DATA_AFTER）
                "noData": self._no_data,
            }
        )
        return base