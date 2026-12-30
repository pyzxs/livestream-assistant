# -*- coding: UTF-8 -*-
"""扫码登录取 Cookie（Chrome/Edge + CDP，不依赖 Playwright）。

同类直播助手的「自动获取Cookie」是：点按钮 → 起一个浏览器窗口 → 用户在里面扫码/登录 →
后台把登录态 Cookie 抓回来填进配置。这里用同一条路子，但走 Chrome DevTools Protocol：

1. 找一个本机浏览器（Chrome / Edge，可用环境变量 LIVESTREAM_BROWSER 指定）；
2. 用**独立的 user-data-dir**（data/browser_profile/<平台>）起窗口并打开该平台的登录页，
   这样不会污染用户日常浏览器，登录态也能复用；
3. 用 /json/list 拿到页面 target 的 WebSocket 地址，连上后每 1.5 秒问一次
   Network.getAllCookies，直到出现该平台登录态 Cookie（抖音是 sessionid / sid_tt）；
4. 把该平台域名下的 Cookie 拼成 "k1=v1; k2=v2" 交给回调（通常写回 config.sources.<平台>.cookie）。

平台差异全部收敛在 LOGIN_SPECS 里（登录页、cookie 域名、登录态 cookie 名、profile 目录），
抖音 / 视频号 / 淘宝 / 美团共用同一套抓取代码，不要复制第二份。

三条约定：
- 浏览器进程、CDP 连接都由 self.stop() 收尾，异常只落 self._state["message"]，不往上抛；
- 只在有界时间内跑（默认 300 秒），超时自动关窗；
- websockets / httpx 都是主依赖，这里不引入新依赖；缺依赖时降级为可读提示。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from loguru import logger

from src.config import BROWSER_PROFILE_DIR, DATA_DIR
from src.core.proc import hidden_kwargs

PROFILE_ROOT = BROWSER_PROFILE_DIR
PROFILE_DIR = PROFILE_ROOT / "douyin"
DEFAULT_LOGIN_URL = "https://live.douyin.com/"
DEFAULT_TIMEOUT = 300.0          # 等登录的窗口期（秒）
POLL_INTERVAL = 1.5              # 问一次 CDP 的间隔
CDP_START_TIMEOUT = 25.0         # 等浏览器把调试端口开起来
COOKIE_DOMAINS = ("douyin.com", "iesdouyin.com")
LOGIN_COOKIE_NAMES = ("sessionid", "sessionid_ss", "sid_tt", "sid_guard")

# Cookie 有效期兜底：站点把登录态写成 session cookie（expires=-1）时，浏览器自己不会
# 告诉我们什么时候失效，只能用「最近一次登录 + 30 天」估算，并在界面上注明是估算值。
COOKIE_TTL = 30 * 24 * 3600.0


@dataclass(frozen=True)
class LoginSpec:
    """一个平台的扫码登录参数（新增平台只加一行，不要复制抓取逻辑）。"""

    source: str                      # 配置节名 / 平台键：config.sources.<source>.cookie
    label: str                       # 界面上显示的平台名
    login_url: str                   # 扫码登录页（也是浏览器的首页）
    cookie_domains: tuple[str, ...]  # 该平台 cookie 归属域名（比后缀）
    login_cookie_names: tuple[str, ...]  # 登录态 cookie 名；空元组表示"有 cookie 就算"
    relaxed: bool = False            # 登录态 cookie 名没命中时，是否允许按"域名 cookie 数量"收工
    #                                （登录页一打开就种游客 cookie 的平台不能开，否则等不到扫码）


# 抖音的口径一字不改（sessionid / sid_tt），其余平台没有真实账号，只能按各自网页版
# 公开的会话 cookie 名粗判；判不出来时 relaxed 让"拿到域名 cookie"也能先存下来，
# 但 has_login 会如实报 False，界面上是「已连接（未识别登录态）」而不是假绿。
LOGIN_SPECS: dict[str, LoginSpec] = {
    "douyin": LoginSpec(
        source="douyin",
        label="抖音",
        login_url=DEFAULT_LOGIN_URL,
        cookie_domains=COOKIE_DOMAINS,
        login_cookie_names=LOGIN_COOKIE_NAMES,
    ),
    "shipinhao": LoginSpec(
        source="shipinhao",
        label="视频号",
        login_url="https://channels.weixin.qq.com/",
        cookie_domains=("weixin.qq.com",),
        login_cookie_names=("sessionid", "wxuin", "webwx_data_ticket"),
        relaxed=True,
    ),
    "bilibili": LoginSpec(
        source="bilibili",
        label="B站",
        # B站弹幕协议游客也能连，这里登录只是为了拿更稳的 token（不容易被风控降级）
        login_url="https://passport.bilibili.com/login",
        cookie_domains=("bilibili.com",),
        login_cookie_names=("SESSDATA",),
        relaxed=True,
    ),
    "taobao": LoginSpec(
        source="taobao",
        label="淘宝直播",
        login_url="https://tbzb.taobao.com/",
        cookie_domains=("taobao.com", "tmall.com"),
        # cookie2 / _tb_token_ 游客打开登录页就会被种上（实测），不能当登录态；
        # 登录身份看淘宝 cookie 须知里「登录 / 注册」必要 Cookie：unb / cookie17 / nk_ / tracknick。
        # （sgcookie 不带：它是安全/风控 cookie，可能对游客也下发，不当登录判据。）
        login_cookie_names=("unb", "cookie17", "_nk_", "tracknick"),
        # 2026-12 现场（日志）：点「扫码登录」后 0.8 秒就把 9 条淘宝游客 Cookie
        # （__m_h5_tk / cna / t / tfst …）存下来收工；这些是打开首页就有的，用户根本
        # 没来得及扫码。界面随之显示「未识别登录态」，淘宝直播页不请求评论接口 → 零消息。
        # 和快手同一根因（relaxed 的「≥2 条同域 Cookie 就收工」），必须等真正的登录态字段。
        relaxed=False,
    ),
    "kuaishou": LoginSpec(
        source="kuaishou",
        label="快手",
        # 快手直播页右上角「登录」就是扫码窗口；登录后才会下发 userId /
        # kuaishou.server.web_st。登录页一打开就会种 did / clientid 等游客 cookie，
        # relaxed 会在扫码之前就收工（现场：0.9 秒就把 557 字符的游客 cookie 当成功），
        # 所以这里必须等真正的登录态字段。
        login_url="https://live.kuaishou.com/",
        cookie_domains=("kuaishou.com",),
        login_cookie_names=("userId", "kuaishou.server.web_st", "kuaishou.server.webday_st"),
        relaxed=False,
    ),
    "xiaohongshu": LoginSpec(
        source="xiaohongshu",
        label="小红书",
        # 小红书网页版登录态落在 web_session 上；打开首页就会种 a1 / webId 等游客 cookie，
        # 所以必须等真正的会话字段，不能开 relaxed。
        login_url="https://www.xiaohongshu.com/",
        cookie_domains=("xiaohongshu.com",),
        login_cookie_names=("web_session",),
        relaxed=False,
    ),
    "jd": LoginSpec(
        source="jd",
        label="京东",
        # 京东登录态是 thor / pt_key / pin；首页的 __jda / __jdu / 3AB9D23F7A4B3C9B 是设备游客 cookie，
        # 按 relaxed 会在扫码之前就收工，所以只认登录字段。
        login_url="https://passport.jd.com/new/login.aspx",
        cookie_domains=("jd.com",),
        login_cookie_names=("thor", "pt_key", "pin"),
        relaxed=False,
    ),
}
LOGIN_SOURCES: tuple[str, ...] = tuple(LOGIN_SPECS)


def spec_for(source: str) -> LoginSpec:
    """取平台登录规格；不认识的平台直接报错（不要静默当成抖音）。"""
    spec = LOGIN_SPECS.get(str(source or "").strip())
    if spec is None:
        raise ValueError(f"不支持自动获取Cookie的平台：{source}（可选：{'、'.join(LOGIN_SOURCES)}）")
    return spec


def profile_dir(source: str = "douyin") -> Path:
    """每个平台独立的 user-data-dir，互不串登录态；抖音沿用老的 PROFILE_DIR。"""
    if source == "douyin":
        return PROFILE_DIR
    return PROFILE_ROOT / spec_for(source).source

# Chrome / Edge 常见安装位置（顺序即优先级）
BROWSER_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)


class BrowserMissing(RuntimeError):
    """找不到可用的 Chrome/Edge。"""


def find_browser() -> str:
    """返回可执行的浏览器路径；显式配置优先，其次常见安装位置，最后 PATH。"""
    override = (os.environ.get("LIVESTREAM_BROWSER") or "").strip()
    if override and Path(override).exists():
        return override
    local = os.environ.get("LOCALAPPDATA") or ""
    candidates: list[str] = list(BROWSER_CANDIDATES)
    if local:
        candidates.insert(1, str(Path(local) / "Google/Chrome/Application/chrome.exe"))
    for item in candidates:
        if Path(item).exists():
            return item
    for name in ("chrome", "msedge"):
        found = _which(name)
        if found:
            return found
    raise BrowserMissing(
        "未找到 Chrome 或 Edge，无法自动获取 Cookie；"
        "请安装 Chrome，或设置环境变量 LIVESTREAM_BROWSER 指向浏览器 exe"
    )


def _which(name: str) -> str:
    """在 PATH 里找可执行文件（不需要第三方依赖）。"""
    exts = [".exe", ".cmd", ".bat", ""] if os.name == "nt" else [""]
    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        folder = folder.strip()
        if not folder:
            continue
        for ext in exts:
            candidate = Path(folder) / f"{name}{ext}"
            if candidate.exists():
                return str(candidate)
    return ""


def free_port() -> int:
    """找一个空闲端口给 CDP 用。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_domain(domain: str, source: str = "douyin") -> bool:
    """cookie 域名是否属于该平台（含子域，去掉前导点后比后缀）。"""
    host = str(domain or "").lstrip(".").lower()
    if not host:
        return False
    spec = spec_for(source)
    return any(host == item or host.endswith("." + item) for item in spec.cookie_domains)


