# -*- coding: UTF-8 -*-
"""LiveTalking 的 HTTP 客户端（只管说话这一侧，不管画面）。

LiveTalking 是**独立进程**（自己的 python 环境 + GPU 模型，默认 127.0.0.1:8010），
本项目不打包它、也不替它启动。这里只调它几个接口：

- `GET  /health` 查服务是否在线（2026-12 起 LiveTalking 去掉了 Web 首页）；
- `POST /humanaudio`（multipart：sessionid + file）把一段 wav 塞给它对口型；
- `POST /interrupt_talk` 打断当前这段话（主播点「停止当前声音」/ 清空队列时用）；
- `POST /is_speaking` 查它现在是否还在说（播报队列靠它判「这条念完了」）；
- `POST /offer` / `POST /close` 建/释放 WebRTC 会话；
- `GET/POST/DELETE /api/avatar...` 形象库与克隆任务；
- `POST /record` 仅为旧版兼容：当前 LiveTalking 返回 501，客户端应走本地录制。

它回的 JSON 统一是 `{"code": 0, "msg": "ok", "data": ...}`，code 非 0 且 msg
多是 "session not found"（会话只在 WebRTC 连上时才存在）。
"""
from __future__ import annotations

import asyncio
import logging
import ipaddress
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from src.utils.avatar.base import AvatarError

logger = logging.getLogger(__name__)

# Windows 上连本机未监听的端口要约 2.1 秒才回 WSAECONNREFUSED（重试 SYN 后）；
# 设成 2.0 会让本该报「连接被拒绝（服务没起）」的情况先触发 ConnectTimeout，
# 被误报成「连接超时」（2026-12-24 现场：8011 没起，日志却全是「连接超时」）。
# 抬到 3.0：仍能快速报错，又能拿到准确的 refused 归因。
CONNECT_TIMEOUT = 3.0
# 多 worker 热备（第三步）：一个 worker 首次连不上先冷却 5 秒，连续失败指数退避到 30 秒；
# 冷却中的地址不再优先尝试，主用恢复后 /offer 成功会自动切回去。
WORKER_COOLDOWN = 5.0
MAX_WORKER_COOLDOWN = 30.0

# 形象管理（数字人克隆）那几条接口：列表 / 任务 / 删除都是秒回，创建要传整段视频。
# 生成本身是 LiveTalking 的异步任务，这里只等「上传 + 建任务」这一下。
AVATAR_TIMEOUT = 20.0
AVATAR_CREATE_TIMEOUT = 600.0
AVATAR_UNSUPPORTED = (
    "这个 LiveTalking 版本没有形象管理接口（{path} 返回 404）：数字人克隆要用带 Avatar 生成 "
    "API 的版本（2026-05 之后，见它自己的 docs/avatar_api.md）。先升级 LiveTalking 服务端，"
    "或者在界面里手填 avatar_id。"
)


# ── 复用的 HTTP 连接池 ──
# 2026-12 提速：以前每个请求都新建 httpx.AsyncClient（投音频 / 每 0.1 秒一次的
# /is_speaking 轮询都是），每次都要重新建 TCP 连接、用完拆掉。播报是热路径，
# 一句接一句地投，这些握手和建客户端的开销全落在开口延迟上。进程里共用一个
# 客户端（连接池按 host 复用），请求级的 timeout 照旧每调一次传。
_SHARED_HTTP: httpx.AsyncClient | None = None
_SHARED_HTTP_LOOP: asyncio.AbstractEventLoop | None = None


def _shared_http() -> httpx.AsyncClient:
    """拿进程级的 httpx 客户端（每个事件循环一份，不复用别的事件循环的池）。"""
    global _SHARED_HTTP, _SHARED_HTTP_LOOP
    loop = asyncio.get_running_loop()
    client = _SHARED_HTTP
    if client is None or client.is_closed or _SHARED_HTTP_LOOP is not loop:
        client = httpx.AsyncClient()
        _SHARED_HTTP = client
        _SHARED_HTTP_LOOP = loop
    return client


def _failure_hint(action: str, base: str, exc: BaseException) -> str:
    """把 httpx 的连接异常翻成主播能照着做的中文（别再让 traceback 冲进日志）。"""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        if isinstance(exc, httpx.ConnectTimeout):
            reason = "连接超时"
        else:
            reason = "连接被拒绝（服务没起或端口不对）"
        return (
            "连不上 LiveTalking（%s）：%s。先确认它已经启动、端口和这里的地址一致"
            "（改造版「直播数字人」默认 8011、原版 LiveTalking 默认 8010），"
            "再打开绿幕画面窗口。" % (base, reason)
        )
    if isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout)):
        return "LiveTalking 响应超时（%s）：它可能正在加载模型或忙，稍后再试。" % action
    return "LiveTalking %s 失败：%s" % (action, _short(exc) or exc.__class__.__name__)


