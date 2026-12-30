# -*- coding: UTF-8 -*-
"""网页采集的浏览器层：直接启动 Chromium + CDP，不依赖 Playwright 的 node 驱动。

为什么不用 Playwright 起浏览器：

- Playwright 的 Python 端要先用 ``asyncio.create_subprocess_exec`` 拉起自带的
  ``node.exe``，Windows 上这条路径会建**命名管道**、还要把 ``stderr`` 句柄复制给
  子进程；沙箱 / 受控环境 / 某些打包版里这一步被系统拒绝
  （``[WinError 50] 不支持该请求``），采集连浏览器都到不了。
- 就算 node 起来了，打包版还要求把 Chromium 内核塞进
  ``playwright/driver/package/.local-browsers``；漏了就是
  ``Executable doesn't exist``。

本模块只做两件事：用**普通子进程**（匿名管道）起一个 Chromium，然后走
``ws://127.0.0.1:<port>`` 上的 CDP 协议控制它。这条链路和「能不能起 node.exe」
彻底解耦，也能直接复用系统里已有的 Chrome / Edge（打包版可以不背浏览器内核）。

对外接口刻意做得像 Playwright 的一小部分：

    browser = await Browser.launch(headless=True)
    page = await browser.new_page()
    await page.add_cookies([...])            # 可选，页面还没打开时先注入
    await page.goto(url, timeout=45)
    value = await page.evaluate("document.title")
    page.on("Network.webSocketFrameReceived", callback)   # 抖音旁路 websocket
    await browser.close()
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable

from loguru import logger
from websockets.asyncio.client import connect

from src.core.proc import hidden_kwargs

# ── 启动参数 ──
LAUNCH_TIMEOUT = 30.0        # 等 DevToolsActivePort 出现的上限（秒）
DEFAULT_NAV_TIMEOUT = 45.0   # 打开页面的上限（秒）
DEFAULT_CDP_TIMEOUT = 30.0   # 单条 CDP 命令的上限（秒）
# 停止监听时的关闭上限：正常一两百毫秒就能关完，这里只兜底「浏览器没响应」。
# 不能让 websockets 默认的 10 秒握手、Browser.close 的 5 秒等待、逐页关页的 30 秒
# 串到停止按钮上（2026-12-23 用户：「每次停止侦听，都要等很久」）。
BROWSER_CLOSE_COMMAND_TIMEOUT = 0.6
WS_CLOSE_TIMEOUT = 0.4
KILL_WAIT_TIMEOUT = 1.0
MAX_WS_SIZE = 64 * 1024 * 1024

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 全屏/无头都加的开关：别弹首启引导、别联网做后台事、别因为我们静音而停掉视频
_BASE_ARGS: tuple[str, ...] = (
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-features=Translate,MediaRouter,OptimizationHints",
    "--metrics-recording-only",
    "--mute-audio",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-blink-features=AutomationControlled",
    "--disable-dev-shm-usage",
    # 无头 / 最小化时 Chromium 会把后台定时器降到 1 分钟一次；中控台每秒轮询
    # live/msg，被降频后会看起来像「接口停了」，这里显式关掉节流。
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--no-sandbox",
    "--window-size=1280,800",
    "--lang=zh-CN",
)


class CDPError(RuntimeError):
    """CDP 通信 / 启动失败。"""


class CDPLaunchError(CDPError):
    """浏览器没起来 / 调试端口连不上：调用方可以换另一条通道再试。"""


class BrowserNotFound(CDPLaunchError):
    """本机找不到可用的 Chromium（既没有内置，也没有 Chrome/Edge）。"""


# ── 找浏览器 ──
def has_local_chromium() -> bool:
    """本机有没有 Playwright 能直接用的内核：包内 .local-browsers 或 %LOCALAPPDATA%\\ms-playwright。

    都没有才需要退回系统 Edge（channel="msedge"）。
    """
    if has_bundled_chromium():
        return True
    try:
        import glob as _glob  # noqa: PLC0415

        return any(_glob.glob(pattern) for pattern in _ms_playwright_globs())
    except Exception:  # noqa: BLE001
        return False


def has_bundled_chromium() -> bool:
    """Playwright 包里是不是带着 Chromium 内核（打包时用 --no-browsers 就没有）。

    没有内核时 Playwright 只能驱动系统浏览器：Windows 上就是 channel="msedge"。
    """
    try:
        import playwright  # noqa: PLC0415

        base = Path(playwright.__file__).resolve().parent / "driver" / "package" / ".local-browsers"
        return any(base.glob("chromium-*"))
    except Exception:  # noqa: BLE001
        return False


def _bundled_roots() -> list[Path]:
    """打包后的资源根目录（PyInstaller 解包目录 / exe 所在目录）。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    return roots