def is_douyin_domain(domain: str) -> bool:
    """cookie 域名是否属于抖音（含子域，去掉前导点后比后缀）。"""
    return is_domain(domain, "douyin")


def join_cookies(items: list[dict[str, Any]], source: str = "douyin") -> str:
    """把 CDP 返回的 cookie 列表拼成请求头用的 "k1=v1; k2=v2"。

    只留属于该平台域名的 cookie（淘宝页面上的第三方 cookie 不能塞进淘宝的请求头）；
    同名 Cookie 只保留路径最深的那个（/ 以外的优先）；路径一样深时取域名更具体的
    （live.douyin.com 胜过 .douyin.com），避免双份同名值互相覆盖。
    """
    best: dict[str, tuple[tuple[int, int], str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        if not name or not is_domain(str(item.get("domain") or ""), source):
            continue
        path = str(item.get("path") or "/")
        if value == "" and name not in best:
            continue
        domain = str(item.get("domain") or "").lstrip(".")
        score = (len(path), len(domain))
        current = best.get(name)
        if current is None or score > current[0]:
            best[name] = (score, name, value)
    ordered = sorted(best.values(), key=lambda row: row[1])
    return "; ".join(f"{name}={value}" for _, name, value in ordered)


def cookie_pairs(cookie: str) -> dict[str, str]:
    """把 "k1=v1; k2=v2" 拆成字典（同名后出现的覆盖前面的）。"""
    pairs: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            pairs[name] = value.strip()
    return pairs


def has_login_cookie(cookie: str, source: str = "douyin") -> bool:
    """cookie 串里是否有该平台的登录态。

    抖音口径不变（sessionid / sid_tt …）。平台没配置登录态 cookie 名时退回"有 cookie 即算"。
    """
    spec = spec_for(source)
    if not spec.login_cookie_names:
        return bool(cookie_pairs(cookie))
    pairs = cookie_pairs(cookie)
    return any(name in pairs and pairs[name] for name in spec.login_cookie_names)


def cookie_expiry_from_items(items: list[dict[str, Any]], source: str = "douyin") -> float:
    """从 CDP 的 cookie 列表里挑出登录态 cookie 的最早过期时间（unix 秒，0=未知）。

    取最早的那个：登录态要等所有会话 cookie 都在，最早失效的那个决定整体还能不能用。
    全是 session cookie（expires <= 0）或识别不出登录态时返回 0，交给调用方按 TTL 估算。
    """
    names = set(spec_for(source).login_cookie_names)
    expiries: list[float] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if names and name not in names:
            continue
        try:
            expires = float(item.get("expires") or 0)
        except (TypeError, ValueError):
            continue
        if expires > 0:
            expiries.append(expires)
    return min(expiries) if expiries else 0.0


# ── 登录状态判定（真实可查，不假造） ──
# none=没存过 cookie；pending=正在等扫码；ok=cookie 存在且没过期；expired=过期了。
STATUS_NONE = "none"
STATUS_PENDING = "pending"
STATUS_OK = "ok"
STATUS_EXPIRED = "expired"
STATUS_LABELS = {
    STATUS_NONE: "未连接",
    STATUS_PENDING: "等待扫码",
    STATUS_OK: "已连接",
    STATUS_EXPIRED: "已过期",
}


def cookie_deadline(saved_at: float = 0.0, expires_at: float = 0.0) -> tuple[float, bool]:
    """返回（判定用的失效时间, 是否估算）。

    cookie 自带 expires（unix 秒）就用它；session cookie 没有过期时间，
    按「最近一次登录 + COOKIE_TTL」估算，并把 estimated 标记出去，界面要写明。
    """
    if expires_at and float(expires_at) > 0:
        return float(expires_at), False
    if saved_at and float(saved_at) > 0:
        return float(saved_at) + COOKIE_TTL, True
    return 0.0, True


def cookie_status(
    cookie: str,
    saved_at: float = 0.0,
    expires_at: float = 0.0,
    source: str = "douyin",
    running: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """一份 cookie 的真实状态：有没有、是不是登录态、什么时候过期、上次登录时间。"""
    cookie = (cookie or "").strip()
    stamp = float(now if now is not None else time.time())
    deadline, estimated = cookie_deadline(saved_at, expires_at)
    has_cookie = bool(cookie)
    has_login = has_login_cookie(cookie, source) if cookie else False
    if not has_cookie:
        status = STATUS_PENDING if running else STATUS_NONE
    elif deadline > 0 and stamp >= deadline:
        status = STATUS_EXPIRED
    else:
        status = STATUS_OK
    remaining = max(0.0, round(deadline - stamp)) if deadline > 0 else 0.0
    return {
        "source": source,
        "status": status,
        "state": STATUS_LABELS[status],
        "has_cookie": has_cookie,
        "has_login": has_login,
        "cookieLen": len(cookie),
        "login_at": _iso(saved_at),
        "expires_at": _iso(deadline),
        "saved_ts": float(saved_at or 0.0),
        "expires_ts": float(deadline),
        "remaining": remaining,
        "expiry_estimated": bool(has_cookie and estimated),
    }


def _iso(ts: float) -> str:
    """unix 秒 → "YYYY-MM-DD HH:MM:SS"（0 或非法值给空串，界面好判断"没有"）。"""
    try:
        value = float(ts or 0.0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))


def describe_cookie_status(
    state: dict[str, Any],
    label: str = "该平台",
    button: str = "自动获取Cookie",
) -> str:
    """把状态翻成一句人话（界面提示用）。

    ``button`` 是界面上那颗按钮的文案：所有能登录的平台统一叫「自动获取Cookie」。
    提示里必须写主播真正能点到的那个名字，否则会出现「点了没这个按钮」。
    """
    status = str(state.get("status") or STATUS_NONE)
    if status == STATUS_PENDING:
        return "已打开浏览器，请在弹出的窗口里扫码或登录…"
    if status == STATUS_EXPIRED:
        return f"{label}登录 Cookie 已过期（{state.get('expires_at') or '时间未知'}），请重新点「{button}」登录。"
    if status == STATUS_OK:
        if state.get("has_login"):
            hint = "，过期时间按登录时间估算" if state.get("expiry_estimated") else ""
            return f"{label}登录 Cookie 有效（{state.get('login_at')} 登录{hint}）。"
        return (
            f"已保存 {label} Cookie，但里面没有识别出该平台的登录态字段；"
            f"采集很可能仍是游客身份，建议点「{button}」重新登一次。"
        )
    return f"还没有{label}登录 Cookie，可以点「{button}」从浏览器里自动获取，也可以手工粘贴。"


def missing_dependency() -> str:
    """扫码登录需要的依赖缺了哪个（缺就返回中文原因，够就返回空串）。

    抖音这条链路本来就是 httpx + websockets，不依赖 Playwright；但用户机器上
    websockets 被裁掉时，以前只会报 "获取失败：No module named 'websockets'"，
    这里提前说清楚，免得用户以为是浏览器或账号的问题。
    """
    for module, hint in (("websockets", "pip install websockets"), ("httpx", "pip install httpx")):
        try:
            __import__(module)
        except Exception:  # noqa: BLE001 - 任何导入失败都当缺依赖
            return f"自动获取Cookie缺少依赖 {module}，请执行 {hint} 后重启客户端"
    return ""


class CookieCapturer:
    """起浏览器 → 等登录 → 取 Cookie 的一次性任务（source 决定登录页与 cookie 域名）。"""

    def __init__(
        self,
        on_cookie: Callable[[str], Awaitable[None] | None] | None = None,
        source: str = "douyin",
    ) -> None:
        self._source = spec_for(source).source
        self._spec = spec_for(source)
        self._on_cookie = on_cookie
        self._task: asyncio.Task | None = None
        self._proc: subprocess.Popen | None = None
        self._stop = asyncio.Event()
        # 取到 Cookie 后要不要留着浏览器窗口（界面「登录 Cookie」行上的那个开关，
        # 值来自 config.sources.keep_login_browser）。默认关窗，和以前一样。
        self._keep_open = False
        self._state: dict[str, Any] = {
            "source": self._source,
            "label": self._spec.label,
            "running": False,
            "loggedIn": False,
            "message": "未开始",
            "url": self._spec.login_url,
            "startedAt": 0.0,
            "finishedAt": 0.0,
            "timeout": DEFAULT_TIMEOUT,
            "cookieLen": 0,
            "expiresAt": 0.0,
            "browser": "",
            "port": 0,
            # 取到 Cookie 后窗口是否被有意留着（界面据此提示「自己关掉」）
            "browserKept": False,
        }

    # ── 状态 ──
    def status(self) -> dict[str, Any]:
        state = dict(self._state)
        if state["running"] and state["startedAt"]:
            state["elapsed"] = round(time.time() - float(state["startedAt"]), 1)
            state["left"] = max(0.0, round(float(state["timeout"]) - state["elapsed"], 1))
        else:
            state["elapsed"] = state.get("elapsed", 0.0)
            state["left"] = 0.0
        return state

    async def start(
        self,
        url: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        port: int = 0,
        keep_open: bool = False,
    ) -> dict[str, Any]:
        """开始一次抓取；已在跑就直接返回当前状态。

        port > 0 表示不新起浏览器，直接连这个已开的调试端口
        （适合用户自己用 --remote-debugging-port 打开 Chrome 的场景）。

        keep_open=True 表示「取到 Cookie 后别关浏览器窗口」（界面那个开关）；
        超时 / 失败 / 手动停止仍然收窗，免得留下一堆没人管的窗口。
        """
        if self._task is not None and not self._task.done():
            return self.status()
        if self._proc is not None and self._proc.poll() is None:
            # 上一轮勾了「保留窗口」留下的浏览器还开着：换新的一轮之前先收掉，
            # 否则新进程会撞上同一个 user-data-dir，把调试端口丢给那个老窗口。
            await asyncio.to_thread(self._close_browser)
        target = (url or self._spec.login_url).strip() or self._spec.login_url
        if not target.startswith(("http://", "https://")):
            target = self._spec.login_url
        problem = missing_dependency()
        if problem:
            self._state.update(
                running=False, loggedIn=False, message=problem, url=target,
                finishedAt=time.time(), cookieLen=0,
            )
            logger.warning(problem)
            return self.status()
        self._stop = asyncio.Event()
        self._keep_open = bool(keep_open)
        self._state.update(
            running=True, loggedIn=False, message="正在启动浏览器…", url=target,
            startedAt=time.time(), finishedAt=0.0, timeout=float(timeout or DEFAULT_TIMEOUT),
            cookieLen=0, expiresAt=0.0, port=max(0, int(port or 0)), browserKept=False,
        )
        self._task = asyncio.create_task(self._run(target), name=f"{self._source}-cookie")
        return self.status()

    async def stop(self) -> dict[str, Any]:
        """请求停止：关浏览器、收拾任务。"""
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"停止 Cookie 抓取时出现异常：{exc}")
        await asyncio.to_thread(self._close_browser)
        # 手动停止一律收窗：勾了「保留窗口」留下的那个也在这里关掉，界面不用再提示。
        self._state["browserKept"] = False
        if self._state["running"]:
            self._state.update(running=False, message="已停止", finishedAt=time.time())
        return self.status()

    # ── 主流程 ──
    async def _run(self, url: str) -> None:
        try:
            port = int(self._state.get("port") or 0)
            if port > 0:
                self._state.update(browser="", message=f"正在连接已打开的浏览器（调试端口 {port}）…")
                logger.info(f"复用已开启的浏览器调试端口：{port}")
            else:
                exe = await asyncio.to_thread(find_browser)
                port = free_port()
                self._state.update(browser=exe, port=port, message="正在启动浏览器…")
                await asyncio.to_thread(self._launch, exe, port, url)
            self._state["message"] = (
                f"请在打开的浏览器窗口里登录{self._spec.label}（扫码或账号密码）…"
            )
            ws_url = await self._wait_target(port)
            cookie = await self._watch(ws_url)
            if cookie:
                self._state.update(
                    loggedIn=True, cookieLen=len(cookie),
                    message=(
                        "已获取登录 Cookie（浏览器窗口已保留，用完随手关掉即可）"
                        if self._keep_open
                        else "已获取登录 Cookie"
                    ),
                    expiresAt=float(self._state.get("expiresAt") or 0.0),
                )
                if self._on_cookie is not None:
                    result = self._on_cookie(cookie)
                    if asyncio.iscoroutine(result):
                        await result
                logger.info(f"{self._spec.label} Cookie 已获取（{len(cookie)} 字符）")
            elif self._stop.is_set():
                self._state["message"] = "已停止"
            else:
                self._state["message"] = "等待登录超时，未获取到 Cookie"
        except BrowserMissing as exc:
            self._state["message"] = str(exc)
            logger.warning(str(exc))
        except asyncio.CancelledError:
            self._state["message"] = "已停止"
            raise
        except Exception as exc:  # noqa: BLE001
            self._state["message"] = f"获取失败：{exc}"
            logger.warning(f"{self._spec.label} Cookie 获取失败：{exc}")
        finally:
            if self._wants_kept_window():
                # 主播勾了「保留浏览器窗口」且已经登录成功：这次收尾不关窗，留着他接着用。
                # 下一轮 start() / stop() / 退出客户端都会把它收掉（_close_browser 只认自己起的进程）。
                self._state["browserKept"] = True
            else:
                await asyncio.to_thread(self._close_browser)
            self._state.update(running=False, finishedAt=time.time())
            self._task = None

    def _wants_kept_window(self) -> bool:
        """登录成功 + 主播要保留窗口 → 收尾不关浏览器（失败/超时/手动停止永远关）。"""
        return bool(self._keep_open and self._state.get("loggedIn"))

    def _launch(self, exe: str, port: int, url: str) -> None:
        """同步起浏览器进程（放线程里跑，避免阻塞事件循环）。"""
        home = profile_dir(self._source)
        home.mkdir(parents=True, exist_ok=True)
        args = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={home}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-features=Translate,OptimizationHints",
            "--window-size=1180,900",
            # 上次是靠强杀退出（_close_browser / 用户直接关窗）时，别弹「要恢复页面吗？」
            # 气泡盖住登录页；页面本身由我们自己打开。
            "--hide-crash-restore-bubble",
            url,
        ]
        # 浏览器是 GUI 程序本来就没控制台；仍走 hidden_kwargs() 统一入口，但必须
        # show_window=True（不传 STARTUPINFO 的 SW_HIDE）：否则 Chrome 首个窗口会被
        # 隐藏/画成纯白空窗，主播根本扫不到登录二维码。
        # 保留「新进程组」标记（停止抓取时按组结束，不误伤别的浏览器窗口）。
        self._proc = subprocess.Popen(  # noqa: S603 - 固定路径，参数不来自用户输入
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **hidden_kwargs(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), show_window=True),
        )
        logger.info(f"已启动浏览器获取{self._spec.label} Cookie：{exe}（CDP 端口 {port}）")

    async def _wait_target(self, port: int) -> str:
        """等 CDP 端口起来，返回第一个页面 target 的 WebSocket 地址。"""
        deadline = time.time() + CDP_START_TIMEOUT
        last_error = ""
        async with httpx.AsyncClient(timeout=2.0) as client:
            while time.time() < deadline:
                if self._stop.is_set():
                    raise RuntimeError("已停止")
                proc = self._proc
                if proc is not None and proc.poll() is not None:
                    raise RuntimeError(
                        "浏览器启动后立刻退出，调试端口没开起来。常见原因：安全软件拦截、"
                        "当前环境不允许子进程（如沙箱），或 Chrome 需要以管理员身份运行"
                    )
                try:
                    resp = await client.get(f"http://127.0.0.1:{port}/json/list")
                    if resp.status_code == 200:
                        targets = resp.json()
                        pages = [
                            item for item in targets
                            if item.get("type") == "page" and item.get("webSocketDebuggerUrl")
                        ]
                        pages.sort(key=lambda item: 0 if str(item.get("url", "")).startswith("http") else 1)
                        if pages:
                            return str(pages[0]["webSocketDebuggerUrl"])
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)
                await asyncio.sleep(0.4)
        raise RuntimeError(f"浏览器调试端口未就绪（{last_error or '超时'}）")

    async def _watch(self, ws_url: str) -> str:
        """连上 CDP，轮询 Cookie，直到出现登录态或超时。"""
        import websockets

        deadline = time.time() + float(self._state["timeout"])
        async with websockets.connect(ws_url, max_size=None, open_timeout=10) as ws:
            msg_id = 0

            async def call(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                nonlocal msg_id
                msg_id += 1
                await ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=10)
                    data = json.loads(raw)
                    if data.get("id") == msg_id:
                        return data
                    # 事件通知（Network.* 之类）直接忽略

            await call("Network.enable")
            await call("Page.bringToFront")
            while time.time() < deadline:
                if self._stop.is_set():
                    return ""
                try:
                    data = await call("Network.getAllCookies")
                except asyncio.TimeoutError:
                    continue
                items = (data.get("result") or {}).get("cookies") or []
                cookie = join_cookies(list(items), self._source)
                if cookie:
                    # 过期时间只放在 state 里，由调用方（PlatformLogin）落库
                    self._state["expiresAt"] = cookie_expiry_from_items(list(items), self._source)
                if cookie and has_login_cookie(cookie, self._source):
                    return cookie
                # 没命中登录态 cookie 名时，relaxed 平台允许"同一域名下已有多条 cookie"先收工，
                # 存下来的 cookie 会被如实标成 has_login=False，界面不会假绿。
                if cookie and self._spec.relaxed and len(cookie_pairs(cookie)) >= 2:
                    return cookie
                self._state["cookieLen"] = len(cookie)
                await asyncio.sleep(POLL_INTERVAL)
        return ""

    def _close_browser(self) -> None:
        """关掉我们起的浏览器（只关这个进程，不动用户自己的窗口）。"""
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"关闭浏览器失败（忽略）：{exc}")
