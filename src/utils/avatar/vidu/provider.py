# -*- coding: UTF-8 -*-
"""Vidu 云端数字人（S2 组件版）：建会话 → 按实时节奏推 PCM → 等云端放完。

提取自 cyber-xiaoya-live-main（AGPL-3.0，作者天工开帧）：
- src/engine.py 第 258-355 行（建会话那一段：create_component → live.id → managed_rtc
  → 建 WS → conn_init，以及「建连失败必须自己关掉已开的连接」这个坑）
- src/vidu/client.py、src/vidu/signaling.py（HTTP / WS 两个客户端）
- src/tts/audio.py（wav → PCM 的转码与 20ms 切帧）
按本项目的「一个实例对一份配置」重写——参考实现是全局单例 + 全局 CONF，本项目会热
重载配置、还能同时挂多个数字人服务商。

与参考实现的差别（都是为了主播能看懂、播报队列不被卡住）：
- 只抛 AvatarError（中文），httpx / websockets 的原始异常不出这一层；
- 推流按 loop.time() 排「绝对时刻」，不是每帧 sleep(0.02)——长句下后者会越推越慢；
- 建会话那一路给 120 秒（云端起渲染实例要排队），探测走配置里的 timeout；
- 推流期间每帧都确认连接还在（比 0.5 秒一次更早发现断线，主播少等一整句）。
"""
from __future__ import annotations

import asyncio
import base64
import time
from typing import Any

from loguru import logger

from src.utils.avatar.base import AvatarError
from src.utils.avatar.vidu.audio import (
    BYTES_PER_SECOND,
    FRAME_BYTES,
    chunk_frames,
    pcm_seconds,
    wav_to_pcm,
)
from src.utils.avatar.vidu.client import ViduClient
from src.utils.avatar.vidu.signaling import ComponentSignaling

DEFAULT_SERVER = "https://api.vidu.cn"
DEFAULT_MODEL = "vidu-s2"
DEFAULT_TIMEOUT = 5.0
# 建会话：云端要起渲染实例、可能排队，配置里那个 5 秒的探测超时远远不够
CREATE_TIMEOUT = 120.0
# 一帧 = 20ms；节奏全按它算
FRAME_SECONDS = FRAME_BYTES / float(BYTES_PER_SECOND)
# 云端把最后一帧渲染完、再经 RTC 推到观看端，还要一点时间，不然会被打断在半句
TAIL_SECONDS = 0.4
# wait_done 分片睡的粒度：中途 close()/打断能马上醒
WAIT_SLICE_SECONDS = 0.2
# 单帧 WS 发送的上限：缓冲满 / 网络半断时 send 会一直挂着，播报就「发一会不动了」
SEND_TIMEOUT = 5.0
# 挂断（hangup + close）最多等多久：连接已经半死时不能把播报 / 退出卡在这里
HANGUP_TIMEOUT = 3.0
# 打断最多等多久：主播点了「停止」，界面不能干等——发不出去就按断线处理
INTERRUPT_TIMEOUT = 3.0
# 拉账单（GET /live/v1/lives/{id}）最多等多久：拿不到就算了，不能拖慢挂断
BILL_TIMEOUT = 2.5


def _svc(obj: Any, key: str, default: Any = "") -> Any:
    """统一读配置：pydantic 模型、dict、任何带同名属性的对象都能读。

    服务商配置在主代理那边可能是 ViduService 模型，也可能是从库里捞出来的 dict
    （热重载路径），两种都得能读，所以不在构造函数里假设类型。

    **也可以是可调用对象**：运行期客户端是缓存的（会话/WS 要复用），配置却是整份
    换新对象的（runtime.apply_config）。DigitalHuman 传进来的是 lambda，每次读都取
    当前这一份配置——不然填完 avatar_id 保存了，这里还拿着建实例时那份空配置，
    界面就永远报「先在数字人管理里填 Vidu 的数字人 id」（2026-12 用户现场）。
    """
    if callable(obj):
        try:
            obj = obj()
        except Exception:  # noqa: BLE001 - 配置读到一半也不能让播报链路炸
            return default
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(key, default)
    else:
        value = getattr(obj, key, default)
    return default if value is None else value