def _browser_globs(root: Path) -> list[str]:
    """内置内核的两种布局：完整 Chromium、headless shell。"""
    return [
        str(root / "playwright" / "driver" / "package" / ".local-browsers" / "chromium-*" / "chrome-win64" / "chrome.exe"),
        str(root / "playwright" / "driver" / "package" / ".local-browsers" / "chromium_headless_shell-*" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"),
        str(root / "browsers" / "chromium-*" / "chrome-win64" / "chrome.exe"),
    ]


def _ms_playwright_globs() -> list[str]:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    base = Path(local) / "ms-playwright"
    return [
        str(base / "chromium-*" / "chrome-win64" / "chrome.exe"),
        str(base / "chromium_headless_shell-*" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"),
    ]


def _system_globs() -> list[str]:
    """系统里装好的 Chrome / Edge（Windows 默认有 Edge，等于永远有浏览器）。"""
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    patterns = [
        str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        str(Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe") if local else "",
        str(Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
    ]
    return [item for item in patterns if item]


def _version_key(path: str) -> tuple[int, ...]:
    """从 ...chromium-1255/... 里取版本号，用于挑最新的一个。"""
    for part in Path(path).parts:
        if "-" in part:
            tail = part.rsplit("-", 1)[-1]
            if tail.isdigit():
                return tuple(int(ch) for ch in tail)
    return (0,)


def _first(candidates: Iterable[str], prefer_shell: bool = False) -> Path | None:
    existing: list[str] = []
    for pattern in candidates:
        if not pattern:
            continue
        existing.extend(glob.glob(pattern))
    if not existing:
        return None

    def rank(path: str) -> tuple[int, tuple[int, ...]]:
        is_shell = "headless-shell" in path.lower()
        return (1 if is_shell == prefer_shell else 0, _version_key(path))

    existing.sort(key=rank, reverse=True)
    return Path(existing[0])


def bundled_browser(prefer_shell: bool = False) -> Path | None:
    """只在内置目录里找 Chromium（不落回 ms-playwright 与系统 Chrome/Edge）。

    打包版的「装完即用」靠的就是这个：安装包里带了 Chromium，主播机不需要
    再跑 ``playwright install chromium``。环境自检用它判断内置内核在不在。
    """
    patterns: list[str] = []
    for root in _bundled_roots():
        patterns.extend(_browser_globs(root))
    return _first(patterns, prefer_shell=prefer_shell)


def find_browser(headless: bool = True) -> Path | None:
    """按「内置 → ms-playwright → 系统 Chrome/Edge」的顺序挑一个可执行文件。

    headless=True 时也接受 headless shell（快、没有窗口）；有头模式只用完整 Chromium。
    环境变量 ``LIVESTREAM_BROWSER_PATH`` 可以强制指定，排障时最省事。
    """
    override = (os.environ.get("LIVESTREAM_BROWSER_PATH") or "").strip()
    if override and Path(override).is_file():
        return Path(override)

    bundled: list[str] = []
    for root in _bundled_roots():
        bundled.extend(_browser_globs(root))
    groups = [bundled, _ms_playwright_globs(), _system_globs()]
    if not headless:
        # 有头模式不能用 headless shell：把它从候选里剔掉
        groups = [
            [item for item in group if "headless_shell" not in item and "chrome-headless-shell" not in item]
            for group in groups
        ]
    for group in groups:
        found = _first(group, prefer_shell=headless)
        if found is not None:
            return found
    return None


def _is_headless_shell(exe: Path) -> bool:
    return "headless" in exe.name.lower()


# ── CDP 连接 ──
class CDP:
    """一条浏览器级 websocket：按 id 派发命令响应，按 method 派发事件。"""

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self._seq = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._handlers: dict[str, list[Callable[[dict, str | None], Any]]] = {}
        self._pump_task: asyncio.Task | None = None
        self.closed = False

    async def start(self) -> None:
        self._pump_task = asyncio.create_task(self._pump(), name="cdp-pump")

    async def _pump(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(message, dict):
                    continue
                message_id = message.get("id")
                if message_id is not None:
                    future = self._pending.pop(int(message_id), None)
                    if future is None or future.done():
                        continue
                    if "error" in message:
                        future.set_exception(CDPError(f"CDP 错误：{message['error']}"))
                    else:
                        future.set_result(message.get("result") or {})
                    continue
                method = str(message.get("method") or "")
                session_id = message.get("sessionId")
                for callback in list(self._handlers.get(method, ())):
                    try:
                        result = callback(message.get("params") or {}, session_id)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as exc:  # noqa: BLE001 - 事件回调不许打断收包
                        logger.debug(f"CDP 事件 {method} 处理失败：{exc}")
        except Exception as exc:  # noqa: BLE001 - 浏览器退出/连接断开都走这里
            logger.debug(f"CDP 连接结束：{exc}")
        finally:
            self.closed = True
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(CDPError("CDP 连接已断开"))
            self._pending.clear()

    def on(self, method: str, callback: Callable[[dict, str | None], Any]) -> None:
        """订阅事件；回调拿到 (params, sessionId)，sessionId 为 None 表示浏览器级事件。"""
        self._handlers.setdefault(method, []).append(callback)

    async def send(
        self,
        method: str,
        params: dict | None = None,
        session_id: str | None = None,
        timeout: float = DEFAULT_CDP_TIMEOUT,
    ) -> dict:
        if self.closed:
            raise CDPError("CDP 连接已断开")
        self._seq += 1
        message_id = self._seq
        payload: dict[str, Any] = {"id": message_id, "method": method, "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[message_id] = future
        await self._ws.send(json.dumps(payload, ensure_ascii=False))
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(message_id, None)
            raise CDPError(f"CDP 命令超时：{method}（{timeout:.0f} 秒）") from None

    async def close(self) -> None:
        self.closed = True
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(CDPError("CDP 连接已关闭"))
        self._pending.clear()
        ws = self._ws
        try:
            # websockets 的 close() 会等对端回 close 帧，默认最多 10 秒；浏览器卡死时
            # 停止监听就卡在这里。既把库自己的握手上限压短，再套一层 wait_for 兜底。
            ws.close_timeout = WS_CLOSE_TIMEOUT
        except Exception:  # noqa: BLE001 - 测试里的假连接可能不让写属性
            pass
        try:
            await asyncio.wait_for(ws.close(), timeout=WS_CLOSE_TIMEOUT + 0.1)
        except Exception:  # noqa: BLE001 - 关连接失败不影响调用方继续收尾
            transport = getattr(ws, "transport", None)
            if transport is not None:
                try:
                    transport.abort()
                except Exception:  # noqa: BLE001
                    pass
        if self._pump_task is not None:
            pump, self._pump_task = self._pump_task, None
            pump.cancel()
            try:
                await asyncio.wait_for(pump, timeout=WS_CLOSE_TIMEOUT)
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


class Page:
    """一个页面（target）的 CDP 会话封装。"""

    def __init__(self, browser: "Browser", target_id: str, session_id: str) -> None:
        self._browser = browser
        self._target_id = target_id
        self._session_id = session_id
        self._closed = False

    async def enable(self) -> None:
        await self.send("Page.enable")
        await self.send("Runtime.enable")
        await self.send("Network.enable")

    async def send(self, method: str, params: dict | None = None, timeout: float = DEFAULT_CDP_TIMEOUT) -> dict:
        return await self._browser.cdp.send(method, params, session_id=self._session_id, timeout=timeout)

    def on(self, method: str, callback: Callable[[dict], Any]) -> None:
        """只订阅本页面会话的事件（别的页面的同名字件不会串进来）。"""

        def _filtered(params: dict, session_id: str | None) -> Any:
            if session_id and session_id != self._session_id:
                return None
            return callback(params)

        self._browser.cdp.on(method, _filtered)

    async def add_init_script(self, script: str) -> None:
        await self.send("Page.addScriptToEvaluateOnNewDocument", {"source": script})

    async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        """逐条写 cookie；失败只告警（游客身份也能看直播）。"""
        for item in cookies:
            params: dict[str, Any] = {
                "name": item.get("name", ""),
                "value": item.get("value", ""),
                "path": item.get("path") or "/",
            }
            if item.get("domain"):
                params["domain"] = item["domain"]
            elif item.get("url"):
                params["url"] = item["url"]
            if item.get("secure") is not None:
                params["secure"] = bool(item["secure"])
            if item.get("httpOnly") is not None:
                params["httpOnly"] = bool(item["httpOnly"])
            try:
                await self.send("Network.setCookie", params, timeout=10)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"写 cookie 失败（忽略）：{exc}")

    async def goto(self, url: str, timeout: float = DEFAULT_NAV_TIMEOUT) -> None:
        loop = asyncio.get_running_loop()
        result = await self.send("Page.navigate", {"url": url}, timeout=timeout)
        error_text = str(result.get("errorText") or "").strip()
        if error_text:
            raise CDPError(f"打开页面失败：{error_text}（{url}）")
        deadline = loop.time() + timeout
        while True:
            if loop.time() > deadline:
                raise CDPError(f"打开页面超时（{timeout:.0f} 秒）：{url}")
            try:
                state = await self.evaluate("document.readyState")
            except CDPError:
                if self._browser.exited:
                    raise
                state = "loading"
            if state in ("interactive", "complete"):
                return
            await asyncio.sleep(0.2)

    @staticmethod
    def _wrap(script: str) -> str:
        """Playwright 的 evaluate 会把函数调起来；这里保持一致。"""
        text = (script or "").strip()
        if not text:
            return "undefined"
        if text.startswith("(") or text.startswith("async") or text.startswith("function"):
            return f"({text})()"
        return text

    async def evaluate(self, script: str, timeout: float = DEFAULT_CDP_TIMEOUT) -> Any:
        result = await self.send(
            "Runtime.evaluate",
            {
                "expression": self._wrap(script),
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            raise CDPError(f"页面脚本执行失败：{str(result['exceptionDetails'])[:300]}")
        return (result.get("result") or {}).get("value")

    async def title(self) -> str:
        try:
            value = await self.evaluate("document.title")
        except CDPError:
            return ""
        return str(value or "")

    async def click(self, x: int, y: int) -> None:
        await self.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
        await self.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})

    def is_closed(self) -> bool:
        return self._closed or self._browser.exited

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._browser.cdp.send("Target.closeTarget", {"targetId": self._target_id})
        except Exception:  # noqa: BLE001
            pass


class Browser:
    """一个 Chromium 进程 + 浏览器级 CDP 连接。"""

    def __init__(self, process: Any, cdp: CDP, user_data_dir: Path, exe: Path) -> None:
        self._process = process
        self.cdp = cdp
        self.user_data_dir = user_data_dir
        self.exe = exe
        self._pages: list[Page] = []
        # 启动参数最后塞了 about:blank，Chromium 会先开一个窗口。第一次 new_page()
        # 直接复用这个窗口（而不是再 createTarget 开第二个），否则可见浏览器模式下
        # 用户会多看到一个空白的 about:blank 窗口（2026-12 用户截图）。
        self._startup_target_id = ""

    @property
    def exited(self) -> bool:
        return self._process.poll() is not None or self.cdp.closed

    @classmethod
    async def launch(
        cls,
        headless: bool = True,
        user_data_dir: str | os.PathLike[str] | None = None,
        extra_args: Iterable[str] = (),
    ) -> "Browser":
        exe = await asyncio.to_thread(find_browser, headless)
        if exe is None or not Path(exe).is_file():
            raise BrowserNotFound(
                "没找到可用的浏览器内核：内置 Chromium、ms-playwright、系统 Chrome/Edge 都没有。"
                "请安装 Chrome/Edge，或重新安装带内核的客户端。"
            )
        # 准备 profile、起浏览器都在线程里：Windows 的 CreateProcess 是同步调用，
        # 留在事件循环里会卡住约 1 秒（2026-12-16 用户日志里的「事件循环卡住 1.0 秒」）。
        profile, process, log_path = await asyncio.to_thread(
            _prepare_launch, Path(exe), headless, user_data_dir, tuple(extra_args)
        )
        try:
            port, ws_path = await _wait_devtools_port(profile, process, log_path)
        except Exception:
            await asyncio.to_thread(_kill, process)
            await asyncio.to_thread(_cleanup_profile, profile)
            raise
        ws_url = f"ws://127.0.0.1:{port}{ws_path}"
        try:
            ws = await _connect_ws(ws_url)
        except Exception as exc:  # noqa: BLE001
            crashed = await asyncio.to_thread(_crash_reason, process, log_path)
            alive = process.poll() is None
            await asyncio.to_thread(_kill, process)
            await asyncio.to_thread(_cleanup_profile, profile)
            if not alive:
                raise CDPLaunchError(crashed) from exc
            raise CDPLaunchError(f"连不上浏览器调试端口 {ws_url}：{exc}（{crashed}）") from exc
        cdp = CDP(ws)
        await cdp.start()
        browser = cls(process, cdp, profile, exe)
        await browser._claim_startup_page()
        return browser

    async def _claim_startup_page(self) -> None:
        """记下启动时那个 about:blank 的 target id，供第一次 new_page() 复用。

        拿不到也不影响采集：new_page() 会照旧 Target.createTarget 新建一个页面。
        """
        # 浏览器刚写 DevToolsActivePort 时启动页可能还没建出来；等一小会儿再查，
        # 别因此漏掉启动页、新开一个 target 又把空白窗留在旁边。
        for attempt in range(5):
            try:
                data = await self.cdp.send("Target.getTargets")
            except Exception as exc:  # noqa: BLE001 - 只是省一个窗口，失败不挡启动
                logger.debug(f"读取浏览器启动页失败（忽略）：{exc}")
                data = {}
            for info in data.get("targetInfos") or []:
                if str(info.get("type") or "") != "page":
                    continue
                target_id = str(info.get("targetId") or "")
                if target_id and str(info.get("url") or "").startswith("about:blank"):
                    self._startup_target_id = target_id
                    return
            if attempt < 4:
                await asyncio.sleep(0.1)

    async def new_page(self) -> Page:
        target_id = self._startup_target_id
        self._startup_target_id = ""
        attached: dict[str, Any] | None = None
        if target_id:
            try:
                attached = await self.cdp.send(
                    "Target.attachToTarget", {"targetId": target_id, "flatten": True}
                )
            except Exception as exc:  # noqa: BLE001 - 启动页已被关掉 / 不能复用，就新建
                logger.debug(f"复用启动页失败，改为新建页面：{exc}")
                target_id = ""
        if not target_id:
            created = await self.cdp.send("Target.createTarget", {"url": "about:blank"})
            target_id = str(created.get("targetId") or "")
            if not target_id:
                raise CDPError("浏览器没有返回 targetId")
            attached = await self.cdp.send(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )
        session_id = str((attached or {}).get("sessionId") or "")
        page = Page(self, target_id, session_id)
        await page.enable()
        self._pages.append(page)
        return page

    async def close(self) -> None:
        # 停止路径上不逐页 Target.closeTarget（每条命令默认能等 30 秒）：
        # 浏览器级关闭或进程强杀会带走所有页面，页面列表也随进程一起销毁。
        if self._process is not None and self._process.poll() is None:
            try:
                await asyncio.wait_for(
                    self.cdp.send("Browser.close", timeout=BROWSER_CLOSE_COMMAND_TIMEOUT),
                    timeout=BROWSER_CLOSE_COMMAND_TIMEOUT,
                )
            except Exception:  # noqa: BLE001 - 浏览器不回应就直接走强杀
                pass
        try:
            await self.cdp.close()
        except Exception:  # noqa: BLE001
            pass
        if self._process is not None:
            await asyncio.to_thread(_kill, self._process)
        await asyncio.to_thread(_cleanup_profile, self.user_data_dir)


# ── 进程 / 端口 ──
async def _connect_ws(ws_url: str) -> Any:
    """连浏览器级 websocket。

    ``proxy=None`` 不能省：websockets >= 15 默认按系统/环境变量里的代理走，而 CDP 只在
    127.0.0.1 上——主播开着 Clash 之类的系统代理时，连接会被绕去代理，报出来的错和真正的
    「浏览器没起来」完全对不上（线上有过一次这样的误判）。
    """
    try:
        return await connect(ws_url, max_size=MAX_WS_SIZE, open_timeout=LAUNCH_TIMEOUT, proxy=None)
    except TypeError:  # websockets < 15 没有 proxy 参数（pyproject 允许 >=13）
        return await connect(ws_url, max_size=MAX_WS_SIZE, open_timeout=LAUNCH_TIMEOUT)


async def open_cdp(ws_url: str) -> "CDP":
    """连任意 CDP websocket（Chromium / 直播伴侣这类 Electron 应用），返回已启动的客户端。"""
    ws = await _connect_ws(ws_url)
    client = CDP(ws)
    await client.start()
    return client


def _prepare_launch(
    exe: Path,
    headless: bool,
    user_data_dir: str | os.PathLike[str] | None,
    extra_args: tuple[str, ...],
) -> tuple[Path, Any, Path]:
    """准备 profile 并用普通子进程起 Chromium（调用方放在线程里跑，别堵事件循环）。

    返回 (profile 目录, Popen 对象, stderr 日志路径)。
    """
    profile = Path(user_data_dir) if user_data_dir else Path(tempfile.mkdtemp(prefix="livestream-cdp-"))
    profile.mkdir(parents=True, exist_ok=True)
    # 上次异常退出会留下锁文件，Chromium 会以为配置目录被占用。
    # DevToolsActivePort 也要一起删：它是上一次实例写的，留着会被
    # _wait_devtools_port 当成「这次已经启动好了」，然后连到一个早就死掉的端口
    # （线上现象就是「连不上浏览器调试端口 ws://127.0.0.1:xxxx，拒绝连接」，
    # 而真正的原因被这行误导性错误盖住）。
    # 临时 profile 可以随手清掉上次残留的锁；用户指定的持久化 profile（登录窗口
    # 还在用）绝不能删锁——那会让同一个 profile 被两个浏览器进程同时写。
    names = ("DevToolsActivePort",) if user_data_dir else (
        "SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile", "DevToolsActivePort",
    )
    for name in names:
        try:
            (profile / name).unlink()
        except OSError:
            pass

    args = [str(exe), *_BASE_ARGS]
    if extra_args:
        args.extend(extra_args)
    if not _is_headless_shell(exe):
        args.append("--headless=new" if headless else "--start-maximized")
    args.extend([f"--user-data-dir={profile}", "--remote-debugging-port=0", "about:blank"])

    logger.info(f"启动浏览器：{exe.name}（headless={headless}，profile={profile}）")
    # Chromium 自己的 stderr 必须留证：沙箱 / 受限令牌里它会打一行 FATAL 然后退出，
    # 以前丢进 DEVNULL，界面只能看到「连不上调试端口」这种隔靴搔痒的结论。
    log_path = profile / "cdp-stderr.log"
    try:
        process = _spawn(exe, args, log_path)
    except OSError as exc:
        _cleanup_profile(profile)
        raise CDPLaunchError(f"启动浏览器失败：{exc}") from exc
    return profile, process, log_path


def _spawn(exe: Path, args: list[str], log_path: Path | None = None) -> Any:
    """起 Chromium；stderr 落到 ``<profile>/cdp-stderr.log``（不是 DEVNULL）。

    没有这份日志，浏览器被系统拒掉时我们只能看到「端口连不上」——真正的原因
    （FATAL: ... platform_channel ... 拒绝访问 0x5）全被吞掉了。
    """

    handle = None
    if log_path is not None:
        try:
            handle = open(log_path, "wb")
        except OSError:
            handle = None
    try:
        return subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=handle if handle is not None else subprocess.DEVNULL,
            # show_window=True：可见模式要靠这个窗口给主播看页面/扫码；传 STARTUPINFO 的
            # SW_HIDE 会让 Chrome 首窗变成隐藏/纯白空窗（与 Cookie 登录窗同一个坑）。
            # headless 模式下没有窗口，多这一个参数无影响。
            **hidden_kwargs(show_window=True),
        )
    finally:
        # 子进程已经拿到自己那份句柄，父进程这份可以关了
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


def _log_tail(log_path: Path | None, limit: int = 600) -> str:
    """取浏览器日志最后一段（压成一行），给界面/日志用。"""
    if log_path is None:
        return ""
    try:
        raw = log_path.read_bytes()[-16_384:]
    except OSError:
        return ""
    text = raw.decode("utf-8", "ignore").replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    return text[-limit:]


# Chromium 在受限令牌里建不起自己的进程间通道，日志长这样：
#   FATAL:mojo\public\cpp\platform\platform_channel.cc:112] Check failed: . : 拒绝访问。 (0x5)
_RESTRICTED_HINTS = (
    "platform_channel",
    "拒绝访问",
    "access is denied",
    "(0x5)",
    "failed to grant sandbox access",
)


def _crash_reason(process: Any, log_path: Path | None) -> str:
    """把「浏览器起不来」翻成可读结论：退出码 + 它的原始日志 + 怎么办。"""
    code = getattr(process, "returncode", None)
    tail = _log_tail(log_path)
    if code is None:
        reason = "浏览器没有连接上调试端口"
    elif code == 0:
        # 同一份 user-data-dir 正被另一个浏览器窗口占用时，新进程会把命令行交给
        # 那个实例然后以 0 退出（例如「自动获取Cookie」保留的登录窗口还没关）。
        reason = (
            "浏览器启动后立刻退出（退出码 0）。可能是这个浏览器配置目录正被另一个浏览器窗口占用："
            "请先关掉「自动获取Cookie」留下的登录窗口，再重新开始采集"
        )
    else:
        reason = f"浏览器启动后立刻退出（退出码 {code}）"
    if tail:
        reason += f"。Chromium 日志：{tail}"
    if any(key in tail.lower() for key in _RESTRICTED_HINTS):
        reason += (
            "。这是受限令牌 / 沙箱拦住了浏览器自己的进程间通道，网页采集和协议直连都没法用："
            "请完全退出客户端（含托盘）后从桌面用普通用户重新启动，或改用「外部推送」。"
        )
    return reason


def _kill(process: Any) -> None:
    try:
        if process.poll() is None:
            process.kill()
            # 已经强杀，最多等一小会儿回收；别让 wait(timeout=5) 拖慢停止按钮。
            process.wait(timeout=KILL_WAIT_TIMEOUT)
    except Exception:  # noqa: BLE001 - 进程可能已经被别的路径收走
        pass


def _cleanup_profile(profile: Path) -> None:
    """只删我们自己建的临时 profile；用户指定的一律保留。"""
    try:
        if str(profile).startswith(tempfile.gettempdir()):
            shutil.rmtree(profile, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


async def _wait_devtools_port(
    profile: Path, process: Any, log_path: Path | None = None
) -> tuple[int, str]:
    """Chromium 写 ``<profile>/DevToolsActivePort``：第一行端口，第二行 ws 路径。

    调用方在启动前会删掉旧文件，所以这里读到的只可能是本次实例写的；进程一退出就立刻
    带着它的 stderr 一起报错（日志里有系统拒绝的真实原因）。
    """
    port_file = profile / "DevToolsActivePort"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LAUNCH_TIMEOUT
    while loop.time() < deadline:
        if process.poll() is not None:
            raise CDPLaunchError(_crash_reason(process, log_path))
        try:
            lines = port_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            lines = []
        if len(lines) >= 2 and lines[0].strip().isdigit():
            return int(lines[0].strip()), lines[1].strip()
        await asyncio.sleep(0.1)
    raise CDPLaunchError(f"浏览器 {LAUNCH_TIMEOUT:.0f} 秒内没有写出调试端口（{port_file}）")