def _is_local_target(base: str) -> bool:
    """LiveTalking 的地址是不是本机 / 局域网（决定要不要留公网 ICE 候选）。"""
    host = (urlsplit(str(base or "")).hostname or "").strip()
    if not host:
        return False
    if host in ("localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private)


def strip_public_ice_candidates(sdp: str) -> str:
    """去掉 answer 里 `typ srflx` / `typ relay` 的候选，只留 host。

    2026-12-12 现场：LiveTalking 的 config.yaml 配了 `stun: stun:stun.freeswitch.org`，
    于是它的 answer 里除 host 之外还带一条公网映射：
        a=candidate:... 192.168.110.6 54864 typ host
        a=candidate:... 110.52.202.211 11112 typ srflx
    浏览器（Chromium）的 ICE 会去试那条公网地址：同一个 NAT 回环一开始能通，几十秒后
    映射过期就断——表现正是「连上 10~25 秒后 ice=disconnected → failed」，而本机 / 局域网
    明明通着。同一台机器上的 aiortc 客户端固定走 host 那条，所以怎么测都稳，容易把人带偏。
    本机 / 局域网部署（我们所有默认部署）只可能用 host 候选，把公网那几条删掉即可；
    真·远程 LiveTalking（server_url 是公网地址）保持原样，那边确实要靠 srflx。
    """
    if not sdp:
        return sdp
    eol = "\r\n" if "\r\n" in sdp else "\n"
    kept: list[str] = []
    dropped = 0
    for line in sdp.splitlines():
        text = line.strip()
        if text.startswith("a=candidate:") and (" typ srflx" in text or " typ relay" in text):
            dropped += 1
            continue
        kept.append(line)
    if dropped:
        logger.info("已从 LiveTalking 的 answer 里去掉 %d 条公网 ICE 候选（本机 / 局域网用不上）", dropped)
    out = eol.join(kept)
    if sdp.endswith(("\r\n", "\n")):
        out += eol
    return out


# 老名字：视图层 / 播报链路一直 import 它，统一成 AvatarError（数字人各服务商共用）
DigitalHumanError = AvatarError


class LiveTalking:
    """LiveTalking 的薄封装：一个实例对一份配置，读配置走 `self.conf`。

    配置来源是 `cfg.digital_human.services["live_talking"]`（server_url / avatar_id）。
    `service` 可以显式传入（探测别家服务商时用），默认取当前激活的那家。
    """

    def __init__(self, cfg: Any, service: Any = None) -> None:
        self.cfg = cfg
        self._service = service
        # 会话 id 由绿幕窗口 WebRTC 连上后回报（没有会话就没法投音频，LiveTalking 会回
        # session not found）；跟着进程走，不落盘——重启后窗口重连会再报一次。
        self.session = ""
        # 多 worker 热备（第三步）：server_url 里可以用逗号 / 换行 / 空白分隔多个地址，
        # 第一个是主用，其余是备用。每个地址单独记健康度；主用连不上时 /offer 自动
        # 换下一个地址，建好的会话钉在「建它的那个 worker」上（音频不能跨 worker 投）。
        self._active = ""
        self._session_base = ""
        self._worker_fail: dict[str, int] = {}
        self._worker_down_until: dict[str, float] = {}
        self._worker_last_error: dict[str, str] = {}
        # 第四步：跨主机 worker 注册中心（可选）。挂了以后 urls 会把注册中心里
        # 符合当前服务商 / 形象的数字人 worker 一起并进候选地址池，同样走故障切换。
        self.registry = None
        self._provider_key = ""
        self._registry_attached = False

    def attach_registry(self, registry: Any, provider: str = "") -> None:
        """接上全局 worker 注册中心；provider 为空时按当前服务商配置推断。"""
        self.registry = registry
        self._provider_key = str(provider or "").strip()
        self._registry_attached = True

    def _registry_urls(self) -> list[str]:
        registry = self.registry
        if registry is None or not hasattr(registry, "urls"):
            return []
        provider = self._provider_key
        if not provider:
            dh = self.dh
            provider = str(getattr(dh, "provider", "") or "").strip() if dh is not None else ""
        req: dict[str, Any] = {}
        if provider:
            req["provider"] = provider
        avatar = self.avatar_id
        if avatar:
            req["avatar"] = avatar
        try:
            urls = registry.urls("digital_human", req or None)
        except Exception:  # noqa: BLE001 - 注册中心异常不能拖垮本机地址
            return []
        out: list[str] = []
        for raw in urls or []:
            url = str(raw or "").strip().rstrip("/")
            if url and url not in out:
                out.append(url)
        return out

    # ── 配置 ──
    @property
    def dh(self) -> Any:
        """digital_human 整段（超时、录制目录这类跨服务商的开关还在这里）。"""
        return getattr(self.cfg, "digital_human", None)

    @property
    def conf(self) -> Any:
        if self._service is not None:
            # 也可能是 lambda（DigitalHuman 缓存的客户端就是这么传的）：
            # 每次读现取一份配置，界面改完地址 / 形象不用重启客户端。
            if callable(self._service):
                try:
                    return self._service()
                except Exception:  # noqa: BLE001 - 配置半截也不要让播报链路炸
                    return self.dh
            return self._service
        getter = getattr(self.dh, "active_service", None)
        if callable(getter):
            try:
                return getter()
            except Exception:  # noqa: BLE001 - 配置半截也不要让播报链路炸
                pass
        return self.dh

    @property
    def urls(self) -> list[str]:
        """配置里的 worker 地址列表（去重、保序）；单地址时就是一个元素。"""
        raw = str(getattr(self.conf, "server_url", "") or "")
        out: list[str] = []
        for part in re.split(r"[,，;；\s]+", raw):
            url = part.strip().rstrip("/")
            if url and url not in out:
                out.append(url)
        for url in self._registry_urls():
            if url not in out:
                out.append(url)
        return out

    def _healthy(self, url: str, now: float | None = None) -> bool:
        stamp = time.time() if now is None else float(now)
        return self._worker_down_until.get(url, 0.0) <= stamp

    def _first_healthy(self, exclude: tuple[str, ...] | set[str] = (), prefer: str = "") -> str:
        urls = self.urls
        now = time.time()
        order: list[str] = []
        for cand in (prefer, self._active, self._session_base):
            if cand and cand in urls and cand not in order:
                order.append(cand)
        order.extend(url for url in urls if url not in order)
        for url in order:
            if url in exclude:
                continue
            if self._healthy(url, now):
                return url
        return ""

    def _mark_worker_down(self, url: str, reason: str = "") -> None:
        """某个 worker 连不上 / 5xx / 会话已满：冷却一段时间并自动切到下一个健康地址。"""
        if not url:
            return
        count = int(self._worker_fail.get(url, 0)) + 1
        self._worker_fail[url] = count
        cooldown = min(MAX_WORKER_COOLDOWN, WORKER_COOLDOWN * (2 ** (count - 1)))
        self._worker_down_until[url] = time.time() + cooldown
        self._worker_last_error[url] = str(reason or "")[:200]
        if url == self._active or not self._active:
            self._active = self._first_healthy(exclude={url}) or url
        logger.warning("数字人 worker %s 暂时不可用（%.0f 秒后重试）：%s；当前切到 %s",
                       url, cooldown, reason or "连接失败", self._active or "（无可用）")

    def _mark_worker_ok(self, url: str) -> None:
        if not url:
            return
        self._worker_fail.pop(url, None)
        self._worker_down_until.pop(url, None)
        self._worker_last_error.pop(url, None)
        if url == self._active:
            return
        if not self._active or self._active not in self.urls or not self._healthy(self._active):
            self._active = url

    def workers(self) -> list[dict[str, Any]]:
        """多 worker 健康视图（给界面 / 日志看）：谁是当前、谁在冷却、失败过几次。"""
        now = time.time()
        urls = self.urls
        return [{
            "url": url,
            "active": bool(url == self._active),
            "session": bool(self.session and url == self._session_base),
            "healthy": self._healthy(url, now),
            "failures": int(self._worker_fail.get(url, 0)),
            "downUntil": round(max(0.0, self._worker_down_until.get(url, 0.0) - now), 1),
            "lastError": self._worker_last_error.get(url, ""),
        } for url in urls]

    @property
    def base(self) -> str:
        urls = self.urls
        if not urls:
            return ""
        now = time.time()
        # 有会话且它所在的 worker 还健康：音频必须回投给建这条会话的 worker。
        if self.session and self._session_base and self._session_base in urls \
                and self._healthy(self._session_base, now):
            return self._session_base
        return (self._first_healthy() or self._active or urls[0]).rstrip("/")

    @property
    def avatar_id(self) -> str:
        """配置里填的形象（LiveTalking 的 data/avatars 下的目录名，如 musetalk_avatar1）。

        留空表示「用它启动时的 --avatar_id」——不是每家的启动脚本都由我们控制。
        """
        return str(getattr(self.conf, "avatar_id", "") or "").strip()

    def _timeout(self, read: float | None = None) -> httpx.Timeout:
        total = float(read if read is not None else getattr(self.dh, "timeout", 5.0) or 5.0)
        return httpx.Timeout(max(1.0, total), connect=CONNECT_TIMEOUT)

    def _check(self, resp: httpx.Response, action: str) -> dict[str, Any]:
        """LiveTalking 用 200 + code 表达错误，所以看 code 而不是状态码。

        4xx 是「这一次请求本身不成立」（avatar 名字不对、SDP 不合法…）：它回
        HTTP 400 + `{"code": -1, "msg": "..."}`，msg 是写好给主播看的中文
        （它的 utils/avatar_paths.py 里 check_avatar 直接列出「可用的 avatar」）。
        以前这里只贴 "HTTP 400 {原始 body}"，界面上等于没有原因。
        """
        if resp.status_code >= 400:
            detail = ""
            try:
                body = resp.json()
            except ValueError:
                body = None
            if isinstance(body, dict):
                detail = str(body.get("msg") or body.get("error") or "").strip()
            raise DigitalHumanError("LiveTalking %s 失败（HTTP %s）：%s"
                                    % (action, resp.status_code, detail or _snippet(resp.text)))
        try:
            body = resp.json()
        except ValueError:
            raise DigitalHumanError("LiveTalking %s 失败：返回的不是 JSON（%s）"
                                    % (action, _snippet(resp.text)))
        if not isinstance(body, dict):
            raise DigitalHumanError("LiveTalking %s 失败：返回格式不对" % action)
        code = body.get("code", 0)
        if code not in (0, None):
            msg = str(body.get("msg") or "").strip() or "未知错误"
            if "session not found" in msg.lower():
                raise DigitalHumanError(
                    "LiveTalking 那边没有这个会话：先打开绿幕画面窗口（它一连上就会报会话 id）")
            if "maximum session limit" in msg.lower():
                raise DigitalHumanError(
                    "LiveTalking 会话已满（最多 5 个）：先关掉多余的预览/绿幕窗口，或重启 LiveTalking 后重试")
            raise DigitalHumanError("LiveTalking %s 失败：%s" % (action, msg))
        return body

    def _request_base(self) -> str:
        """这一次 HTTP 请求该发给哪个 worker。

        会话在这台机器上建的就钉住那台（音频不能投给别的 worker）；那台在冷却就临时
        切到健康的备用地址——后续会由「session not found」把死会话清掉并重连。
        """
        urls = self.urls
        if not urls:
            return ""
        now = time.time()
        if self.session and self._session_base and self._session_base in urls \
                and self._healthy(self._session_base, now):
            return self._session_base
        return self._first_healthy() or self._active or urls[0]

    async def _request(self, action: str, method: str, path: str, *, timeout: float,
                       **kwargs: Any) -> httpx.Response:
        """发一次请求；连不上/超时统一转成 DigitalHumanError（带处置建议）。

        以前只有 speaking() 包了异常，speak / interrupt / record / **offer** 都是裸的
        httpx 调用——LiveTalking 没起来时 /api/digital-human/offer 直接抛 ConnectTimeout，
        被全局处理器打成一屏 traceback（绿幕窗口每 3 秒重试一次，日志瞬间刷爆）。
        """
        url = self._request_base()
        try:
            resp = await _shared_http().request(
                method, url + path, timeout=self._timeout(timeout), **kwargs)
        except httpx.HTTPError as exc:
            self._mark_worker_down(url, str(exc))
            err = DigitalHumanError(_failure_hint(action, url or "（未配置地址）", exc))
            setattr(err, "worker_down", True)
            raise err from exc
        if resp.status_code >= 500:
            # 5xx 多半是这个 worker 自身出问题（模型崩了 / 进程半死）：标冷却，让调用方切备用。
            self._mark_worker_down(url, "HTTP %s" % resp.status_code)
            err = DigitalHumanError("LiveTalking %s 失败（HTTP %s）：%s"
                                    % (action, resp.status_code, _snippet(resp.text)))
            setattr(err, "worker_down", True)
            raise err
        self._mark_worker_ok(url)
        return resp

    # ── 探测 ──
    async def ping(self, deep: bool = False) -> dict[str, Any]:
        """服务在不在线：GET /health（新版 API 健康检查），再兼容旧版 Web 首页。

        2026-12：LiveTalking 已去掉 Web 界面，/ 和 /index.html 都会 404；新版提供
        GET /health。为了兼容还没升级的服务端，顺序是 /health → /index.html → /。

        deep=True（点「检测」时）会再探一次 **POST /offer**——这才是绿幕窗口真正
        建立 WebRTC 会话的地址。健康检查 200 不代表 /offer 能用。
        """
        urls = self.urls
        if not urls:
            return {"online": False, "error": "还没填 LiveTalking 的服务地址"}
        last = 0
        first_error = ""
        client = _shared_http()
        # 按「当前活跃 → 其它健康 → 冷却中」的顺序探；主用挂了自动报备用的在线状态。
        order = ([self._active] if self._active in urls else []) + [u for u in urls if u != self._active]
        for url in order:
            try:
                for path in ("/health", "/index.html", "/"):
                    resp = await client.get(url + path, timeout=self._timeout(2.0))
                    last = resp.status_code
                    if resp.status_code < 400:
                        self._mark_worker_ok(url)
                        if not deep:
                            return {"online": True, "error": "", "base": url, "workers": self.workers()}
                        probed = await self._probe_offer(client, url)
                        if probed.get("online"):
                            return {**probed, "base": url, "workers": self.workers()}
                        first_error = first_error or str(probed.get("error") or "")
                        break
            except Exception as exc:  # noqa: BLE001
                self._mark_worker_down(url, str(exc))
                first_error = first_error or ("连不上 %s：%s" % (url, _short(exc)))
        if first_error:
            return {"online": False, "error": first_error, "workers": self.workers()}
        return {"online": False,
                "error": "服务有回应，但健康检查 /health、首页 /index.html 和 / 都返回 %s；确认服务地址" % last,
                "workers": self.workers()}

    async def _probe_offer(self, client: httpx.AsyncClient, base: str = "") -> dict[str, Any]:
        """首页能开后再确认 /offer 路由：空 body 只用来探活，不创建会话。"""
        target = (base or self.base).rstrip("/")
        try:
            resp = await client.post(target + "/offer", json={}, timeout=self._timeout(2.0))
        except Exception as exc:  # noqa: BLE001
            return {"online": False, "error": "首页能打开，但 /offer 连不上：%s" % _short(exc)}
        code = resp.status_code
        if code == 404:
            return {"online": False, "error": "首页能打开，但没有 /offer 接口；确认连的是 LiveTalking 后端而不是静态页"}
        # 空 body 不是合法 SDP，LiveTalking 可能回 500；这只能说明路由存在，
        # 不能据此判定服务坏了（真正的检测要用绿幕窗口的完整 offer）。
        return {"online": True, "error": ""}

    # ── 说话 ──
    async def speak(self, audio: bytes, filename: str = "voice.wav") -> None:
        """把整段 wav 交给它（它内部重采样、按 20ms 切帧入队），返回即「已收到」。"""
        if not audio:
            raise DigitalHumanError("要发给数字人的音频是空的")
        if not self.session:
            raise DigitalHumanError("数字人窗口还没连上：先在「数字人」页或顶栏点「视频播报」打开画面窗口")
        resp = await self._request(
            "投递音频", "POST", "/humanaudio", timeout=30.0,
            data={"sessionid": self.session},
            files={"file": (filename or "voice.wav", audio, "audio/wav")},
        )
        self._check(resp, "投递音频")

    async def interrupt(self) -> None:
        """打断当前这段（没有会话时静默返回：没什么可打断的）。"""
        if not self.session:
            return
        resp = await self._request("打断", "POST", "/interrupt_talk", timeout=5.0,
                                   json={"sessionid": self.session})
        self._check(resp, "打断")

    async def speaking(self, session: str = "") -> bool | None:
        """它现在还在不在说；会话/服务异常时返回 None（调用方自己决定怎么兜）。

        session 可以显式传「这一句投递时用的会话」：播报途中绿幕窗口重连会换新的
        self.session，拿新会话去问当然永远是「没在说」，队列就会提前放下一句。"""
        sid = str(session or self.session or "").strip()
        if not sid:
            return None
        resp = await self._request("查询是否在说话", "POST", "/is_speaking", timeout=5.0,
                                   json={"sessionid": sid})
        body = self._check(resp, "查询是否在说话")
        data = body.get("data")
        if isinstance(data, bool):
            return data
        return None

    # ── 录制（预合成用） ──
    async def record(self, action: str, session: str = "") -> None:
        """action = "start_record" | "end_record"（旧版兼容）。

        当前 LiveTalking 已移除服务端录制，会返回 501；调用方（DigitalHuman）会
        捕获并退回本地录制，不应让预合成/播报队列因此失败。

        session 同样可以显式指定：录像是按会话 id 落盘的，中途换会话再停录/取片就会
        拿到别人那一段（2026-12 用户：「缓存存的不是队列里那句回复的视频」）。"""
        sid = str(session or self.session or "").strip()
        if not sid:
            raise DigitalHumanError("数字人窗口还没连上：预合成要靠它录，先打开窗口")
        resp = await self._request("录制", "POST", "/record", timeout=30.0,
                                   json={"sessionid": sid, "type": action})
        self._check(resp, "录制")

    async def fetch_record(self, dest: Path | str, session: str = "",
                           *, timeout: float = 90.0, tries: int = 4) -> Path | None:
        """把刚录好的 mp4 拉到 dest 下，返回落地的文件；没录出来返回 None。

        2026-12 用户现场：LiveTalking 的 app.py 里**没有** `--record_path` 这个参数
        （录像固定写在它自己的 data/record，再用 `GET /record/<会话id>` 取回来），
        所以「让主播把 --record_path 指到我们的缓存目录」这条路根本走不通。改成直接
        问它要文件：不依赖两台机器是不是同一块盘，也不用再教主播改启动参数。
        """
        sid = str(session or self.session or "").strip()
        if not sid or not self.base:
            return None
        if not isinstance(dest, Path):
            dest = Path(dest)
        url = self.base + "/record/" + quote(sid, safe="")
        last = ""
        for attempt in range(max(1, tries)):
            try:
                resp = await _shared_http().get(url, timeout=self._timeout(timeout))
            except httpx.HTTPError as exc:
                raise DigitalHumanError(_failure_hint("取录像", self.base, exc)) from exc
            if resp.status_code == 404:
                # 录像还在 ffmpeg 收尾：过一会儿再问一次
                last = "它那边还没有这次会话的录像（%s）" % sid
                await asyncio.sleep(0.25 + 0.25 * attempt)
                continue
            if resp.status_code >= 400:
                raise DigitalHumanError("LiveTalking 取录像失败：HTTP %s %s"
                                        % (resp.status_code, _snippet(resp.text)))
            body = resp.content
            if not body or len(body) < 2048:
                last = "拉回来的录像只有 %d 字节" % len(body or b"")
                await asyncio.sleep(0.25 + 0.25 * attempt)
                continue
            try:
                dest.mkdir(parents=True, exist_ok=True)
                temp = dest / (sid + ".part.mp4")
                target = dest / (sid + ".mp4")
                temp.write_bytes(body)
                temp.replace(target)
            except OSError as exc:
                raise DigitalHumanError("录像存不下来（%s）：%s" % (dest, _short(exc)))
            return target
        logger.debug("LiveTalking 没给录像：{}", last or "未知原因")
        return None

    # ── 形象管理 / 数字人克隆（2026-12 起 LiveTalking 带 Avatar 生成 API） ──
    # 接口文档是它仓库里的 docs/avatar_api.md：POST /api/avatar 传一段正脸底片视频，
    # 后台排队生成 data/avatars/<avatar_id>；GET /api/avatar 列形象、GET /api/avatar/task/<id>
    # 查进度、DELETE 删形象、GET .../thumbnail 取缩略图。老版本没有这几条路由（404），
    # 所以每个方法都单独翻译一次「升级 LiveTalking」的提示，别让界面只看到 HTTP 404。
    async def avatars(self) -> list[dict[str, Any]]:
        """列 LiveTalking 上的全部数字人形象（已建好的 + 正在生成的）。"""
        resp = await self._request("读取数字人形象", "GET", "/api/avatar",
                                   timeout=AVATAR_TIMEOUT)
        self._avatar_supported("/api/avatar", resp)
        body = self._check(resp, "读取数字人形象")
        data = body.get("data")
        rows = data.get("avatars") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        out: list[dict[str, Any]] = []
        for raw in rows:
            row = _avatar_row(raw)
            if row:
                out.append(row)
        return out

    async def avatar_tasks(self) -> list[dict[str, Any]]:
        """列形象生成任务（按开始时间倒序，界面拿它补进度 / 失败原因）。"""
        resp = await self._request("读取形象生成任务", "GET", "/api/avatar/tasks",
                                   timeout=AVATAR_TIMEOUT)
        self._avatar_supported("/api/avatar/tasks", resp)
        body = self._check(resp, "读取形象生成任务")
        data = body.get("data")
        rows = data.get("tasks") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        return [row for row in (_task_row(item) for item in rows) if row]

    async def avatar_task(self, task_id: str) -> dict[str, Any]:
        """查一条生成任务的进度（status: pending → running → completed / failed）。"""
        tid = str(task_id or "").strip()
        if not tid:
            raise DigitalHumanError("要查的形象生成任务 id 是空的")
        resp = await self._request("查询形象生成进度", "GET",
                                   "/api/avatar/task/" + quote(tid, safe=""),
                                   timeout=AVATAR_TIMEOUT)
        self._avatar_supported("/api/avatar/task", resp)
        body = self._check(resp, "查询形象生成进度")
        data = body.get("data")
        row = _task_row(data if isinstance(data, dict) else {})
        if not row:
            raise DigitalHumanError("LiveTalking 没有回这条任务的详情：%s" % tid)
        return row

    async def avatar_create(self, video: Any, filename: str, *, avatar_id: str,
                            name: str = "", description: str = "", model: str = "",
                            params: dict[str, Any] | None = None,
                            mime: str = "video/mp4") -> dict[str, Any]:
        """上传一段形象视频 → 让 LiveTalking 建一个数字人形象（异步生成，回 task_id）。

        video 可以是 bytes 或文件对象（视图层用 SpooledTemporaryFile 边收边写，不把整段视频
        读进内存再复制一份）。multipart 字段名按官方文档：video_file / avatar_id / model，
        其余生成参数（img_size、bbox_shift…）原样带上；空值不发，让服务端用自己的默认值。
        """
        aid = str(avatar_id or "").strip()
        if not aid:
            raise DigitalHumanError("形象 id 不能为空")
        data: dict[str, Any] = {"avatar_id": aid}
        if model:
            data["model"] = str(model).strip()
        if name:
            data["name"] = str(name).strip()
        if description:
            data["description"] = str(description).strip()
        for key, value in (params or {}).items():
            text = str(value if value is not None else "").strip()
            if text:
                data[str(key)] = text
        files = {"video_file": (str(filename or "avatar.mp4"), video, mime)}
        resp = await self._request("创建数字人形象", "POST", "/api/avatar",
                                   timeout=AVATAR_CREATE_TIMEOUT, data=data, files=files)
        self._avatar_supported("/api/avatar", resp)
        body = self._check(resp, "创建数字人形象")
        payload = body.get("data") if isinstance(body.get("data"), dict) else {}
        return {
            "avatar_id": str(payload.get("avatar_id") or aid).strip(),
            "task_id": str(payload.get("task_id") or "").strip(),
        }

    async def avatar_delete(self, avatar_id: str) -> bool:
        """删掉一个形象（数据库记录 + data/avatars/<id> 目录，不可恢复）。"""
        aid = str(avatar_id or "").strip()
        if not aid:
            raise DigitalHumanError("要删除的形象 id 是空的")
        resp = await self._request("删除数字人形象", "DELETE",
                                   "/api/avatar/" + quote(aid, safe=""),
                                   timeout=AVATAR_TIMEOUT)
        self._avatar_supported("/api/avatar", resp)
        self._check(resp, "删除数字人形象")
        return True

    async def avatar_thumbnail(self, avatar_id: str) -> tuple[bytes, str]:
        """取形象缩略图（优先 thumbnail.jpg，没有就用首帧）；没有图回空字节。

        这条也走 _request()：连不上 / 超时要和别的出站调用一样翻成中文，不能让 httpx 异常
        穿透到缩略图代理（界面里每个形象都会发一次 <img>，日志会瞬间刷屏）。
        """
        aid = str(avatar_id or "").strip()
        if not aid or not self.base:
            return b"", ""
        resp = await self._request("取形象缩略图", "GET",
                                   "/api/avatar/" + quote(aid, safe="") + "/thumbnail",
                                   timeout=AVATAR_TIMEOUT)
        if resp.status_code >= 400:
            return b"", ""
        ctype = str(resp.headers.get("content-type") or "").split(";")[0].strip()
        body = resp.content or b""
        if not body or "json" in ctype:
            return b"", ""
        return body, (ctype or "image/jpeg")

    def _avatar_supported(self, path: str, resp: httpx.Response) -> None:
        """404 = 这个 LiveTalking 版本还没有形象管理接口：翻成「怎么升级」。"""
        if resp.status_code == 404:
            raise DigitalHumanError(AVATAR_UNSUPPORTED.format(path=path))

    # ── WebRTC 信令转发 ──
    async def offer(self, payload: Any) -> dict[str, Any]:
        """把绿幕窗口的 SDP 转给 LiveTalking，回来的 answer 里带 sessionid。

        浏览器直连 8010 会被 CORS 拦（我们跑在 18765 上），所以信令走本机后端转发；
        媒体流本身是 P2P 的，不过我们这一层。会话 id 顺手记下来给播报用。

        **形象就是在这里定死的**：LiveTalking 只在 /offer 里读请求体的 `avatar`
        （字段名不是 avatar_id），读不到才退回它启动时的 `--avatar_id`。以前我们一个
        字段都不发，所以界面上把形象改成 xiaomei，出来的还是启动参数里那个人
        （2026-12 用户：「avatar_id 输入在请求中没起作用，一直用 musetalk_avatar1」）。
        """
        data = dict(payload) if isinstance(payload, dict) else payload
        preview = bool(isinstance(data, dict) and data.get("preview"))
        if isinstance(data, dict):
            data.pop("preview", None)
            # payload 自己带了形象（多通道 / 别家）就听它的，否则用配置里填的那个
            if not str(data.get("avatar") or "").strip() and self.avatar_id:
                data["avatar"] = self.avatar_id
        urls = self.urls
        if not urls:
            raise DigitalHumanError("还没填 LiveTalking 的服务地址")
        # 候选顺序：当前活跃 → 其它健康地址 → 冷却中的地址（全挂了也要挨个试一遍）。
        order: list[str] = []
        for cand in ([self._active] if self._active in urls else []) + urls:
            if cand not in order:
                order.append(cand)
        healthy = [u for u in order if self._healthy(u)]
        candidates = healthy + [u for u in order if u not in healthy]
        last_error = ""
        body: dict[str, Any] = {}
        chosen = ""
        for base in candidates:
            try:
                resp = await _shared_http().request(
                    "POST", base + "/offer", timeout=self._timeout(60.0), json=data)
            except httpx.HTTPError as exc:
                last_error = _failure_hint("建立会话", base, exc)
                self._mark_worker_down(base, str(exc))
                continue
            if resp.status_code >= 500:
                last_error = "LiveTalking 建立会话失败（HTTP %s）：%s" % (
                    resp.status_code, _snippet(resp.text))
                self._mark_worker_down(base, "HTTP %s" % resp.status_code)
                continue
            try:
                body = self._check(resp, "建立会话")
            except DigitalHumanError as exc:
                msg = str(exc)
                # 这个 worker 会话满了 / 连接类错误：换下一个 worker 再试。
                if "maximum session limit" in msg.lower() or "会话已满" in msg:
                    last_error = msg
                    self._mark_worker_down(base, "会话已满")
                    continue
                raise
            self._mark_worker_ok(base)
            chosen = base
            break
        if not chosen:
            raise DigitalHumanError(last_error or "LiveTalking 没有可用的 worker 地址")
        # 本机 / 局域网的 LiveTalking 会带公网 STUN 候选（见 strip_public_ice_candidates）：
        # 浏览器的 ICE 会去试那条、几十秒后断开，删掉它只留 host。
        if isinstance(body, dict) and body.get("sdp") and _is_local_target(chosen):
            body["sdp"] = strip_public_ice_candidates(str(body["sdp"]))
        sid = str(body.get("sessionid") or "").strip()
        if not sid:
            raise DigitalHumanError("LiveTalking 没回会话 id：%s" % _snippet(str(body)))
        self._active = chosen
        # 预览（数字人页右边那块 iframe）只是看画面：不能把播报用的会话 id 抢走，
        # 否则主播的播报音频会投到预览这条连接上（用户 2026-12）。
        if not preview:
            # 记住这条会话建在哪个 worker 上：后面投音频 / 查状态 / 释放都只能找它。
            self._session_base = chosen
            self.session = sid
        return body

    # ── 生命周期 ──
    def bind_session(self, session: str, base: str = "") -> None:
        """外部（MJPEG 流 / 手工上报）拿到会话 id 时，把会话钉到对应 worker 上。"""
        sid = str(session or "").strip()
        if not sid:
            return
        self.session = sid
        self._session_base = str(base or "").strip().rstrip("/") or self._request_base()

    async def release(self, session: str = "") -> bool:
        """让 LiveTalking 丢掉一条会话（关掉它的 pc + 放掉模型槽位），返回是否真的通知到了。

        为什么必须显式通知：浏览器关页面 / 刷新 / 点停止都只是本地 pc.close()，服务端的
        pc.connectionState 一直是 connected，它不会自己回收；占满 max_session 之后
        /offer 就只回 "Maximum session limit reached"（2026-12 用户现场）。本地池里删掉
        引用只是我们这边不再投音频，服务端那个槽位还占着。

        旧版 LiveTalking 没有 /close（404）：当成「已经没关系了」，不报错打断关闭流程；
        连不上也只在 debug 里记一句——退出/关窗口时不能再抛异常。
        """
        sid = str(session or self.session or "").strip()
        same = sid == str(self.session or "").strip()
        # 释放请求也要发给「建这条会话的那个 worker」；池里顺手清掉记账。
        target = self._session_base if (same and self._session_base) else self.base
        if same:
            # 先清本地：后面就算请求没发出去，也不会再拿这条死会话投音频
            self.session = ""
            self._session_base = ""
        if not sid or not target:
            return False
        try:
            resp = await _shared_http().post(
                target + "/close", json={"sessionid": sid}, timeout=self._timeout(3.0))
        except httpx.HTTPError as exc:
            logger.debug("通知 LiveTalking 释放会话 {} 失败（忽略）：{}", sid, _short(exc))
            return False
        if resp.status_code == 404:
            logger.debug("LiveTalking 没有 /close（{}），跳过释放 {}", target, sid)
            return False
        if resp.status_code >= 400:
            logger.debug("LiveTalking 释放会话 {} 回 HTTP {}", sid, resp.status_code)
            return False
        logger.debug("LiveTalking 已释放会话 {}", sid)
        return True

    def close(self) -> None:
        self.session = ""
        self._session_base = ""


def _avatar_row(raw: Any) -> dict[str, Any]:
    """把 LiveTalking 的形象行收敛成界面认识的那几个键（空 id 的行直接丢掉）。"""
    if not isinstance(raw, dict):
        return {}
    avatar_id = str(raw.get("avatar_id") or raw.get("id") or "").strip()
    if not avatar_id:
        return {}
    return {
        "avatar_id": avatar_id,
        "name": str(raw.get("name") or "").strip(),
        "description": str(raw.get("description") or "").strip(),
        "model_type": str(raw.get("model_type") or raw.get("model") or "").strip(),
        "status": str(raw.get("status") or "").strip().lower(),
        "thumbnail": str(raw.get("thumbnail") or "").strip(),
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
    }


def _task_row(raw: Any) -> dict[str, Any]:
    """把生成任务收敛成 {task_id, avatar_id, status, progress, error…}。"""
    if not isinstance(raw, dict):
        return {}
    task_id = str(raw.get("task_id") or raw.get("id") or "").strip()
    if not task_id:
        return {}
    try:
        progress = int(float(raw.get("progress") or 0))
    except (TypeError, ValueError):
        progress = 0
    return {
        "task_id": task_id,
        "avatar_id": str(raw.get("avatar_id") or "").strip(),
        "model_type": str(raw.get("model_type") or raw.get("model") or "").strip(),
        "status": str(raw.get("status") or "").strip().lower(),
        "progress": max(0, min(100, progress)),
        "error": str(raw.get("error_msg") or raw.get("error") or "").strip(),
        "start_time": raw.get("start_time"),
        "end_time": raw.get("end_time"),
        "duration": raw.get("duration"),
    }


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:160] if text else exc.__class__.__name__


def _snippet(text: str, limit: int = 120) -> str:
    flat = " ".join((text or "").split())
    return flat[:limit]
