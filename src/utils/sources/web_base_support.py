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

# ── 采集参数 ──
BACKOFF_STEPS: tuple[float, ...] = (5.0, 10.0, 30.0)   # 异常后的退避重试间隔（秒）
DEDUPE_WINDOW = 500        # 去重窗口：记住最近 500 行文本
# 跨通道去重窗口（秒）：JS Hook 和 DOM 轮询会各自收到同一条弹幕，DOM 文本和
# Hook 的 JSON 又不是同一种格式，只靠 _seen 文本去重挡不住。同类型 + 同用户 +
# 同内容在这个窗口内只发一次（统计类事件除外）。窗口给到 8 秒是因为 DOM 轮询
# 有间隔、直播间又可能同时开着线路1 与线路4：「消息不能重复」是硬要求（2026-12）。
EVENT_DEDUPE_SECONDS = 8.0
MAX_LINES_PER_POLL = 50    # 单次轮询最多处理的行数（与抖音网页弹幕 DOM 的尾部数量对齐）
NAV_TIMEOUT_MS = 45_000    # 打开直播页的超时
POLL_TIMEOUT_MS = 10_000   # 单次读取 DOM 的超时
MAX_LINE_LEN = 300         # 超长文本直接丢弃（多半是把整个容器 innerText 抓下来了）
NET_BODY_LIMIT = 2_000_000  # 网络通道单条响应体上限（弹幕接口只有几十 KB，防脏数据）
POLL_FAIL_LIMIT = 5        # 连续多少轮读不出 DOM 就判页面已坏、重开（纯 DOM 源没有其它通道兜底）

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 直播间页面明确看不了时的文案（下播 / 房间不存在 / 地址不对）。抖音两条线路都用它判断
# 「房间当前不可采集」，否则界面显示「已连接」而实际零弹幕，主播会以为后端挂了。
PAGE_END_HINTS: tuple[str, ...] = (
    "直播已结束",
    "直播已下播",
    "主播已下播",
    "直播已关闭",
    "直播间不存在",
    "服务器开小差了",
)
PAGE_END_CHECK_SECONDS = 10.0

# ── 解析用正则 ──
# 「用户名：内容」/「用户名: 内容」
# 用户名里可能带 ASCII 冒号（抖音的时间戳「包面（06:10）」），所以全角冒号优先，
# 且用户名允许 ASCII 冒号；纯 ASCII 冒号的分隔再退一步匹配（用户名不许再带冒号）。
# 全角冒号这一版**允许用户名里有空格**：抖音昵称「四  哥」很常见，以前把空白排除在
# 用户名之外，整行拆不出用户后会退化成「取特征词前最后一个词」→ 昵称变成「哥」，
# 和 JS Hook 的完整昵称指纹对不上，同一笔礼物会被两条通道各发一行。
# ASCII 冒号那版仍排除空白，免得把正文里的时间「哈哈 12:30 开会」拆成用户名。
_SEP_FULL_RE = re.compile(r"^\s*(?P<user>[^：\r\n]{1,24})\s*：\s*(?P<content>.+)$")
_SEP_ASCII_RE = re.compile(r"^\s*(?P<user>[^:\s]{1,24})\s*:\s*(?P<content>.+)$")
# 「送出了 玫瑰 ×5」/「送出 小心心 x3」
_GIFT_SEND_RE = re.compile(
    r"送出了?\s*(?P<name>[^\s×xX*]{1,20})\s*(?:[×xX*]\s*(?P<count>\d{1,6}))?"
)
# 抖音礼物条常见的方形括号形式：[礼物] 玫瑰
_GIFT_BRACKET_RE = re.compile(r"[\[【]\s*礼物\s*[\]】]")
_GIFT_COUNT_RE = re.compile(r"[×xX*]\s*(?P<count>\d{1,6})")
# 「1234 人正在看」「在线观看 5678」
_ONLINE_RE = re.compile(
    r"(?P<count>\d[\d,，]{0,9})\s*(?:人|位用户)?\s*(?:正在看|正在观看|在线观看|人在线|在线)"
)
_WS_RE = re.compile(r"\s+")


def _load_playwright():
    """延迟导入 playwright：返回 async_playwright 工厂，缺依赖时抛 ImportError。

    放在函数里而不是模块顶层，是为了让没装 playwright 的机器也能正常启动服务。
    """
    from playwright.async_api import async_playwright

    return async_playwright


