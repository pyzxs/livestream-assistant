# -*- coding: UTF-8 -*-
"""Vidu 组件版 WebSocket 信令（wss://{host}/live/v1/external-lives/{live_id}/stream）。

提取自 cyber-xiaoya-live-main（AGPL-3.0，作者天工开帧）的 src/vidu/signaling.py：
协议要点、类型常量、conn_init 的重试策略都照参考实现，改动只有三处，原因写在改动处。

协议要点（官方《详细参数》）：
- 文本帧 = JSON {"type","live_id","conn_id","seq_id","payload"}；二进制帧 = 裸 PCM
  （s16le / 24kHz / mono，48 字节 = 1 毫秒）
- 首帧必须是 conn_init(1)；回执成功前上行的音频 / 打断 / 文本会被服务端丢掉
- conn_init_ack(2).success=true 才算就绪；error_code=NOT_READY → 重发 conn_init，
  **不要重连 WS**（服务端还在起渲染实例）
- 服务端约每 5 秒发 ping、约 15 秒没 pong 就断（普通数据帧不续期）；websockets 库
  自己回 pong，所以这里只需 ping_interval/ping_timeout
- 上行：5=挂断 7=打断 9=输入文本 10=输出文本；下行：2=回执 6=强制挂断（随后关连接）

鉴权：服务端场景用 Authorization 头；浏览器场景才用 client_secret query 参数。
"""
from __future__ import annotations

import asyncio
import json
import ssl
import time
from typing import Any

import websockets
from loguru import logger

from src.utils.avatar.base import AvatarError

DEFAULT_WS_PATH = "/live/v1/external-lives/{live_id}/stream"

TYPE_CONN_INIT, TYPE_CONN_INIT_ACK = 1, 2
TYPE_HANGUP, TYPE_FORCE_HANGUP = 5, 6
TYPE_INTERRUPT = 7

# conn_init_ack.error_code 里「值得再等一下」的：服务端还在起渲染实例
RETRYABLE_CODES = {"NOT_READY"}

# 单次 WS 发送的上限：TCP / WS 缓冲写满（云端不消费、网络半断）时 send 会一直挂着，
# 于是「打断」「挂断」「推流」全卡在这个 await 上——云端那场 live 还开着按秒计费，
# 本地却连超时都等不到。所有上行都经过 _send / send_audio，统一在这一层加闸。
SEND_TIMEOUT = 5.0

try:  # 与 httpx 同源（certifi）的信任库：打包/精简环境里系统 CA 可能不存在
    import certifi

    _CA_FILE: str | None = certifi.where()
except Exception:  # noqa: BLE001
    _CA_FILE = None


def ssl_context() -> ssl.SSLContext:
    if _CA_FILE:
        try:
            return ssl.create_default_context(cafile=_CA_FILE)
        except Exception:  # noqa: BLE001 - 证书文件坏了就退回系统信任库
            pass
    return ssl.create_default_context()


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:160] if text else exc.__class__.__name__


async def _open_ws(url: str, headers: dict[str, str], **kwargs: Any) -> Any:
    """建 WS 连接，兼容 websockets 新版/老版的头参数名。

    websockets 14 起把 extra_headers 改名 additional_headers（本项目 venv 是 17.x），
    但打包机或别人的环境可能是 12.x/13.x。参数名写错只会得到 TypeError，所以先试新名，
    仅在「这个参数名不认识」时退回旧名——别的 TypeError 照抛，不掩盖真问题。
    """
    try:
        return await websockets.connect(url, additional_headers=headers, **kwargs)
    except TypeError as exc:
        if "additional_headers" not in str(exc):
            raise
        logger.debug("websockets 版本较老（{}），改用 extra_headers 建连", websockets.__version__)
        return await websockets.connect(url, extra_headers=headers, **kwargs)


def envelope(t: int, live_id: str, payload: dict, conn_id: str, seq: int) -> dict:
    return {"type": t, "live_id": str(live_id), "conn_id": conn_id,
            "seq_id": seq, "payload": payload}