def _pick_service(cfg: Any) -> Any:
    """没显式给 service 时的兜底：先看 cfg.vidu，再退回 cfg.digital_human。"""
    for name in ("vidu", "digital_human"):
        value = _svc(cfg, name, None)
        if value is not None:
            return value
    return {}


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:160] if text else exc.__class__.__name__


def _snippet(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _alive(sig: Any) -> bool:
    """WS 还活着吗（假对象/老版本没有 alive 字段时按「活着」处理）。"""
    return bool(getattr(sig, "alive", True))


def _close_reason(sig: Any) -> str:
    """把 close_info 压成一句人话，附在「连接断了」后面。"""
    info = getattr(sig, "close_info", None)
    if not isinstance(info, dict) or not info:
        return "连接已断开"
    who = str(info.get("who") or "")
    if who == "closed":
        code = info.get("code")
        reason = str(info.get("reason") or "")
        return "服务端关闭 code=%s %s" % (code, reason) if reason else "服务端关闭 code=%s" % code
    if who == "peer_eof":
        return "服务端断开"
    if who == "error":
        return "本地异常 %s" % (info.get("error") or "")
    return "连接已断开"


def _viewer_rtc(raw: Any) -> dict[str, Any] | None:
    """把回包里的 managed_rtc 整成前端入会要的固定形状（字段名是和接口层约死的）。"""
    if not isinstance(raw, dict) or not raw:
        return None
    token = raw.get("token")
    if isinstance(token, dict):        # 少数 RTC 厂商把 token 包一层，取里面的值
        token = token.get("token") or token.get("value") or ""
    return {
        "source": "managed",
        "provider": str(raw.get("provider") or ""),
        "app_id": str(raw.get("app_id") or ""),
        "channel_id": str(raw.get("channel_id") or ""),
        "user_id": str(raw.get("user_id") or ""),
        "token": str(token or ""),
        "timestamp": _as_int(raw.get("timestamp")),
    }


async def _safe_close(sig: Any, hangup: bool = False) -> None:
    """收掉一条 WS：先「挂断」（让云端别再算这一场的时长），再关连接，全程不抛。"""
    if sig is None:
        return
    if hangup:
        try:
            # 挂断必须带超时：连接半断时 hangup() 里的 ws.send 会一直挂着，
            # 建会话失败的分支就走不下去（既报不出错误，也不会重建），
            # 而云端那场 live 还开着按秒扣积分。
            await asyncio.wait_for(sig.hangup(), timeout=HANGUP_TIMEOUT)
        except asyncio.TimeoutError:
            logger.debug("Vidu 挂断超时（{:.0f}s），直接关连接", HANGUP_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - 连接已经断了就没什么可挂的
            logger.debug("Vidu 挂断失败（连接可能已断）：{}", exc)
    try:
        await sig.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("关闭 Vidu WS 失败：{}", exc)


async def _hangup_quietly(sig: Any, timeout: float = HANGUP_TIMEOUT) -> None:
    """异常路径收尾：先挂断（让云端别再算这一场），再关 WS；全程不抛、最多等 timeout。

    2026-12 省钱：以前推送超时 / 断线只是把 self._sig 置空，云端那场 live 还开着，
    按 1 积分/秒 一直烧到服务端上限。所有「连接坏了」的分支都必须走这里。
    """
    if sig is None:
        return
    try:
        await asyncio.wait_for(_safe_close(sig, hangup=True), timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - 挂断失败也不能影响播报链路
        logger.debug("Vidu 挂断超时/失败（忽略）：{}", exc)


class ViduAvatar:
    """Vidu 云端数字人。一个实例 = 一份服务商配置 + 当前这一场会话的状态。

    接口层只需要这几样：`session`（live_id）、`rtc`（观看端入会凭证）、
    `online` / `error`（探测结果），以及 ensure_session / speak / wait_done /
    interrupt / ping / close / reset 七个动作。生命周期与播报队列绑在一起：
    一条播报 = speak(音频) + wait_done(上限)，打断 = interrupt()。
    """

    def __init__(self, cfg: Any, service: Any = None) -> None:
        self.cfg = cfg
        self.service = service if service is not None else _pick_service(cfg)
        self._live_id = ""
        # 2026-11-28：这场会话是用哪个 avatar_id / model 建的。配置一改就不用重启、
        # 下一次说话自动按新形象重建会话（用户反馈「改完 id 要重启才生效」）。
        self._session_avatar = ""
        self._session_model = ""
        self._rtc: dict[str, Any] | None = None
        self._sig: ComponentSignaling | None = None
        self._client: ViduClient | None = None
        self._client_key: tuple[str, str, float] | None = None
        self._online: bool | None = None
        self._error = ""
        self._sent_bytes = 0
        self._sent_at = 0.0
        # 最近一场的账单（credits_cost / 计费秒数）：挂断前拉一次，省钱的账才看得见
        self._last_bill: dict[str, Any] = {}
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        # 推流是「一帧一帧按实时节奏发」的长流程，两个 speak 并发进来会帧交错、
        # 云端收到的顺序乱掉（念出来的话变成重音/吞字），所以串起来。
        self._speak_lock: asyncio.Lock | None = None
        self._speak_lock_loop: asyncio.AbstractEventLoop | None = None

    # ── 配置（全部走 _svc：模型 / dict 都能读） ──
    @property
    def server_url(self) -> str:
        return str(_svc(self.service, "server_url", "") or "").strip() or DEFAULT_SERVER

    @property
    def api_key(self) -> str:
        return str(_svc(self.service, "api_key", "") or "").strip()

    @property
    def avatar_id(self) -> str:
        return str(_svc(self.service, "avatar_id", "") or "").strip()

    @property
    def model(self) -> str:
        return str(_svc(self.service, "model", "") or "").strip() or DEFAULT_MODEL

    @property
    def timeout(self) -> float:
        """普通请求（查状态/探测）的超时：取数字人那一份配置，建会话不用它。"""
        raw = _svc(_svc(self.cfg, "digital_human", None), "timeout", DEFAULT_TIMEOUT)
        try:
            return max(1.0, float(raw))
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT

    # ── 状态（接口层/界面读这几个） ──
    @property
    def session(self) -> str:
        """当前 live_id；还没建会话就是空串。"""
        return self._live_id

    @property
    def rtc(self) -> dict[str, Any] | None:
        """观看端的入会凭证（给前端 RTC SDK 用）；云端还没给就 None。"""
        return dict(self._rtc) if self._rtc else None

    @property
    def online(self) -> bool | None:
        """服务是否可用：None = 还没探测过，False = 探测失败（原因看 error）。"""
        return self._online

    @property
    def error(self) -> str:
        """最近一次错误的中文串（成功一次就清空）。"""
        return self._error

    # ── 内部：连接与锁 ──
    def _http(self) -> ViduClient:
        """HTTP 客户端按当前配置懒建：热重载换了地址/key 就换一个，不碰模块级全局。"""
        key = (self.server_url, self.api_key, self.timeout)
        if self._client is None or self._client_key != key:
            self._client = ViduClient(key[0], key[1], key[2])
            self._client_key = key
        return self._client

    def _get_lock(self) -> asyncio.Lock:
        """锁要跟着当前事件循环走。

        实例可能被跨循环复用（测试、热重载后新起的 loop），而 3.12 的 Lock 一旦绑定
        过某个 loop，换一个 loop 再用就 RuntimeError；所以这里按 loop 重建。
        """
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _get_speak_lock(self) -> asyncio.Lock:
        """跟 _get_lock 同理：锁绑定当前事件循环。"""
        loop = asyncio.get_running_loop()
        if self._speak_lock is None or self._speak_lock_loop is not loop:
            self._speak_lock = asyncio.Lock()
            self._speak_lock_loop = loop
        return self._speak_lock

    def _stale(self) -> bool:
        """当前会话用的形象 / 模型和配置里不一致（界面改完不用重启，下一句就换）。"""
        if not self._live_id:
            return False
        return (self._session_avatar != self.avatar_id
                or self._session_model != self.model)

    def _ready(self) -> bool:
        sig = self._sig
        return (bool(self._live_id) and sig is not None
                and bool(getattr(sig, "init_ok", False)) and _alive(sig))

    async def _drop_sig(self, hangup: bool = False) -> None:
        sig, self._sig = self._sig, None
        await _safe_close(sig, hangup=hangup)

    def _fail(self, message: str) -> None:
        """统一收尾：清掉半成品状态，把原因留在 error 里给界面显示。"""
        self._error = message
        self._online = False
        self._live_id = ""
        self._session_avatar = ""
        self._session_model = ""
        self._rtc = None
        self._sig = None

    # ── 建会话 ──
    async def ensure_session(self) -> str:
        """拿到一个 WS 已经 conn_init 成功的 live_id；失败抛 AvatarError。

        并发入口（播报队列 + 界面预览）可能同时进来，用锁挡一下：否则会同时建出
        两场会话，主播被扣两份时长，第二场还会把第一场的 WS 覆盖掉。
        """
        if self._live_id and self._ready() and not self._stale():
            return self._live_id
        async with self._get_lock():
            if self._live_id and self._ready() and not self._stale():
                return self._live_id
            if self._stale():
                # 形象 / 模型改过：把旧那场收掉，按新配置重建（不用重启客户端）
                logger.info("Vidu 会话配置变了（%s/%s → %s/%s），重建会话",
                            self._session_avatar, self._session_model, self.avatar_id, self.model)
                await self._drop_sig(hangup=True)
                self._live_id = ""
                self._rtc = None
                self._online = None
            return await self._open_session()

    async def _open_session(self) -> str:
        avatar_id = self.avatar_id
        if not avatar_id:
            message = "先在数字人管理里填 Vidu 的数字人 id"
            self._error = message
            raise AvatarError(message)
        client = self._http()
        body = {"model": self.model, "avatar_id": avatar_id, "managed_rtc": {}}
        # 旧连接先收掉：走到这里说明它已经不 ready（WS 断了），留着只会拖住下一场
        await self._drop_sig()
        sig: ComponentSignaling | None = None
        try:
            resp = await client.create_component(body, timeout=CREATE_TIMEOUT)
            live = resp.get("live") if isinstance(resp, dict) else None
            live_id = str(live.get("id") or "").strip() if isinstance(live, dict) else ""
            if not live_id:
                raise AvatarError("Vidu 没回会话号（live.id）：%s" % _snippet(resp))
            sig = ComponentSignaling(client.host, live_id, "",
                                     api_key=self.api_key)
            await sig.connect()
            await sig.conn_init()
            self._live_id = live_id
            self._session_avatar = avatar_id
            self._session_model = self.model
            self._rtc = _viewer_rtc(resp.get("managed_rtc"))
            self._sig = sig
            self._error = ""
            self._online = True
            logger.info("Vidu 数字人会话就绪：live_id={} model={} rtc={}",
                        live_id, self.model, "有" if self._rtc else "无")
            return live_id
        except AvatarError as exc:
            await _safe_close(sig, hangup=True)
            message = str(exc)
            if "avatar_id" in message.lower() and "not found" in message.lower():
                message = ("Vidu 找不到这个 avatar_id。组件版要填控制台「形象」资产里的 avatar_id"
                           "（不是数字人会话的 character_id）；可点右侧「读取形象」从账号里选。原始错误："
                           + message)
            self._fail(message)
            raise AvatarError(message) from exc
        except Exception as exc:  # noqa: BLE001 - 原始异常一律不出这一层
            await _safe_close(sig, hangup=True)
            message = "创建 Vidu 数字人会话失败：%s" % _short(exc)
            self._fail(message)
            raise AvatarError(message) from exc

    # ── 说话 ──
    async def speak(self, audio: bytes, filename: str = "voice.wav") -> None:
        """把一条播报按实时节奏推给 Vidu（同一时刻只允许一段在推，见 _speak 注释）。"""
        async with self._get_speak_lock():
            await self._speak(audio, filename)

    async def _speak(self, audio: bytes, filename: str = "voice.wav") -> None:
        """把一条播报按实时节奏推给 Vidu：20ms 一帧，每帧对齐 loop.time()。

        调用方只管「念完」这件事：这里返回时音频已经全部推完，云端还在播，所以后面
        必须 wait_done() 才能接着念下一条（否则两条会叠在一起）。
        """
        if not audio:
            raise AvatarError("要发给 Vidu 数字人的音频是空的")
        try:
            await self.ensure_session()
            pcm = await wav_to_pcm(audio)
        except AvatarError as exc:
            self._error = str(exc)
            raise
        sig = self._sig
        if sig is None:
            message = "Vidu 的实时通道还没连上，请重试"
            self._error = message
            raise AvatarError(message)
        frames = chunk_frames(pcm)
        loop = asyncio.get_running_loop()
        # 这一段的字节/起点先记局部，推完再落到实例上（给 wait_done 用）；
        # 中途失败时实例上保持 0，wait_done 就不会替这一段白等。
        sent_bytes = 0
        sent_at = time.time()
        self._sent_bytes = 0
        self._sent_at = sent_at
        started = loop.time()
        logger.debug("Vidu 推流：{} 帧 / {:.2f}s（{}）",
                     len(frames), pcm_seconds(pcm), filename or "voice.wav")
        for index, frame in enumerate(frames, start=1):
            # 规格是「推流期间每 0.5 秒查一次连接」；这里每帧（20ms）都看一眼——
            # 只是一次属性读取，够便宜，而且断线后第一帧就能报，主播不用等一整句
            if not _alive(sig):
                self._sig = None
                await _hangup_quietly(sig)
                message = "Vidu 的连接断了（%s），下次播报会重新建会话" % _close_reason(sig)
                self._error = message
                raise AvatarError(message)
            try:
                # 2026-11-28：单帧发送加超时。WS 缓冲区满了（云端不消费 / 网络半断）时
                # send 会一直挂着，播报队列就「发一会不动了」——超时就当连接已死，重建会话。
                await asyncio.wait_for(sig.send_audio(frame), timeout=SEND_TIMEOUT)
            except asyncio.TimeoutError as exc:
                self._sig = None
                # 发送超时不等于云端关了会话：必须挂断，否则它还在按秒计费
                await _hangup_quietly(sig)
                message = "Vidu 通道卡住了（音频发送超时 %.0fs），已断开：下次播报会重新建会话" % SEND_TIMEOUT
                self._error = message
                raise AvatarError(message) from exc
            except AvatarError as exc:
                self._sig = None
                await _hangup_quietly(sig)
                self._error = str(exc)
                raise
            except Exception as exc:  # noqa: BLE001 - 假对象/别的实现，也统一转中文
                self._sig = None
                await _hangup_quietly(sig)
                message = "给 Vidu 推音频失败：%s" % _short(exc)
                self._error = message
                raise AvatarError(message) from exc
            sent_bytes += len(frame)
            # 排到「这一帧本该播完的时刻」再继续：按绝对时刻算，误差不会累积
            target = started + index * FRAME_SECONDS
            delay = target - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        self._sent_bytes = sent_bytes
        self._sent_at = sent_at
        self._error = ""

    async def wait_done(self, limit: float) -> None:
        """等这一句在云端放完。

        推流本身已经按实时节奏走过一遍，所以正常情况只剩「尾巴」（TAIL_SECONDS）；
        但推送如果被卡住/跳帧，剩下的时长会更多，这里按已推字节补足，上限 limit。
        """
        if self._sent_bytes <= 0:
            return
        try:
            budget = max(0.0, float(limit))
        except (TypeError, ValueError):
            budget = 0.0
        total = self._sent_bytes / float(BYTES_PER_SECOND)
        elapsed = max(0.0, time.time() - self._sent_at) if self._sent_at else total
        wait = min(max(0.0, total - elapsed + TAIL_SECONDS), budget)
        if wait <= 0:
            return
        slices = max(1, int(wait / WAIT_SLICE_SECONDS + 0.999))
        step = wait / slices
        for _ in range(slices):
            if self._sig is None:      # 中途被 close() 收掉了，别白等
                return
            await asyncio.sleep(step)

    async def interrupt(self) -> None:
        """打断当前这段（主播点停止/清空队列）。没有会话就静默返回。"""
        sig = self._sig
        if sig is None or not _alive(sig):
            return
        try:
            await asyncio.wait_for(sig.interrupt(), timeout=INTERRUPT_TIMEOUT)
        except asyncio.TimeoutError as exc:
            # 打断发不出去 = 连接卡住了：继续按秒计费，必须挂断重建
            self._sig = None
            await _hangup_quietly(sig)
            message = ("打断 Vidu 数字人超时（%.0fs）：连接已断开，下次播报会重新建会话"
                       % INTERRUPT_TIMEOUT)
            self._error = message
            raise AvatarError(message) from exc
        except AvatarError as exc:
            # 打断发不出去通常意味着连接已经坏了：顺手挂断，别让云端继续按秒算钱
            self._sig = None
            await _hangup_quietly(sig)
            self._error = str(exc)
            raise
        except Exception as exc:  # noqa: BLE001
            self._sig = None
            await _hangup_quietly(sig)
            message = "打断 Vidu 数字人失败：%s" % _short(exc)
            self._error = message
            raise AvatarError(message) from exc


    @property
    def last_bill(self) -> dict[str, Any]:
        """最近一次拉到的账单（liveId / credits / seconds）；没拉过就是空字典。"""
        return dict(self._last_bill) if self._last_bill else {}

    async def bill(self, timeout: float = BILL_TIMEOUT) -> dict[str, Any]:
        """拉这一场的计费数字（GET /live/v1/lives/{id} 的 credits_cost）。

        2026-12 省钱：挂断前顺手记一笔，日志里才知道「这一场到底烧了多少积分」。
        拿不到（还没建会话 / 接口不给 / 网络不通）一律返回空字典，绝不抛、不拖慢挂断。
        """
        live_id = self._live_id
        if not live_id:
            return {}
        try:
            data = await asyncio.wait_for(self._http().get_live(live_id), timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 账单是附加信息，失败不影响挂断
            logger.debug("Vidu 账单读取失败（忽略）：{}", exc)
            return {}
        live = data.get("live") if isinstance(data, dict) else None
        row = live if isinstance(live, dict) else (data if isinstance(data, dict) else {})
        if not row:
            return {}

        def _num(*keys: str) -> float:
            for key in keys:
                try:
                    value = float(row.get(key) or 0)
                except (TypeError, ValueError):
                    continue
                if value:
                    return value
            return 0.0

        result = {
            "liveId": live_id,
            "credits": _num("credits_cost", "credits"),
            "seconds": _num("billing_seconds", "duration", "live_seconds"),
        }
        self._last_bill = dict(result)
        if result["credits"] or result["seconds"]:
            logger.info("Vidu 这一场账单：live_id={} 计费 {:.0f}s / {:.0f} 积分（≈¥{:.2f}）",
                        live_id, result["seconds"], result["credits"], result["credits"] * 0.03125)
        return result

    # ── 形象资产（界面「读取形象」用） ──
    async def list_avatars(self) -> list[dict[str, str]]:
        """账号下可用的 Vidu 形象资产：组件版建会话要的是这里的 avatar_id。"""
        raw = await self._http().list_avatars()
        rows = raw.get("items") or raw.get("data") or raw.get("avatars") or []
        if isinstance(rows, dict):
            rows = rows.get("items") or rows.get("data") or []
        out: list[dict[str, str]] = []
        if isinstance(rows, list):
            for item in rows:
                if not isinstance(item, dict):
                    continue
                aid = str(item.get("id") or item.get("avatar_id") or "").strip()
                if not aid:
                    continue
                out.append({
                    "id": aid,
                    "name": str(item.get("name") or item.get("title") or "").strip(),
                    "image": str(item.get("image_uri") or item.get("cover") or "").strip(),
                })
        return out

    async def create_avatar(self, content: bytes, mime: str = "image/png",
                            name: str = "") -> dict[str, str]:
        """用一张图片创建 Vidu 形象资产，返回 {id,name}；组件版 avatar_id 用它。"""
        if not content:
            raise AvatarError("形象图片是空的")
        if len(content) > 20 * 1024 * 1024:
            raise AvatarError("形象图片太大：请控制在 20MB 以内")
        mime = str(mime or "image/png").split(";")[0].strip() or "image/png"
        if not mime.startswith("image/"):
            raise AvatarError("形象只支持图片文件")
        uri = "data:%s;base64,%s" % (mime, base64.b64encode(content).decode("ascii"))
        raw = await self._http().create_avatar(uri, name)
        item = raw.get("avatar") if isinstance(raw, dict) else None
        if not isinstance(item, dict):
            item = raw if isinstance(raw, dict) else {}
        aid = str(item.get("id") or item.get("avatar_id") or "").strip()
        if not aid:
            raise AvatarError("Vidu 没返回形象 ID：%s" % _snippet(raw))
        return {"id": aid, "name": str(item.get("name") or name or "").strip()}

    # ── 探测 ──
    async def ping(self) -> dict:
        """服务可用性：有 key 且额度接口能通就算在线（Vidu 没有单独的探活接口）。"""
        if not self.api_key:
            self._online = False
            self._error = "还没填 Vidu 的 API Key"
            return {"online": False, "error": self._error}
        try:
            await self._http().credits()
        except AvatarError as exc:
            text = str(exc)
            if "HTTP 401" in text or "HTTP 403" in text:
                text = "Vidu 的 API Key 无效或没有权限：%s" % text
            self._online = False
            self._error = text
            return {"online": False, "error": text}
        except Exception as exc:  # noqa: BLE001 - 探测不许抛，界面要拿结果
            text = "连不上 Vidu（%s）：%s" % (self.server_url, _short(exc))
            self._online = False
            self._error = text
            return {"online": False, "error": text}
        self._online = True
        self._error = ""
        return {"online": True, "error": ""}

    # ── 生命周期 ──
    async def close(self) -> None:
        """挂断并清掉会话（下次 speak 会重新建）。"""
        await self._drop_sig(hangup=True)
        client, self._client = self._client, None
        self._client_key = None
        if client is not None:
            try:
                await client.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 Vidu HTTP 连接失败：{}", exc)
        self._live_id = ""
        self._session_avatar = ""
        self._session_model = ""
        self._rtc = None
        self._sent_bytes = 0
        self._sent_at = 0.0

    def reset(self) -> None:
        """同步清掉本地会话状态（配置热重载 / 换服务商时）。

        这里不能 await，所以只丢引用、不再等云端确认；有事件循环在跑就把关闭动作
        丢上去收尾（没循环时只能靠 GC，反正配置已经换了，旧会话不该再被使用）。
        """
        sig, self._sig = self._sig, None
        self._live_id = ""
        self._session_avatar = ""
        self._session_model = ""
        self._rtc = None
        self._sent_bytes = 0
        self._sent_at = 0.0
        self._last_bill = {}
        self._online = None
        self._error = ""
        self._client = None
        self._client_key = None
        if sig is None:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_safe_close(sig, hangup=True))
        except (RuntimeError, AttributeError):
            logger.debug("reset：没有运行中的事件循环，Vidu 的旧连接只能随 GC 回收")