def _playwright_available() -> bool:
    """只探测 playwright 包装没装，不导入、不碰浏览器。

    不直接 import：导入 playwright（以及它带的 async_api 依赖）本身也要花时间，
    而且默认走 CDP 时根本用不到它；启动阶段在事件循环里导入会平白多一次卡顿。
    """
    try:
        return importlib.util.find_spec("playwright") is not None
    except (ImportError, ValueError):
        return False


async def _launch_chromium(pw, headless: bool, args: list[str]):
    """启动 Chromium：没内置内核时直接用系统 Edge（channel="msedge"）。

    安装包不再带 700+ MB 的 Chromium，Playwright 驱动系统 Edge 即可；
    开发机 / 旧包里还有 .local-browsers/chromium-* 时仍走默认内核。
    """
    if not cdp.has_local_chromium():
        try:
            return await pw.chromium.launch(headless=headless, channel="msedge", args=args)
        except Exception as exc:  # noqa: BLE001
            # Edge 被卸载 / 被策略禁用：退回 Playwright 默认内核再试一次，
            # 真没有内核时由上层切到 CDP（它还能找系统 Chrome）
            logger.warning(f"系统 Edge 启动失败（{exc}），改用 Playwright 默认内核")
    return await pw.chromium.launch(headless=headless, args=args)


async def _launch_persistent_chromium(pw, headless: bool, args: list[str], user_data_dir: Path):
    """用指定浏览器配置目录启动（登录态 / 设备指纹都在这份 profile 里）。

    与 _launch_chromium 同样的内核选择逻辑；返回的是 persistent context，
    没有单独的 browser 对象（关闭 context 即关闭浏览器）。
    """
    kwargs: dict[str, Any] = {
        "headless": headless,
        "args": args,
        "viewport": {"width": 1280, "height": 800},
        "locale": "zh-CN",
        "user_agent": USER_AGENT,
    }
    if not cdp.has_local_chromium():
        try:
            return await pw.chromium.launch_persistent_context(
                str(user_data_dir), channel="msedge", **kwargs
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"系统 Edge 启动失败（{exc}），改用 Playwright 默认内核")
    return await pw.chromium.launch_persistent_context(str(user_data_dir), **kwargs)


def _playwright_unusable(exc: BaseException) -> bool:
    """Playwright 这条路是不是「本机根本起不来」，而不是偶发的页面/网络错误。

    只有前者才值得切到 CDP 直连；页面超时、证书错误之类切了也一样，照常退避重试。
    """
    if isinstance(exc, ImportError):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(
        key in text
        for key in (
            "cannot launch node.js",
            "executable doesn't exist",
            "executable does not exist",
            "does not include node.js",
            "winerror 50",
            "winerror 5]",
            "spawn eperm",
            "spawn eacces",
            # channel="msedge" 但没装 Edge / 被策略禁用
            "is not found",
            "distribution",
        )
    )


def describe_source_error(label: str, exc: BaseException) -> str:
    """统一的采集异常翻译：CDP 直连的错自己说清楚，其余沿用 Playwright 那套。"""
    if isinstance(exc, cdp.BrowserNotFound):
        return (
            f"{label}采集失败：没找到可用的浏览器内核。"
            "请安装 Chrome 或 Edge（Windows 自带 Edge 即可），"
            "或执行 python -m playwright install chromium 装上内置内核。"
        )
    if isinstance(exc, cdp.CDPError):
        return f"{label}采集失败：{exc}"
    return describe_playwright_error(label, exc)


def _normalize(text: Any) -> str:
    """把 DOM 里的 innerText 压成单行：去掉零宽字符、换行与多余空白。"""
    if isinstance(text, str):
        raw = text
    elif text is None:
        raw = ""
    else:
        raw = str(text)
    if not raw:
        return ""
    raw = raw.replace("\u200b", "").replace("\ufeff", "")
    raw = raw.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return _WS_RE.sub(" ", raw).strip()


def _to_int(value: Any, default: int = 0) -> int:
    """宽松地把 "1,234" / "12" 之类的文本转成整数。"""
    if value is None:
        return default
    try:
        return int(str(value).replace(",", "").replace("，", "").strip())
    except (TypeError, ValueError):
        return default


def _pick_domain(url: str) -> str:
    """从直播地址里取出 cookie 域名（带前导点，形如 .live.douyin.com）。"""
    try:
        host = urlsplit(url or "").hostname or ""
    except ValueError:
        host = ""
    return f".{host}" if host else ""