class ComponentSignaling:
    """一条组件版会话的 WS 信令：建连 → conn_init → 推 PCM / 打断 → 关闭。

    一个实例只服务一个 live_id；换会话（断线、换形象）就新建一个，别复用。
    """

    def __init__(self, host: str, live_id: str, ws_path: str = "",
                 conn_id: str | None = None, api_key: str | None = None) -> None:
        self.host = str(host or "").strip() or "api.vidu.cn"
        self.live_id = str(live_id)
        self.ws_path = ws_path or DEFAULT_WS_PATH
        self.conn_id = conn_id or f"comp-{time.time_ns() % 10**9}"
        self.api_key = api_key or ""
        self.ws: Any = None
        self.seq = 0
        self.audio_bytes = 0            # 已上行 PCM 字节（48 字节 = 1 毫秒）
        self.last_send = 0.0
        self.last_recv = 0.0
        self.closing = False
        # 下行事件队列：本项目不消费它（只关心连接断没断），所以有界、满了丢最旧，
        # 免得一场长直播下来这里默默涨成几百兆
        self.events: asyncio.Queue = asyncio.Queue(maxsize=256)
        self.init_ok = False
        self._ack_evt: asyncio.Event = asyncio.Event()
        self._ack: dict = {}
        self._listener: asyncio.Task | None = None
        # 断线取证：服务端因心跳超时/审核/额度关连接时，close_code/reason 与
        # 「对端正常关」能区分开，日志里能看出到底是谁先松的手
        self.close_info: dict = {}

    # ── 状态 ──
    @property
    def alive(self) -> bool:
        """连接还在不在（推流循环每帧都看它，断了要立刻报错而不是继续喂）。"""
        if self.closing or self.ws is None:
            return False
        state = getattr(self.ws, "state", None)
        name = str(getattr(state, "name", "") or "")
        if name:
            return name.upper() == "OPEN"
        return not bool(getattr(self.ws, "closed", False))

    # ── 建连 / 初始化 ──
    async def connect(self) -> None:
        path = self.ws_path.format(live_id=self.live_id)
        url = f"wss://{self.host}{path}?conn_id={self.conn_id}"
        headers = {"Authorization": f"Token {self.api_key}"} if self.api_key else {}
        try:
            self.ws = await _open_ws(url, headers, max_size=None, ssl=ssl_context(),
                                     ping_interval=10, ping_timeout=20, close_timeout=5)
        except Exception as exc:  # noqa: BLE001 - 原始异常不出这一层
            raise AvatarError("连不上 Vidu 的实时渲染通道（wss://%s）：%s"
                              % (self.host, _short(exc))) from exc
        self.last_send = self.last_recv = time.time()
        self._listener = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        """读下行。websockets 新版对端关闭时 `async for` 是正常结束而非抛错，
        所以无论怎么退出都要补一个 type=-1 事件，否则上层以为会话还活着。
        """
        ws = self.ws
        try:
            async for raw in ws:
                self.last_recv = time.time()
                if not isinstance(raw, str):
                    continue            # 服务端理论上不下发二进制；收到也忽略
                try:
                    msg = json.loads(raw)
                except Exception:  # noqa: BLE001 - 脏帧不该打断整条会话
                    continue
                t = msg.get("type")
                p = msg.get("payload") or {}
                if t == TYPE_CONN_INIT_ACK:
                    ack = p.get("conn_init_ack") or {}
                    self._ack = {"success": bool(ack.get("success")),
                                 "error_code": ack.get("error_code") or "",
                                 "error_msg": ack.get("error_msg") or ""}
                    if self._ack["success"]:
                        self.init_ok = True
                    self._ack_evt.set()
                    continue
                self._put_event(msg)
        except websockets.ConnectionClosed as exc:
            self.close_info = {"who": "closed", "code": getattr(exc, "code", None),
                               "reason": str(getattr(exc, "reason", "") or "")[:120]}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 下行泵的异常只记录，不往外抛
            self.close_info = {"who": "error", "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        if not self.closing:
            self.close_info.setdefault("who", "peer_eof")   # 正常结束 = 对端关的
            self._put_event({"type": -1,
                             "payload": {"event": "ws_closed", "close": dict(self.close_info)}})

    def _put_event(self, event: dict) -> None:
        try:
            self.events.put_nowait(event)
        except asyncio.QueueFull:
            try:
                self.events.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self.events.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def conn_init(self, retries: int = 15, interval: float = 2.0) -> bool:
        """发 conn_init 直到成功回执。

        NOT_READY 是「渲染实例还没起来」，正常重试（不重连 WS）；LIVE_ENDED /
        LIVE_CONN_INIT_FAILED 这类说明这一场已经废了，必须重建会话——抛 AvatarError
        让上层知道「别重发 conn_init，去建新会话」。
        """
        last_code = ""
        for _ in range(1, max(0, int(retries)) + 1):
            if self.closing or self.ws is None:
                return False
            self._ack_evt.clear()
            self._ack = {}
            await self._send(TYPE_CONN_INIT, {"conn_init": {"version": 1}})
            try:
                await asyncio.wait_for(self._ack_evt.wait(), timeout=max(0.1, float(interval)))
            except asyncio.TimeoutError:
                last_code = "ack_timeout"
                continue
            ack = self._ack
            if ack.get("success"):
                return True
            last_code = ack.get("error_code") or "unknown"
            if last_code not in RETRYABLE_CODES:
                raise AvatarError("Vidu 渲染侧拒绝连接：%s %s（要重新建会话）"
                                  % (last_code, ack.get("error_msg") or ""))
        raise AvatarError("Vidu 渲染侧一直没就绪（最后一次：%s），稍后重试"
                          % (last_code or "没收到回执"))

    # ── 上行 ──
    async def _send(self, t: int, payload: dict) -> None:
        if self.ws is None:
            raise AvatarError("Vidu 的实时通道还没连上")
        self.seq += 1
        self.last_send = time.time()
        text = json.dumps(envelope(t, self.live_id, payload, self.conn_id, self.seq),
                          ensure_ascii=False)
        try:
            await asyncio.wait_for(self.ws.send(text), timeout=SEND_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise AvatarError("给 Vidu 发信令超时（type=%s，%.0fs）：连接可能已半断"
                              % (t, SEND_TIMEOUT)) from exc
        except Exception as exc:  # noqa: BLE001
            raise AvatarError("给 Vidu 发信令失败（type=%s）：%s" % (t, _short(exc))) from exc

    async def interrupt(self) -> None:
        """打断当前这段话（画面立刻回 idle，云端丢掉没播完的音频）。"""
        await self._send(TYPE_INTERRUPT, {})

    async def hangup(self, reason: str = "client_hangup") -> None:
        """挂断：告诉云端这一场结束（不挂的话它会按时长计费/占实例）。"""
        await self._send(TYPE_HANGUP, {"hangup": {"hangup_reason": reason}})

    async def send_audio(self, data: bytes) -> None:
        """裸 PCM 二进制帧（s16le / 24kHz / mono）。调用方负责按实时节奏喂。"""
        if self.ws is None:
            raise AvatarError("Vidu 的实时通道还没连上")
        self.last_send = time.time()
        self.audio_bytes += len(data)
        try:
            await asyncio.wait_for(self.ws.send(data), timeout=SEND_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise AvatarError("给 Vidu 推音频超时（%.0fs）：连接可能已半断" % SEND_TIMEOUT) from exc
        except Exception as exc:  # noqa: BLE001
            raise AvatarError("给 Vidu 推音频失败：%s" % _short(exc)) from exc

    # ── 关闭 ──
    async def close(self) -> None:
        self.closing = True
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.cancel()
        ws, self.ws = self.ws, None
        if ws is not None:
            try:
                # 半断的连接上 ws.close() 也会挂住（等对端 close 帧）：这里给个上限，
                # 否则挂断流程走完却永远回不到调用方，下一场会话建不起来。
                await asyncio.wait_for(ws.close(), timeout=SEND_TIMEOUT)
            except Exception as exc:  # noqa: BLE001 - 关连接失败无所谓，别再抛
                logger.debug("关闭 Vidu WS 失败：{}", exc)

    def stats(self) -> dict:
        """诊断用（日志/问题排查）：推了多少、现在闲多久、初始化过没有。"""
        now = time.time()
        return {"conn_id": self.conn_id, "seq": self.seq,
                "audio_bytes": self.audio_bytes,
                "audio_seconds": round(self.audio_bytes / 48000.0, 2),
                "idle_send": round(now - self.last_send, 1) if self.last_send else -1.0,
                "idle_recv": round(now - self.last_recv, 1) if self.last_recv else -1.0,
                "init_ok": self.init_ok}
