# -*- coding: UTF-8 -*-
"""数字人画面的 MJPEG 中继（2026-12-12 方案 B）。

为什么换掉 WebRTC
----------------
以前绿幕窗口 / 数字人管理预览 / 画布取景框**各自**和 LiveTalking 建一条 PeerConnection：
同一个数字人被 N 个页面各连一条，会话池要记账、要判谁先谁后、旧会话要不要放——任何一次
判断失误就是「互相杀」，界面上就是连上十几秒黑一次。浏览器侧还要受自动播放策略、ICE
consent 的约束。2026-12-12 一整天就耗在这上面。

现在换成**服务端集中分发**：
- LiveTalking 用 --output mjpeg 启动：它只渲染一次，把最新一帧编码成 JPEG 放着；
- 本模块向它要**唯一一条**会话（POST /stream/open），并把这个 sessionid 记进会话池
  ——于是 /humanaudio 投音频的会话由我们持有，不再依赖浏览器回报；
- 所有页面都只是 <img src="/api/digital-human/stream.mjpg">：一个请求、一份字节流，
  没有 WebRTC、没有会话竞争、<img> 也没有自动播放限制。

诚实边界
--------
- 需要 LiveTalking 以 --output mjpeg 启动（老的 webrtc 模式下拿不到画面，会给 400）；
- MJPEG 没有音轨：声音仍然由调用方经 /humanaudio 投给引擎，画面侧只做「看」。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator

import httpx

logger = logging.getLogger(__name__)

# 给 httpx 留足读超时（引擎预热模型时可能几秒不出帧）
STREAM_TIMEOUT = httpx.Timeout(30.0, connect=5.0)


class MjpegStream:
    """向 LiveTalking 要一条 MJPEG 会话，并把画面中继给本机页面。"""

    def __init__(self, cfg: Any, digital: Any, provider: str = "") -> None:
        self._cfg = cfg
        self._digital = digital
        # 一家一条：livestream_avatar 和 live_talking 可以同时在线，各要各的会话
        self._provider = str(provider or "").strip().lower()
        self._session = ""
        self._lock = asyncio.Lock()
        self._opening = None
        # 最近一次打不开的原因（界面/排障用；成功时清空）
        self.last_error = ""

    @property
    def session(self) -> str:
        return self._session

    def _client(self) -> Any:
        """这一家的客户端：当前启用那家就是 digital.client，其它家走通道客户端。"""
        try:
            name = self._provider or self._digital.provider
            return self._digital.channel_client(name)
        except Exception:
            return None

    def _base(self) -> str:
        try:
            return str(getattr(self._client(), "base", "") or "").rstrip("/")
        except Exception:
            return ""

    async def open(self) -> str:
        """确保引擎那边有一条正在渲染的会话，返回它的 sessionid（失败返回空串）。"""
        async with self._lock:
            if self._session:
                return self._session
            if self._opening is not None and not self._opening.done():
                return await self._opening
            self._opening = asyncio.ensure_future(self._open_once())
            try:
                return await self._opening
            finally:
                self._opening = None

    async def _open_once(self) -> str:
        base = self._base()
        if not base:
            return ""
        body: dict[str, Any] = {}
        avatar = ""
        name = self._provider or self._digital.provider
        try:
            avatar = str(self._digital.service(name).avatar_id or "").strip()
        except Exception:
            avatar = ""
        if avatar:
            body["avatar"] = avatar
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(base + "/stream/open", json=body)
                data = resp.json() if resp.content else {}
        except Exception as exc:  # noqa: BLE001 - 引擎没起 / 不是 mjpeg 模式都走这里
            # 把目标地址一起打出来：连不上时最容易搞错的就是 base（端口 / 尾部斜杠 / 老配置）
            logger.warning("打开数字人画面流失败（%s）：%s", base, exc)
            self.last_error = "%s：%s" % (base, exc)
            return ""
        if resp.status_code >= 400 or int(data.get("code", 0) or 0) != 0:
            logger.warning("打开数字人画面流被拒：%s %s", resp.status_code, data.get("msg"))
            self.last_error = str(data.get("msg") or ("HTTP %s" % resp.status_code))
            return ""
        sid = str((data.get("data") or {}).get("sessionid") or "").strip()
        if sid:
            self._session = sid
            self.last_error = ""
            # 会话由我们持有：立刻挂到这一家服务商上（记池子 + 客户端 session），
            # 这样 /humanaudio、/is_speaking、/interrupt 投的就是这条会话。
            try:
                self._digital.attach_stream_session(name, sid)
            except Exception as exc:  # noqa: BLE001
                logger.debug("记录画面流会话失败（不影响画面）：%s", exc)
            logger.info("数字人画面流已就绪（MJPEG · %s）：%s", name, sid)
        return self._session

    def forget(self, session: str = "") -> None:
        """引擎那边会话没了：下次取画面时重新开一条。"""
        if not session or session == self._session:
            self._session = ""

    async def close(self) -> None:
        sid = self._session
        self._session = ""
        base = self._base()
        if not sid or not base:
            return
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(base + "/stream/close", params={"session": sid})
        except Exception as exc:  # noqa: BLE001 - 收尾失败不能挡住退出
            logger.debug("关闭画面流失败（忽略）：%s", exc)

    async def relay_pcm(self, client: httpx.AsyncClient) -> AsyncIterator[bytes]:
        """把引擎的 16k/16bit 单声道 PCM 转给页面，WebAudio 按时间轴排程播放。"""
        sid = await self.open()
        if not sid:
            return
        base = self._base()
        try:
            async with client.stream("GET", base + "/stream.pcm", params={"session": sid},
                                     timeout=STREAM_TIMEOUT) as resp:
                if resp.status_code >= 400:
                    return
                async for chunk in resp.aiter_raw():
                    if chunk:
                        yield chunk
        except (httpx.HTTPError, asyncio.CancelledError) as exc:
            logger.debug("音频流中断：%s", exc)

    async def relay(self, client: httpx.AsyncClient, profile: str = "main") -> AsyncIterator[bytes]:
        """把引擎的 multipart 原样转发给浏览器（<img> 直接就能放）。

        profile：main = 上播窗口（fps/quality 听引擎的 stream_*），
                 preview = 数字人管理预览 / 画布取景框（引擎那边编得更省）。
        """
        sid = await self.open()
        if not sid:
            return
        base = self._base()
        url = base + "/stream.mjpg"
        params = {"session": sid}
        if profile in ("main", "preview"):
            params["profile"] = profile
        try:
            async with client.stream("GET", url, params=params, timeout=STREAM_TIMEOUT) as resp:
                if resp.status_code >= 400:
                    self.forget(sid)
                    return
                async for chunk in resp.aiter_raw():
                    if chunk:
                        yield chunk
        except (httpx.HTTPError, asyncio.CancelledError) as exc:
            # 客户端关页面 / 引擎重启：断开就是常态，别当错误刷日志
            logger.debug("画面流中断：%s", exc)
            self.forget(sid)
