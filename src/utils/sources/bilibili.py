# -*- coding: UTF-8 -*-
"""B站（bilibili）直播弹幕采集：走官方 web 弹幕 WebSocket 协议，免 Cookie 也能听。

链路（协议流程参考 cyber-xiaoya-danmaku-main 的 bilibili_client.py，AGPL-3.0，
作者天工开帧；这里按本项目的 asyncio 结构重写，不复制其代码）：

    room_init 拿真实房间号 + 开播状态
      → WBI 签名的 getDanmuInfo 拿 token / host_list
      → wss://{host}/sub 连上，op=7 鉴权（protover=2, zlib）
      → op=5 收命令流，op=3 心跳回包带人气值
      → 归一化成 LiveEvent 交给上层（事件种类与网页采集源完全一致）

要点（踩过的坑都写在注释里）：
  * 鉴权里的 uid 必须和 token 同源：一律问 nav 接口要 mid，
    Cookie 里的 DedeUserID 不能直接用——SESSDATA 失效后服务端按游客发 token，
    这时再报登录 uid 会被立刻踢下线，表现为「连上→鉴权→断开」死循环。
  * 未开播时服务端会立刻关连接，所以没开播就只低频（60 秒）探活，不反复握手。
  * 全程只依赖 httpx + websockets（都已是主依赖），不需要浏览器。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import struct
import time
import zlib
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from loguru import logger

from src.config.settings import normalize_bilibili_mode
from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources.base import Handler, LiveSource
from src.utils.sources.protobuf_lite import ProtoError, parse_fields

from src.utils.sources.bilibili_proto import *  # noqa: F401,F403
from src.utils.sources.bilibili_proto import (_ANY_DIGITS, _KEY_IN_URL, _ROOM_IN_QUERY, _ROOM_IN_URL, _as_float, _as_int, _b64, _clean_nick, _describe_error)  # noqa: F401



class BilibiliSource(LiveSource):
    """B站直播间弹幕源（协议直连，不依赖浏览器）。"""

    name = "bilibili"
    label = "B站（协议直连）"

    def __init__(self, cfg, handler: Handler) -> None:
        super().__init__(cfg, handler)
        self._task: asyncio.Task | None = None
        self._stop_flag = asyncio.Event()
        self._http: httpx.AsyncClient | None = None
        self._room_input = ""
        self._room_id = 0
        self._live = False
        self._offline = False
        self._auth_ok = False
        self._online = 0
        self._frames = 0
        self._messages = 0
        self._restarts = 0
        self._unknown: dict[str, int] = {}
        self._agg: dict[str, dict[str, Any]] = {}
        self._seen: dict[tuple, float] = {}
        self._gift_v1_at = 0.0
        # 风控启动包（票据 + WBI 密钥）与登录态探测的缓存
        self._boot_until = 0.0
        self._ticket = ""
        self._mixin = ""
        self._home_done = False
        self._nav_mid = 0
        self._nav_until = 0.0
        # 看门狗：最后一次收到帧的时刻（0 = 刚建连还没收到）。
        # 只发心跳不验活的话，半死的连接（对端不回、也不关）会一直挂着
        # async for 不动，界面上看着「已连接」，实际一条弹幕都不进来。
        self._last_recv = 0.0

    # ── 配置 ──
    @property
    def conf(self):
        return getattr(self.cfg.sources, "bilibili", None)

    def room_input(self) -> str:
        box = self.conf
        if box is None:
            return ""
        return parse_room_input(getattr(box, "live_room_id", "") or getattr(box, "live_url", ""))

    def room_url(self) -> str:
        room = self.room_input()
        return f"https://live.bilibili.com/{room}" if room else ""

    def listen_mode(self) -> str:
        """界面「通信方式」：ws = 有 Cookie 就用登录态（默认）；guest = 强制游客鉴权。"""
        return normalize_bilibili_mode(getattr(self.conf, "listen_mode", "ws"))

    def cookie(self) -> str:
        """游客模式返回空串 = 全程游客鉴权，忽略配置里那份 Cookie。

        「协议直连 · 游客模式」存在的意义就是给 Cookie 被风控的情况一条退路：
        SESSDATA 还在但一用就被踢（连上→鉴权→断开死循环）时，切成游客反而稳。
        """
        if self.listen_mode() == "guest":
            return ""
        return str(getattr(self.conf, "cookie", "") or "").strip()

    # ── 生命周期 ──
    async def _start(self) -> None:
        room = self.room_input()
        if not room:
            raise RuntimeError("B站未配置直播间地址，请先在配置里填写直播间链接或房间号")
        self._room_input = room
        self._stop_flag = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="bilibili-source")
        logger.info("B站采集启动：房间 {}（{}）", room, self.room_url())

    async def _stop(self) -> None:
        self._stop_flag.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        # 还没结算的连击礼物先冲掉，别把主播的收入统计丢了
        for key in list(self._agg):
            await self._flush_key(key)
        http, self._http = self._http, None
        if http is not None:
            try:
                await http.aclose()
            except Exception:
                pass
        self._auth_ok = False
        self._offline = False

    # ── 主循环 ──
    async def _run(self) -> None:
        step = 0
        try:
            while not self._stop_flag.is_set():
                try:
                    if self._http is None:
                        self._http = httpx.AsyncClient(follow_redirects=True)
                    await self._prepare()
                    if not self._live:
                        # 未开播：服务端会立刻关连接，这里只低频探活，不反复握手
                        self._connected = False
                        self._offline = True
                        self._error = ""
                        step = 0
                        await self._sleep(OFFLINE_POLL_SECONDS)
                        continue
                    self._offline = False
                    self._restarts += 1
                    await self._session()
                    step = 0
                    await self._sleep(RETRY_SECONDS)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._connected = False
                    self._auth_ok = False
                    self._error = _describe_error(self.label, exc)
                    delay = BACKOFF_STEPS[min(step, len(BACKOFF_STEPS) - 1)]
                    step += 1
                    logger.warning("B站采集出错（{} 秒后重试）：{}", delay, exc)
                    await self._sleep(delay)
        finally:
            self._connected = False

    async def _sleep(self, seconds: float) -> None:
        """等一会儿，但停止信号能立刻打断（不然停采要等满 60 秒）。"""
        try:
            await asyncio.wait_for(self._stop_flag.wait(), timeout=max(float(seconds), 0.05))
        except asyncio.TimeoutError:
            pass

    # ── HTTP：启动包 / 房间信息 / 弹幕服务器 ──
    async def _get_json(self, url: str, params: dict[str, Any] | None = None, referer: str = REFERER) -> dict[str, Any]:
        if self._http is None:
            self._http = httpx.AsyncClient(follow_redirects=True)
        headers = {"User-Agent": USER_AGENT, "Referer": referer}
        cookie = self._cookie_header()
        if cookie:
            headers["Cookie"] = cookie
        resp = await self._http.get(url, params=params, headers=headers, timeout=HTTP_TIMEOUT)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError("B站接口返回的不是 JSON 对象")
        return payload

    def _cookie_header(self, with_ticket: bool = True) -> str:
        """用户 Cookie 优先，再补上 jar 里领到的 buvid3 / b_nut / 票据，同名的只留一份。"""
        parts: list[str] = []
        names: set[str] = set()
        raw = self.cookie()
        if raw:
            parts.append(raw.rstrip(";"))
            for piece in raw.split(";"):
                if "=" in piece:
                    names.add(piece.split("=", 1)[0].strip())
        if self._http is not None:
            try:
                for key, value in self._http.cookies.items():
                    if key in names:
                        continue
                    names.add(key)
                    parts.append(f"{key}={value}")
            except Exception:
                pass
        if with_ticket and self._ticket:
            parts = [p for p in parts if not p.startswith("bili_ticket=")]
            parts.append(f"bili_ticket={self._ticket}")
        return "; ".join(p for p in parts if p)

    async def _warm_home(self) -> None:
        """访问一次首页，让 cookie jar 领到 buvid3（没有它接口容易吃 -352 风控）。"""
        if self._home_done or self.cookie():
            return
        self._home_done = True
        if self._http is None:
            self._http = httpx.AsyncClient(follow_redirects=True)
        try:
            await self._http.get(
                HOME_URL,
                headers={"User-Agent": USER_AGENT, "Referer": HOME_URL},
                timeout=HTTP_TIMEOUT,
            )
        except Exception as exc:
            logger.debug("B站首页预热失败（继续）：{}", exc)

    async def _boot(self) -> None:
        """拿 bili_ticket + WBI 密钥，缓存 2 天；失败就退回只问 nav 接口。"""
        now = time.time()
        if self._mixin and self._boot_until > now:
            return
        await self._warm_home()
        ok = await self._boot_ticket(now)
        if not ok:
            ok = await self._boot_nav_keys()
        if not ok:
            raise RuntimeError("拿不到 B站 WBI 密钥（img_key/sub_key），接口可能被风控")
        self._boot_until = time.time() + BOOT_TTL

    async def _boot_ticket(self, now: float) -> bool:
        ts = int(now)
        sign = hmac.new(BOOT_KEY, f"ts{ts}".encode("utf-8"), hashlib.sha256).hexdigest()
        url = f"{API_TICKET}?key_id=ec02&hexsign={sign}&context%5Bts%5D={ts}&csrf="
        if self._http is None:
            self._http = httpx.AsyncClient(follow_redirects=True)
        try:
            resp = await self._http.post(
                url,
                headers={"User-Agent": USER_AGENT, "Referer": HOME_URL},
                timeout=HTTP_TIMEOUT,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            logger.debug("B站票据获取失败（改用 nav 兜底）：{}", exc)
            return False
        if not isinstance(payload, dict):
            return False
        body = payload.get("data") or {}
        self._ticket = str(body.get("ticket") or "")
        nav = body.get("nav") or {}
        return self._apply_keys(str(nav.get("img") or ""), str(nav.get("sub") or ""))

    async def _boot_nav_keys(self) -> bool:
        try:
            payload = await self._get_json(API_NAV, referer=HOME_URL)
        except Exception as exc:
            logger.warning("B站 nav 接口也不可用：{}", exc)
            return False
        if _as_int(payload.get("code"), 0) != 0:
            return False
        wbi = (payload.get("data") or {}).get("wbi_img") or {}
        return self._apply_keys(str(wbi.get("img_url") or ""), str(wbi.get("sub_url") or ""))

    def _apply_keys(self, img_url: str, sub_url: str) -> bool:
        img_key = wbi_key_from_url(img_url)
        sub_key = wbi_key_from_url(sub_url)
        if not (img_key and sub_key):
            return False
        self._mixin = wbi_mixin(img_key, sub_key)
        return True

    async def _auth_uid(self) -> int:
        """鉴权用的 uid：**必须**和 token 同源，所以一律问 nav，不用 Cookie 里的 DedeUserID。

        源码里的教训：SESSDATA 失效后 getDanmuInfo 按游客发 token，这时还报登录 uid，
        服务端会立刻关连接，表现为「已连接→鉴权→断开」的死循环。
        """
        now = time.time()
        if self._nav_until > now:
            return self._nav_mid
        mid = 0
        try:
            payload = await self._get_json(API_NAV, referer=HOME_URL)
            body = payload.get("data") or {}
            if _as_int(payload.get("code"), 0) == 0 and body.get("isLogin"):
                mid = _as_int(body.get("mid"), 0)
        except Exception as exc:
            logger.warning("B站登录态探测失败，按游客鉴权：{}", exc)
            mid = 0
        self._nav_mid = mid
        self._nav_until = time.time() + NAV_TTL
        return mid

    async def _prepare(self) -> None:
        """取真实房间号与开播状态。"""
        await self._boot()
        payload = await self._get_json(API_ROOM_INIT, params={"id": self._room_input})
        if _as_int(payload.get("code"), 0) != 0:
            raise RuntimeError(f"room_init 失败：{payload.get('message') or payload.get('code')}")
        body = payload.get("data") or {}
        room_id = _as_int(body.get("room_id"), 0)
        if room_id <= 0:
            raise RuntimeError("room_init 没有返回真实房间号，请检查房间号是否正确")
        status = _as_int(body.get("live_status"), 0)
        if room_id != self._room_id:
            logger.info("B站直播间：{} → 真实房间号 {}", self._room_input, room_id)
        self._room_id = room_id
        # 0 未开播；1 直播中；2 轮播（轮播房也有弹幕服务，按开播处理）
        self._live = status != 0

    async def _danmu_info(self) -> tuple[str, list[dict[str, Any]]]:
        params = wbi_sign({"id": str(self._room_id), "type": "0"}, self._mixin)
        payload = await self._get_json(API_DANMU_INFO, params=params)
        code = _as_int(payload.get("code"), 0)
        if code != 0:
            raise RuntimeError(f"getDanmuInfo 失败：code={code} {payload.get('message') or ''}".strip())
        body = payload.get("data") or {}
        token = str(body.get("token") or "")
        hosts = [h for h in (body.get("host_list") or []) if isinstance(h, dict)]
        if not hosts:
            hosts = [{"host": DEFAULT_HOST, "wss_port": DEFAULT_PORT}]
        return token, hosts

    # ── WebSocket 会话 ──
    async def _session(self) -> None:
        token, hosts = await self._danmu_info()
        uid = await self._auth_uid()
        auth = json.dumps(
            {
                "uid": uid,
                "roomid": self._room_id,
                "protover": PROTOVER_ZLIB,
                "platform": "web",
                "type": 2,
                "key": token,
                "clientver": "2.0.11",
            },
            separators=(",", ":"),
        ).encode("utf-8")
        self._last_recv = 0.0
        last_exc: Exception | None = None
        # getDanmuInfo 下发的接入点不止一个：只试 hosts[0] 时，那台机器抽风 / 被墙
        # 就一直重连同一台，主播看到的是「一直连不上」。前几个逐个试。
        for entry in list(hosts or [])[:MAX_HOST_TRIES]:
            if self._stop_flag.is_set():
                return
            item = entry if isinstance(entry, dict) else {}
            host = str(item.get("host") or DEFAULT_HOST)
            port = _as_int(item.get("wss_port"), DEFAULT_PORT) or DEFAULT_PORT
            url = f"wss://{host}:{port}{WS_PATH}"
            logger.info("B站弹幕连接：{}（房间 {}，uid {}）", url, self._room_id, uid)
            try:
                await self._run_ws(url, auth)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if self._stop_flag.is_set():
                    return
                logger.warning("B站弹幕接入点 {} 不可用，换下一个：{}", url, exc)
        if last_exc is not None:
            raise last_exc

    async def _run_ws(self, url: str, auth: bytes) -> None:
        from websockets.asyncio.client import connect as ws_connect
        from websockets.exceptions import ConnectionClosed

        try:
            async with ws_connect(
                url,
                additional_headers={"Origin": REFERER.rstrip("/"), "User-Agent": USER_AGENT},
                open_timeout=OPEN_TIMEOUT,
                close_timeout=2.0,
                max_size=MAX_WS_SIZE,
                ping_interval=None,
            ) as ws:
                self._connected = True
                self._last_recv = time.monotonic()
                await ws.send(pack_frame(OP_AUTH, auth))
                heartbeat = asyncio.create_task(self._heartbeat(ws), name="bilibili-heartbeat")
                sweep = asyncio.create_task(self._sweep(), name="bilibili-combo")
                try:
                    async for raw in ws:
                        if self._stop_flag.is_set():
                            break
                        await self._on_frame(raw)
                finally:
                    heartbeat.cancel()
                    sweep.cancel()
                    await asyncio.gather(heartbeat, sweep, return_exceptions=True)
                if not self._stop_flag.is_set():
                    logger.info("B站弹幕连接被服务端关闭，准备重连")
        except ConnectionClosed as exc:
            raise RuntimeError(f"B站弹幕通道被关闭（{exc}）") from exc

    async def _heartbeat(self, ws) -> None:
        try:
            while not self._stop_flag.is_set():
                await asyncio.sleep(HEARTBEAT_SECONDS)
                await ws.send(pack_frame(OP_HEARTBEAT, HEARTBEAT_BODY))
                # 心跳只是「发」不算活着：正常连接每 30 秒一定会回 op=3。
                # 连续 3 个周期一帧都没收到（半死连接：对端不回也不关）就主动断开，
                # 交给外层重连循环，而不是假装已连接、一条弹幕都不进。
                waited = time.monotonic() - self._last_recv
                if self._last_recv and waited > STALE_SECONDS:
                    logger.warning("B站弹幕 {:.0f} 秒没有任何回包，主动断开重连", waited)
                    await ws.close(code=1000, reason="stale")
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    async def _sweep(self) -> None:
        """礼物连击的静默结算：没有新弹幕时也能在 1.5 秒后把连击冲掉。"""
        try:
            while not self._stop_flag.is_set():
                await asyncio.sleep(0.5)
                await self._flush_expired()
        except asyncio.CancelledError:
            raise

    async def _on_frame(self, raw: Any) -> None:
        body = raw.encode("utf-8") if isinstance(raw, str) else raw
        frame = unpack_frame(body)
        if frame is None:
            return
        op, protover, payload = frame
        self._frames += 1
        self._last_recv = time.monotonic()
        if op == OP_AUTH_REPLY:
            code = 0
            try:
                payload_json = json.loads(payload.decode("utf-8", "ignore"))
                if isinstance(payload_json, dict):
                    code = _as_int(payload_json.get("code"), 0)
            except Exception:
                code = 0
            if code != 0:
                self._auth_ok = False
                raise RuntimeError(
                    f"B站弹幕鉴权被拒（code={code}）。"
                    "Cookie 可能已失效，请点「自动获取Cookie」重新登录，或把 Cookie 清空后按游客采集。"
                )
            self._auth_ok = True
            self._error = ""
            logger.info("B站弹幕鉴权成功（房间 {}）", self._room_id)
            return
        if op == OP_HEARTBEAT_REPLY:
            if len(payload) >= 4:
                self._online = struct.unpack(">I", payload[:4])[0]
                await self.emit(
                    LiveEvent(
                        kind=ev.ONLINE_STATS,
                        source=self.name,
                        content=str(self._online),
                        raw={"online": self._online, "total": self._online, "platform": self.name},
                    )
                )
            return
        if op != OP_MESSAGE:
            return
        for cmd, data in decode_messages(payload, protover):
            self._messages += 1
            await self._dispatch(cmd, data)

    # ── 命令分发 ──
    @staticmethod
    def _body(data: dict[str, Any]) -> dict[str, Any]:
        body = data.get("data")
        if isinstance(body, dict):
            return body
        info = data.get("info")
        return info if isinstance(info, dict) else {}

    async def _dispatch(self, cmd: str, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        name = cmd.upper()
        if name.startswith("DANMU_MSG"):
            await self._on_danmu(data)
            return
        if name in IGNORED_COMMANDS:
            return
        if name.startswith("INTERACT_WORD"):
            await self._on_interact(name, data)
            return
        if name.startswith("LIKE_INFO_V3_CLICK"):
            await self._on_like(data)
            return
        if name in ("SEND_GIFT", "COMBO_SEND"):
            await self._gift_tick(self._body(data), cmd)
            return
        if "GIFT" in name and "V2" in name:
            await self._on_gift_v2(data)
            return
        if name.startswith("GUARD_BUY"):
            await self._on_guard(data)
            return
        if name.startswith("SUPER_CHAT_MESSAGE"):
            await self._on_super_chat(data)
            return
        if name.startswith("USER_TOAST_MSG"):
            await self._on_toast(data)
            return
        if name.startswith("PREPARING"):
            logger.info("B站直播间回到「未开播」（PREPARING），等待下一场")
            self._live = False
            return
        if name.startswith("LIVE"):
            logger.info("B站直播间开播信号（LIVE）")
            self._live = True
            return
        self._note_unknown(cmd)

    async def _on_danmu(self, data: dict[str, Any]) -> None:
        info = data.get("info")
        if not isinstance(info, list) or len(info) < 3:
            return
        content = str(info[1] or "").strip()
        meta = info[2] if isinstance(info[2], list) else []
        nick = _clean_nick(meta[1]) if len(meta) > 1 else ""
        uid = str(meta[0] or "") if meta else ""
        if not content:
            return
        await self.emit(
            LiveEvent(
                kind=ev.CHAT,
                user=nick or "观众",
                user_id=uid,
                content=content,
                source=self.name,
                raw={"text": content, "platform": self.name, "cmd": "DANMU_MSG"},
            )
        )

    async def _on_interact(self, name: str, data: dict[str, Any]) -> None:
        body = self._body(data)
        if name.endswith("_V2") or body.get("pb"):
            parsed = parse_interact_v2(body.get("pb"))
            uname = _clean_nick(parsed.get("uname"))
            real = _clean_nick(parsed.get("real"))
            # 隐私设置会把昵称打码成 1**2；子消息里带未打码的昵称就优先用它
            if real and "*" in uname:
                uname = real
            msg_type = _as_int(parsed.get("msg_type"), 0)
            room = _as_int(parsed.get("room"), 0)
            uid = ""
        else:
            uname = _clean_nick(body.get("uname"))
            msg_type = _as_int(body.get("msg_type"), 0)
            room = _as_int(body.get("room_id") or body.get("trigger_time"), 0)
            uid = str(body.get("uid") or "")
        # 别人直播间的事件偶尔会串进来，房间号对不上就丢
        if room and self._room_id and room != self._room_id:
            return
        if not uname:
            return
        if msg_type == 1:
            await self.emit(
                LiveEvent(
                    kind=ev.MEMBER,
                    user=uname,
                    user_id=uid,
                    source=self.name,
                    raw={"text": f"{uname} 进入直播间", "platform": self.name, "cmd": name},
                )
            )
        elif msg_type in (2, 3):
            action = "follow" if msg_type == 2 else "share"
            text = "关注了主播" if msg_type == 2 else "分享了直播间"
            await self.emit(
                LiveEvent(
                    kind=ev.SOCIAL,
                    user=uname,
                    user_id=uid,
                    content=action,
                    source=self.name,
                    raw={"action": action, "text": f"{uname} {text}", "platform": self.name, "cmd": name},
                )
            )

    async def _on_like(self, data: dict[str, Any]) -> None:
        body = self._body(data)
        uname = _clean_nick(body.get("uname"))
        count = max(_as_int(body.get("like_count"), 1), 1)
        if not uname:
            return
        await self.emit(
            LiveEvent(
                kind=ev.LIKE,
                user=uname,
                user_id=str(body.get("uid") or ""),
                source=self.name,
                like_count=count,
                raw={"count": count, "total": count, "platform": self.name, "cmd": "LIKE_INFO_V3_CLICK"},
            )
        )

    async def _gift_tick(self, body: dict[str, Any], cmd: str) -> None:
        """礼物按「人 + 礼物」聚合连击，静默 1.5 秒后结算成一条事件。"""
        if not body:
            return
        uid = str(body.get("uid") or body.get("sender_uin") or "")
        nick = _clean_nick(body.get("uname"))
        item = str(body.get("giftName") or body.get("gift_name") or "礼物")
        gid = str(body.get("giftId") or body.get("gift_id") or item)
        num = max(_as_int(body.get("num"), 1), 1)
        combo_num = _as_int(body.get("combo_num") or body.get("batch_combo_num"), 0)
        count = max(num, combo_num)
        combo = bool(body.get("combo_send")) or bool(body.get("batch_combo_id")) or combo_num > 1
        # price 是「金瓜子/个」，1000 金瓜子 = 1 元
        price = _as_float(body.get("price"), 0.0)
        key = f"{uid}|{gid}"
        ent = self._agg.get(key)
        if ent is None:
            ent = {"user": nick, "item": item, "count": count, "price": price, "ts": time.time()}
            self._agg[key] = ent
        else:
            ent["count"] = max(_as_int(ent.get("count"), 1), count)
            ent["user"] = nick or str(ent.get("user") or "")
            ent["item"] = item or str(ent.get("item") or "")
            if price > 0:
                ent["price"] = price
            ent["ts"] = time.time()
        if not combo:
            await self._flush_key(key)

    async def _flush_key(self, key: str) -> None:
        ent = self._agg.pop(key, None)
        if not ent:
            return
        count = max(_as_int(ent.get("count"), 1), 1)
        price = _as_float(ent.get("price"), 0.0)
        self._gift_v1_at = time.time()
        await self.emit(
            LiveEvent(
                kind=ev.GIFT,
                user=str(ent.get("user") or "观众"),
                gift_name=str(ent.get("item") or "礼物"),
                gift_count=count,
                source=self.name,
                raw={
                    "name": str(ent.get("item") or "礼物"),
                    "count": count,
                    "total": count,
                    "price": round(price * count / 1000.0, 1),
                    "platform": self.name,
                },
            )
        )

    async def _flush_expired(self) -> None:
        if not self._agg:
            return
        now = time.time()
        expired = [k for k, v in self._agg.items() if now - _as_float(v.get("ts"), now) >= COMBO_WAIT_SECONDS]
        for key in expired:
            await self._flush_key(key)

    async def _on_gift_v2(self, data: dict[str, Any]) -> None:
        """新版礼物只有昵称，没有金额；老协议在推的房间里会在 5 秒内也发 SEND_GIFT，避免重复记账。"""
        body = self._body(data)
        if time.time() - self._gift_v1_at < 5.0:
            return
        nick = parse_gift_v2(body.get("pb"))
        if not nick:
            return
        await self._emit_once(
            LiveEvent(
                kind=ev.GIFT,
                user=nick,
                gift_name="礼物",
                gift_count=1,
                source=self.name,
                raw={"count": 1, "total": 1, "platform": self.name},
            )
        )

    async def _on_guard(self, data: dict[str, Any]) -> None:
        body = self._body(data)
        nick = _clean_nick(body.get("uname"))
        level = _as_int(body.get("guard_level"), 0)
        item = GUARD_NAMES.get(level) or str(body.get("gift_name") or "大航海")
        num = max(_as_int(body.get("num"), 1), 1)
        if not nick:
            return
        await self._emit_once(
            LiveEvent(
                kind=ev.FANSCLUB,
                user=nick,
                user_id=str(body.get("uid") or ""),
                content=f"开通了{item}",
                gift_name=item,
                gift_count=num,
                source=self.name,
                raw={
                    "text": f"{nick} 开通了{item}",
                    "guard_level": level,
                    "num": num,
                    "platform": self.name,
                },
            )
        )

    async def _on_toast(self, data: dict[str, Any]) -> None:
        """上舰提示：和 GUARD_BUY 是同一件事的两个命令，靠指纹去重。"""
        body = self._body(data)
        nick = _clean_nick(body.get("username") or body.get("uname"))
        unit = str(body.get("unit") or body.get("role_name") or "").strip()
        if not nick or not unit:
            return
        num = max(_as_int(body.get("num"), 1), 1)
        await self._emit_once(
            LiveEvent(
                kind=ev.FANSCLUB,
                user=nick,
                user_id=str(body.get("uid") or ""),
                content=f"开通了{unit}",
                gift_name=unit,
                gift_count=num,
                source=self.name,
                raw={"text": f"{nick} 开通了{unit}", "num": num, "platform": self.name},
            )
        )

    async def _on_super_chat(self, data: dict[str, Any]) -> None:
        body = self._body(data)
        user_info = body.get("user_info") or {}
        nick = _clean_nick(user_info.get("uname") if isinstance(user_info, dict) else "")
        message = str(body.get("message") or "").strip()
        price = _as_float(body.get("price"), 0.0)
        if not nick:
            return
        await self.emit(
            LiveEvent(
                kind=ev.GIFT,
                user=nick,
                user_id=str(body.get("uid") or ""),
                content=message,
                gift_name="醒目留言",
                gift_count=1,
                source=self.name,
                raw={
                    "name": "醒目留言",
                    "count": 1,
                    "total": 1,
                    "price": round(price, 1),
                    "text": message,
                    "platform": self.name,
                },
            )
        )

    # ── 去重 / 记账 ──
    def _note_unknown(self, cmd: str) -> None:
        first = cmd not in self._unknown
        if first and len(self._unknown) >= 40:
            return
        self._unknown[cmd] = self._unknown.get(cmd, 0) + 1
        if first:
            logger.debug("B站弹幕暂未映射的命令：{}", cmd)

    async def _emit_once(self, event: LiveEvent) -> None:
        """同一条事件（GUARD_BUY / USER_TOAST_MSG 这类双通道命令）4 秒内只发一次。"""
        key = (event.kind, event.user, event.gift_name, event.gift_count)
        now = time.time()
        last = self._seen.get(key, 0.0)
        if now - last < DEDUPE_SECONDS:
            return
        self._seen[key] = now
        if len(self._seen) > 500:
            for old in [k for k, ts in self._seen.items() if now - ts > DEDUPE_SECONDS]:
                self._seen.pop(old, None)
        await self.emit(event)

    def status(self) -> dict[str, Any]:
        st = super().status()
        st.update(
            {
                "engine": "protocol",
                "room": self._room_id,
                "online": self._online,
                "live": self._live,
                "auth": self._auth_ok,
                "frames": self._frames,
                "messages": self._messages,
                "restarts": self._restarts,
                "combos": len(self._agg),
                "note": self._note(),
                "unknown": dict(sorted(self._unknown.items(), key=lambda kv: -kv[1])[:8]),
            }
        )
        return st

    def _note(self) -> str:
        """给界面的一句话说明：没连上时显示在「状态」那一行（不是错误）。"""
        if not self._running:
            return ""
        if self._connected and self._auth_ok:
            return ""
        if self._offline:
            return "直播间未开播，等待开播中（每分钟自动探活）"
        return ""
