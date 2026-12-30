# -*- coding: UTF-8 -*-
"""视频号「纯 HTTP 直连」备用源：不开浏览器，直接请求中控台接口。

为什么需要它：网页采集（shipinhao.py）要靠 Playwright/CDP 打开中控台，吃内存、
也可能被无头指纹挡住。纯 HTTP 直连只用一个 httpx.AsyncClient，资源低、启动快，
适合做第二条通道。

链路（与 wordweb/Get-Tencent-Video-Live-Barrage-Gifts 的公开实现一致）：

    login Cookie（扫码登录时已经存进 sources.shipinhao.cookie）
      → POST /auth/auth_data                 拿 finderUsername / 昵称
      → POST /helper/helper_upload_params    拿 X-WECHAT-UIN
      → POST /live/check_live_status         拿 liveId / liveObjectId / 开播状态
      → POST /live/get_live_info             初始化直播间会话
      → POST /live/join_live                 拿 liveCookies
      → 循环 POST /live/msg                   拿 msgList / appMsgList / liveInfo，
                                              每次响应里的新 liveCookies 要回填

关键点：liveCookies 是会话级 token，每次响应都会换；X-WECHAT-UIN 必须和登录账号
一致；Cookie 失效时接口返回 300020，只能让主播重新扫码。这些都是纯 HTTP 直连比
浏览器模式更脆弱的地方，所以它只做备用源，默认仍是 web。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
from loguru import logger

from src.utils.sources.shipinhao import (
    ShipinhaoSource,
    _clean_text,
    _to_int,
)
from src.utils.sources.web_base import BACKOFF_STEPS, USER_AGENT

API_ROOT = "https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin"
MSG_URL = f"{API_ROOT}/live/msg"
HTTP_TIMEOUT = 30.0
NOT_LIVE_WAIT = 30.0
# Cookie 失效 / 登录态被踢：重试也没用，等主播换 Cookie
AUTH_ERR_CODES = frozenset({300020, 300011, 300024})

BASE_HEADERS: dict[str, str] = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Content-Type": "application/json",
    "Origin": "https://channels.weixin.qq.com",
    "Referer": "https://channels.weixin.qq.com/platform/live/liveBuild",
    "User-Agent": USER_AGENT,
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "sec-ch-ua": '"Google Chrome";v="124", "Chromium";v="124", "Not-A.Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}


class ShipinhaoHttpError(RuntimeError):
    """HTTP 直连的基类错误。"""


class ShipinhaoAuthError(ShipinhaoHttpError):
    """Cookie / 登录态不可用。"""


class ShipinhaoNotLive(ShipinhaoHttpError):
    """已登录，但当前没有开播。"""


class ShipinhaoApiError(ShipinhaoHttpError):
    """接口返回非 0 errCode。"""

    def __init__(self, code: Any, message: str = "") -> None:
        self.code = _to_int(code, -1)
        self.message = message
        super().__init__(f"接口返回 errCode={code}（{message or '未知错误'}）")


def _parse_cookie(raw: str) -> dict[str, str]:
    """把 "k1=v1; k2=v2" 拆成 httpx 能直接用的字典。"""
    out: dict[str, str] = {}
    for part in (raw or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name, value = name.strip(), value.strip()
        if name:
            out[name] = value
    return out


class ShipinhaoHttpSource(ShipinhaoSource):
    """视频号（纯 HTTP 直连）。"""

    name = "shipinhao"
    label = "视频号（HTTP 直连）"
    CONF_KEY = "shipinhao"
    DEFAULT_INTERVAL = 0.8

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._client: httpx.AsyncClient | None = None
        self._headers: dict[str, str] = {}
        self._cookies: dict[str, str] = {}
        self._finder_username = ""
        self._nickname = ""
        self._live_id = ""
        self._live_object_id = ""
        self._live_cookies = ""
        self._live_description = ""
        self._device_id = uuid.uuid4().hex

    # ── 生命周期 ──
    async def _start(self) -> None:
        if not self.cookie().strip():
            raise RuntimeError(
                f"{self.label}需要登录 Cookie：请先在「直播平台」页点「自动获取Cookie」"
                "（主播微信扫码），或手工粘贴视频号 Cookie"
            )
        self._task = asyncio.create_task(self._run(), name="shipinhao-http")
        logger.info(
            f"{self.label}开始采集：{API_ROOT}（HTTP 直连，无需浏览器，间隔 {self.interval()} 秒）"
        )

    async def _stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._close_client()
        logger.info(f"{self.label}已停止采集")

    async def _close_client(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass

    # ── 重连主循环 ──
    async def _run(self) -> None:
        step = 0
        while True:
            try:
                await self._bootstrap()
                step = 0
                await self._poll()
            except asyncio.CancelledError:
                raise
            except ShipinhaoNotLive as exc:
                self._connected = False
                self._error = str(exc)
                logger.warning(self._error)
                await self._close_client()
                await asyncio.sleep(NOT_LIVE_WAIT)
            except ShipinhaoAuthError as exc:
                self._connected = False
                self._error = str(exc)
                logger.warning(self._error)
                await self._close_client()
                await asyncio.sleep(NOT_LIVE_WAIT)
            except Exception as exc:  # noqa: BLE001
                self._connected = False
                if isinstance(exc, ShipinhaoApiError) and exc.code in AUTH_ERR_CODES:
                    self._error = (
                        f"{self.label}登录态失效（errCode={exc.code}）。"
                        "请重新「自动获取Cookie」后再试。"
                    )
                elif isinstance(exc, ShipinhaoHttpError):
                    self._error = str(exc)
                else:
                    self._error = f"{self.label}HTTP 直连失败：{type(exc).__name__}: {exc}"
                logger.warning(self._error)
                await self._close_client()
                delay = BACKOFF_STEPS[min(step, len(BACKOFF_STEPS) - 1)]
                step += 1
                await asyncio.sleep(delay)

    # ── 初始化 ──
    async def _bootstrap(self) -> None:
        await self._close_client()
        cookie = self.cookie().strip()
        if not cookie:
            raise ShipinhaoAuthError(
                f"{self.label}未配置 Cookie：请先点「自动获取Cookie」登录视频号助手"
            )
        self._cookies = _parse_cookie(cookie)
        self._headers = dict(BASE_HEADERS)
        self._headers["finger-print-device-id"] = self._device_id
        wxuin = self._cookies.get("wxuin") or ""
        self._headers["X-WECHAT-UIN"] = str(wxuin) if wxuin else "0000000000"

        self._finder_username = ""
        self._nickname = ""
        self._live_id = ""
        self._live_object_id = ""
        self._live_cookies = ""
        self._live_description = ""
        self._net_ok = False
        self._net_baseline_done = False
        self._baseline_done = False
        self._online = -1

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT, connect=10.0),
            follow_redirects=True,
            headers=self._headers,
            cookies=self._cookies,
        )
        await self._auth_data()
        await self._helper_upload_params()
        await self._check_live()
        await self._get_live_info()
        await self._join_live()

        self._opened_at = time.monotonic()
        self._connected = True
        self._error = ""
        logger.info(
            f"{self.label}已登录：{self._nickname or '视频号'}；"
            f"直播间：{self._live_description or self._live_id}"
        )

    def _payload(self, **extra: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "timestamp": str(int(time.time() * 1000)),
            "_log_finder_uin": "",
            "_log_finder_id": self._finder_username,
            "rawKeyBuff": None,
            "pluginSessionId": None,
            "scene": 7,
            "reqScene": 7,
        }
        data.update(extra)
        return data

    async def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        client = self._client
        if client is None:
            raise ShipinhaoHttpError(f"{self.label}HTTP 客户端未初始化")
        url = f"{API_ROOT}{path}"
        try:
            response = await client.post(url, json=data)
        except httpx.HTTPError as exc:
            raise ShipinhaoHttpError(f"{self.label}请求 {path} 失败：{exc}") from exc
        if response.status_code >= 400:
            raise ShipinhaoHttpError(f"{self.label}请求 {path} 返回 HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ShipinhaoHttpError(f"{self.label}接口 {path} 返回的不是 JSON") from exc
        return payload if isinstance(payload, dict) else {}

    async def _auth_data(self) -> None:
        payload = await self._post("/auth/auth_data", self._payload())
        code = payload.get("errCode")
        if _to_int(code, -1) != 0:
            raise ShipinhaoAuthError(
                f"{self.label}登录态无效（errCode={code}，{payload.get('errMsg') or '未知错误'}）。"
                "请重新「自动获取Cookie」后再试。"
            )
        data = payload.get("data") or {}
        finder = data.get("finderUser") if isinstance(data, dict) else {}
        finder = finder if isinstance(finder, dict) else {}
        username = str(finder.get("finderUsername") or "").strip()
        if not username:
            raise ShipinhaoAuthError(
                f"{self.label}Cookie 里没有视频号身份：可能登录的是观众号，或 Cookie 已过期。"
            )
        self._finder_username = username
        self._nickname = _clean_text(finder.get("nickname"))
        logger.debug(f"{self.label}auth_data: finderUsername={username}")

    async def _helper_upload_params(self) -> None:
        """拿 X-WECHAT-UIN。失败不致命（可以先用手上的 wxuin 继续）。"""
        try:
            payload = await self._post("/helper/helper_upload_params", self._payload())
        except ShipinhaoHttpError as exc:
            logger.warning(f"{self.label}获取 upload params 失败（继续）：{exc}")
            return
        code = payload.get("errCode")
        if _to_int(code, -1) != 0:
            logger.warning(f"{self.label}获取 upload params 返回 errCode={code}（继续）")
            return
        data = payload.get("data") or {}
        uin = data.get("uin") if isinstance(data, dict) else None
        if uin not in (None, ""):
            uin_text = str(uin)
            self._headers["X-WECHAT-UIN"] = uin_text
            if self._client is not None:
                self._client.headers["X-WECHAT-UIN"] = uin_text
            logger.debug(f"{self.label}X-WECHAT-UIN={uin_text}")

    async def _check_live(self) -> None:
        payload = await self._post("/live/check_live_status", self._payload())
        code = payload.get("errCode")
        if _to_int(code, -1) != 0:
            if _to_int(code, -1) in AUTH_ERR_CODES:
                raise ShipinhaoAuthError(
                    f"{self.label}check_live_status 登录态失效（errCode={code}），请点「自动获取Cookie」重新登录。"
                )
            raise ShipinhaoApiError(code, str(payload.get("errMsg") or ""))
        data = payload.get("data") or {}
        data = data if isinstance(data, dict) else {}
        live_id = str(data.get("liveId") or "").strip()
        object_id = str(data.get("liveObjectId") or "").strip()
        description = _clean_text(data.get("description"))
        status = _to_int(data.get("status"), 1 if live_id else 0)
        if not live_id or not object_id:
            raise ShipinhaoNotLive(
                f"{self.label}当前没有开播（接口没返回 liveId/liveObjectId）。"
                "请先开播，再启动采集。"
            )
        if status != 1:
            raise ShipinhaoNotLive(
                f"{self.label}当前没有开播（{description or '未知直播间'}）。"
                "视频号中控台接口只在直播中可用，请先开播。"
            )
        self._live_id = live_id
        self._live_object_id = object_id
        self._live_description = description
        logger.info(
            f"{self.label}直播间已就绪：{description or live_id}（liveId={live_id}）"
        )

    async def _get_live_info(self) -> None:
        """初始化会话；失败只记 debug，不阻塞后面的 join_live。"""
        try:
            payload = await self._post(
                "/live/get_live_info", self._payload(liveObjectId=self._live_object_id)
            )
        except ShipinhaoHttpError as exc:
            logger.debug(f"{self.label}get_live_info 失败（继续）：{exc}")
            return
        code = payload.get("errCode")
        if _to_int(code, -1) != 0:
            logger.debug(f"{self.label}get_live_info 返回 errCode={code}（继续）")

    async def _join_live(self) -> None:
        payload = await self._post(
            "/live/join_live",
            self._payload(
                objectId=self._live_object_id,
                finderUsername=self._finder_username,
                liveId=self._live_id,
            ),
        )
        code = payload.get("errCode")
        if _to_int(code, -1) != 0:
            if _to_int(code, -1) in AUTH_ERR_CODES:
                raise ShipinhaoAuthError(
                    f"{self.label}join_live 登录态失效（errCode={code}），请点「自动获取Cookie」重新登录。"
                )
            raise ShipinhaoApiError(code, str(payload.get("errMsg") or ""))
        data = payload.get("data") or {}
        data = data if isinstance(data, dict) else {}
        live_cookies = str(data.get("liveCookies") or "").strip()
        if not live_cookies:
            raise ShipinhaoApiError(code, "join_live 没返回 liveCookies")
        self._live_cookies = live_cookies
        logger.debug(f"{self.label}已拿到 liveCookies（{len(live_cookies)} 字符）")

    # ── 轮询 ──
    async def _poll(self) -> None:
        while True:
            payload = await self._post(
                "/live/msg",
                self._payload(
                    objectId=self._live_object_id,
                    finderUsername=self._finder_username,
                    liveCookies=self._live_cookies,
                    liveId=self._live_id,
                    longpollingScene=0,
                ),
            )
            code = payload.get("errCode")
            if _to_int(code, -1) != 0:
                if _to_int(code, -1) in AUTH_ERR_CODES:
                    raise ShipinhaoAuthError(
                        f"{self.label}live/msg 登录态失效（errCode={code}），请点「自动获取Cookie」重新登录。"
                    )
                raise ShipinhaoApiError(code, str(payload.get("errMsg") or ""))
            data = payload.get("data") or {}
            data = data if isinstance(data, dict) else {}
            new_cookies = str(data.get("liveCookies") or "").strip()
            if new_cookies:
                self._live_cookies = new_cookies
            await self._handle_net_payload(MSG_URL, payload)
            await asyncio.sleep(min(max(self.interval(), 0.2), 3.0))

    def headless(self) -> bool:
        """HTTP 直连不启动浏览器。"""
        return False

    # ── 状态 ──
    def status(self) -> dict[str, Any]:
        data = super().status()
        data.update(
            {
                "mode": "http",
                "console": "",
                "consoleFound": bool(self._net_ok),
                "net": self._net_ok,
                "netFrames": self._net_frames,
                "netEvents": self._net_events,
                "pageUrl": "",
                "visibleRetry": False,
                "liveId": self._live_id,
                "liveDescription": self._live_description,
                "finderUsername": self._finder_username,
            }
        )
        return data