_WINERROR_RE = re.compile(r"winerror\s*(\d+)", re.IGNORECASE)


def _winerror_code(raw: str) -> int | None:
    """从 "OSError: [WinError 50] 不支持该请求" 里取出 win32 错误码。

    不能直接 `"winerror 5" in raw`：那样 "WinError 50" 也会命中，
    把「沙箱不允许复制可继承句柄」误报成「杀毒软件拒绝访问」（线上真踩过）。
    """
    match = _WINERROR_RE.search(raw or "")
    return int(match.group(1)) if match else None


def environment_block() -> str:
    """环境自检已确认「本进程起不了带管道的子进程」时，返回一句给用户看的原因。

    这种限制是进程级的，重试 100 次也不会好，只会在日志里刷屏；所以网页采集
    干脆不开采集任务，直接把结论抛给界面（`LiveSource.start()` 会把 `_error` 变异常）。
    只拦「权限/沙箱」类失败，偶发的超时或探测程序缺失照常重试。
    """
    try:
        from src.core.env_check import cached_report
    except Exception:  # pragma: no cover - 自检模块不可用就当没结论
        return ""
    report = cached_report()
    if not report:
        return ""
    child = report.get("child_process") or {}
    if child.get("ok"):
        return ""
    detail = str(child.get("error") or "")
    sandboxed = bool((report.get("integrity") or {}).get("restricted"))
    blocked = sandboxed or any(
        key in detail for key in ("WinError 5]", "WinError 50]", "拒绝访问", "不支持该请求", "PermissionError")
    )
    if not blocked:
        return ""
    for issue in report.get("issues") or []:
        if issue.get("key") in ("sandbox", "child_process"):
            return f"{issue['message']}。{issue['hint']}"
    return f"无法创建带管道的子进程（{detail}），网页采集不可用"


def restricted_environment() -> str:
    r"""受限令牌（沙箱 / 容器 / 低完整性）时返回一句给用户看的原因；正常环境返回空串。

    为什么单独拎出来：这种环境里 Chromium **自己**就活不下来——建进程间通道时被系统拒绝
    （``FATAL: mojo\public\cpp\platform\platform_channel.cc:112 Check failed: . : 拒绝访问 (0x5)``），
    所以 Playwright 和 CDP 两条路都是同一个死结。重试 100 次也不会变好，只会在日志里刷屏，
    还会把界面顶成「连不上浏览器调试端口」这种看不出根因的结论。直接停下、把结论抛给界面。
    """
    try:
        from src.core.env_check import cached_report, integrity_info
    except Exception:  # pragma: no cover - 自检模块不可用就当没结论
        return ""
    report = cached_report() or {}
    integrity = report.get("integrity") or {}
    if not integrity:
        try:
            integrity = integrity_info()
        except Exception:  # pragma: no cover
            integrity = {}
    if not (integrity or {}).get("restricted"):
        return ""
    for issue in report.get("issues") or []:
        if issue.get("key") == "sandbox":
            return f"{issue.get('message', '')}。{issue.get('hint', '')}".strip()
    level = (integrity or {}).get("level") or "low"
    return (
        f"客户端跑在受限令牌里（完整性级别 {level}，正常双击是 medium）："
        "浏览器内核建不起自己的进程间通道，网页采集与协议直连都起不来。"
        "请完全退出客户端（含托盘）后从桌面用普通用户重新启动；在容器/沙箱里请改用「外部推送」。"
    )


