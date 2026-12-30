# -*- coding: UTF-8 -*-
"""Vidu 数字人（S2 组件版）的 HTTP 客户端。

提取自 cyber-xiaoya-live-main（AGPL-3.0，作者天工开帧）的 src/vidu/client.py，
按本项目改写。参考实现是「模块级全局配置 + 全局 httpx client」（configure(conf)
改组级 CONF），而本项目会热重载配置、还能同时挂多个数字人服务商——全局单例会把
A 服务商的地址/key 用到 B 上，热重载后旧连接也会带着旧证书。所以这里 base_url /
api_key / 超时全部落在实例上，httpx 连接由实例自己持有，出错统一翻成 AvatarError
（message 直接给主播看）。

端点（与参考实现一致）：
    POST /live/s_avatar/component      建组件版会话（回 live.id + managed_rtc）
    GET  /live/v1/lives/{live_id}      查这一场的状态
    GET  /ent/v2/credits               查账号额度（也是探测 api_key 有没效的手段）
    GET  /live/v1/avatars              账号下的数字人形象列表

鉴权：Authorization: Token vda_xxx
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from loguru import logger

from src.utils.avatar.base import AvatarError

DEFAULT_BASE = "https://api.vidu.cn"
DEFAULT_TIMEOUT = 8.0
# 错误文案里带多少响应体：界面提示框放得下，再长主播也不会看
BODY_LIMIT = 300

try:  # certifi 是 httpx 的传递依赖；打包/精简环境里系统 CA 可能不存在
    import certifi

    _VERIFY: str | bool = certifi.where()
except Exception:  # noqa: BLE001 - 没有 certifi 就退回系统信任库
    _VERIFY = True


def normalize_base(base_url: str) -> tuple[str, str]:
    """把主播填的各种写法收敛成 (scheme, host)。

    主播会填 `api.vidu.cn`、`https://api.vidu.cn/`，甚至把文档里
    `https://api.vidu.cn/live/v1/...` 整条贴进来。Vidu 的域名后面不带路径，
    所以这里只留「协议 + 域名（含端口，本机联调要用）」，路径一律丢掉；
    没写协议按 https（http:// 开头的保留 http，方便指到内网代理）。
    """
    text = str(base_url or "").strip()
    if not text:
        text = DEFAULT_BASE
    if "://" not in text:
        text = "https://" + text.lstrip("/")
    parts = urlsplit(text)
    scheme = (parts.scheme or "https").lower()
    if scheme not in ("http", "https"):
        scheme = "https"
    host = (parts.netloc or "").strip().lower() or urlsplit(DEFAULT_BASE).netloc
    return scheme, host


def _snippet(text: str, limit: int = BODY_LIMIT) -> str:
    """响应体压成一行再截断：JSON 的换行会把界面提示框撑爆。"""
    flat = " ".join(str(text or "").split())
    return flat[:limit]


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:160] if text else exc.__class__.__name__


class ViduClient:
    """一份配置一个实例：不读全局状态，换地址/换 key 只需要换实例。"""

    def __init__(self, base_url: str, api_key: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        scheme, host = normalize_base(base_url)
        self.scheme = scheme
        self.host = host                 # 只留域名：WS 信令拼 wss://{host} 用它
        self.base_url = f"{scheme}://{host}"
        self.api_key = str(api_key or "").strip()
        try:
            self.timeout = max(1.0, float(timeout))
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        self._client: httpx.AsyncClient | None = None

    # ── 连接 ──
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(verify=_VERIFY, timeout=httpx.Timeout(self.timeout))
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Token {self.api_key}", "Content-Type": "application/json"}

    async def close(self) -> None:
        """关掉连接池（服务商被停用 / 配置热重载换实例时调）。"""
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.aclose()
            except Exception as exc:  # noqa: BLE001 - 关闭失败不该再抛给上层
                logger.debug("关闭 Vidu HTTP 连接失败：{}", exc)

    # ── 请求 ──
    async def _request(self, action: str, method: str, path: str, *,
                       timeout: float | None = None, **kwargs: Any) -> dict:
        # 没 key 直接在这里拦：省得先发一次注定 401 的请求，还让主播去看英文报错
        if not self.api_key:
            raise AvatarError("还没填 Vidu 的 API Key")
        url = self.base_url + path
        try:
            resp = await self._http().request(method, url, headers=self._headers(),
                                              timeout=timeout or self.timeout, **kwargs)
        except httpx.HTTPError as exc:
            raise AvatarError("连不上 Vidu（%s）：%s。检查网络和「服务地址」，稍后重试。"
                              % (self.base_url, _short(exc))) from exc
        except Exception as exc:  # noqa: BLE001 - 原始异常一律不出这一层
            raise AvatarError("Vidu %s失败：%s" % (action, _short(exc))) from exc
        return self._check(resp, action)

    def _check(self, resp: httpx.Response, action: str) -> dict:
        """状态码和响应体都进文案：Vidu 的 4xx 才是唯一能看懂「被谁拒了」的信息。"""
        if resp.status_code >= 400:
            raise AvatarError("Vidu %s失败：HTTP %s %s"
                              % (action, resp.status_code, _snippet(resp.text)))
        if not resp.content:
            return {}
        try:
            body = resp.json()
        except ValueError as exc:
            raise AvatarError("Vidu %s失败：返回的不是 JSON（%s）"
                              % (action, _snippet(resp.text))) from exc
        if not isinstance(body, dict):
            raise AvatarError("Vidu %s失败：返回格式不对（%s）" % (action, _snippet(str(body))))
        return body

    # ── 接口 ──
    async def create_component(self, body: dict, timeout: float = 120) -> dict:
        """建组件版会话：回包里的 live.id 是会话号，managed_rtc 是观看端入会凭证。"""
        return await self._request("创建数字人会话", "POST", "/live/s_avatar/component",
                                   timeout=timeout, json=body or {})

    async def get_live(self, live_id: str) -> dict:
        """查这一场的状态（live_id 走 URL 路径，必须转义掉特殊字符）。"""
        return await self._request("查询数字人会话", "GET",
                                   "/live/v1/lives/%s" % quote(str(live_id or ""), safe=""))

    async def credits(self) -> dict:
        return await self._request("查询账号额度", "GET", "/ent/v2/credits",
                                   params={"show_detail": "false"})

    async def list_avatars(self, page: int = 0, size: int = 100) -> dict:
        return await self._request("拉取数字人形象", "GET", "/live/v1/avatars",
                                   params={"pager.page": int(page), "pager.pagesz": int(size)})

    async def create_avatar(self, image_uri: str, name: str = "") -> dict:
        """上传图片创建「形象资产」：组件版建会话就能用返回的 avatar_id。"""
        body = {"image_uri": str(image_uri or "").strip()}
        if name:
            body["name"] = str(name).strip()
        return await self._request("创建数字人形象", "POST", "/live/v1/avatars",
                                   json=body, timeout=300)