def describe_playwright_error(label: str, exc: BaseException) -> str:
    """把 playwright / 操作系统的英文异常翻成用户看得懂、也知道下一步该做什么的中文。

    线上最常见的是"浏览器内核起不来"，底层其实分两类，处理方式完全不同：
    - WinError 5（拒绝访问）：杀软拦截 / 缺执行权限；
    - WinError 50（不支持该请求）：沙箱、容器或受限令牌不允许给子进程复制句柄，
      改权限、加白名单都没用，只能换运行环境或改用「外部推送」。
    """
    raw = str(exc or "").strip() or exc.__class__.__name__
    low = raw.lower()
    code = _winerror_code(raw)
    if code == 50:
        return (
            f"{label}采集失败：Playwright 起 node.exe 时要把 stderr 句柄复制给子进程，"
            "这一步被系统拒绝（[WinError 50] 不支持该请求）。"
            "两种原因最常见：① 客户端跑在沙箱 / 容器 / 受限令牌里，句柄不允许复制；"
            "② 打包版（windowed 无控制台）拿不到可继承的 stderr 句柄。"
            "先完全退出客户端（含托盘）再从桌面用普通用户重新启动；"
            "如果跑在容器/沙箱里，网页采集和协议直连都起不来，请改用「外部推送」。"
        )
    if code == 5 or "access is denied" in low or "permission denied" in low or "拒绝访问" in raw \
            or "spawn eacces" in low or "spawn eperm" in low:
        return (
            f"{label}采集失败：浏览器内核启动被系统拒绝（[WinError 5] 拒绝访问），"
            "Playwright 的 node.exe 无法执行。"
            "常见原因：安全软件拦截、程序缺少执行权限，或受限文件系统不允许运行 node.exe。"
            "请把客户端目录加入杀毒软件白名单后用普通用户重启客户端；"
            "如果跑在容器/沙箱里，网页采集和协议直连都起不来，请改用「外部推送」。"
        )
    if "cannot launch node.js executable" in low:
        return (
            f"{label}采集失败：Playwright 的 node.exe 起不来（{raw}）。"
            "请检查客户端目录是否被安全软件拦截、当前用户是否有执行权限；"
            "跑在容器/沙箱里请改用「外部推送」。"
        )
    if "executable doesn't exist" in low or "executable does not exist" in low:
        return (
            f"{label}采集失败：没有找到 Chromium 内核。请在客户端目录执行："
            "python -m playwright install chromium"
        )
    if "err_name_not_resolved" in low:
        return f"{label}采集失败：直播地址的域名解析不了，请检查直播间链接是否写错、网络是否正常。"
    if "err_connection_refused" in low:
        return f"{label}采集失败：直播地址拒绝连接，请确认直播间链接有效、平台没有限制访问。"
    if "err_connection" in low or "err_internet_disconnected" in low or "err_network" in low:
        return f"{label}采集失败：连不上直播地址，请检查网络或链接。"
    if "err_cert" in low or "ssl" in low:
        return f"{label}采集失败：直播地址的 HTTPS 证书校验没通过（可能是代理或抓包工具导致的）。"
    if "timeout" in low:
        return f"{label}采集失败：打开直播页超时（45 秒内没加载完）。请检查网络，或稍后重试。"
    if "target page, context or browser has been closed" in low or "target closed" in low:
        return f"{label}采集失败：直播页被关闭了，正在重新打开。"
    return f"{label}采集失败：{raw}"


# 这些容器里的文字是观众弹幕：有人在弹幕里打「直播已结束」不能当成房间下播
PAGE_END_EXCLUDE = '[class*="chatroom"], [data-e2e="chat-message"], [data-e2e*="chat"]'


async def page_end_hint(
    page: Any,
    hints: tuple[str, ...] = PAGE_END_HINTS,
    exclude: str = PAGE_END_EXCLUDE,
) -> str:
    """页面里是否出现「直播已结束 / 房间不存在」等文案；命中返回那一句，否则空串。

    只读页面里的文本节点，不把整页文本传回 Python（直播间 DOM 上万节点，传回来会让事件循环
    等很久）。聊天容器里的文字跳过：观众弹幕里发「直播已结束」不能把采集判成下播。
    """
    if not hints:
        return ""
    script = (
        "() => {"
        "  const body = document.body;"
        "  if (!body) return '';"
        f"  const hints = {json.dumps(list(hints), ensure_ascii=False)};"
        f"  const exclude = {json.dumps(exclude or '', ensure_ascii=False)};"
        "  const skip = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','TEXTAREA']);"
        "  for (const el of body.querySelectorAll('*')) {"
        "    if (skip.has(el.tagName)) continue;"
        "    const text = (el.textContent || '').trim();"
        "    if (!text) continue;"
        "    for (const hint of hints) {"
        "      if (!text.includes(hint)) continue;"
        "      if (el.children.length > 0 && text !== hint) continue;"
        "      if (exclude && el.closest(exclude)) continue;"
        "      return hint;"
        "    }"
        "  }"
        "  return '';"
        "}"
    )
    try:
        value = await page.evaluate(script)
    except Exception as exc:  # noqa: BLE001 - 页面正在导航 / 已关闭时探测失败不算采集错误
        logger.debug(f"探测直播间页面状态失败（忽略）：{exc}")
        return ""
    return str(value or "")
