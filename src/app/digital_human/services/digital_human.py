# -*- coding: UTF-8 -*-
"""数字人：播报音频 → LiveTalking → 数字人动嘴，画面在绿幕窗口里（WebRTC）。

两种出声方式，播报队列按「有没有现成的缓存片」自己挑：

1. **预合成（推荐，直播用）**：先用 LiveTalking 的录制接口把一句话生成成 mp4，落在
   `data/cache/video/` 里（文件名和音频缓存的 wav 同名）。直播时直接把这段 mp4 交给绿幕窗口循环播放——不占 GPU、
   不排队、零延迟。话术/关键词回复这种「反复念的固定句子」都该走这条。
2. **实时**：没有缓存片的句子（观众昵称问候、AI 现编的话）把 wav 直接投给 LiveTalking，
   它对着音频实时对口型。GPU 跟得上时声音画面同步，跟不上的表现是「画面慢半拍」。

两条路都不再由本机播放器出声（方案 A）：声音是数字人窗口里那个 <video> 出的，
所以本机播放器那条链路必须让开，否则同一句话会出两份声音。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.app.digital_human.services.local_record import LocalRecorder
from src.app.digital_human.services.preview_mirror import PreviewMirror
from src.app.digital_human.services.session_pool import MAIN as SESSION_MAIN
from src.app.digital_human.services.session_pool import SessionPool, channel_slot, preview_slot, slot_for
from src.config import (CACHE_DIR, DH_STREAM_MODES, DIGITAL_HUMAN_PROVIDERS, DIGITAL_HUMAN_PROVIDERS_ABOUT,
                        VIDEO_CACHE_DIR, dh_provider_meta)
from src.core.events import bus
from src.utils.avatar.base import AvatarError
from src.utils.avatar.live_talking import LiveTalking
from src.utils.avatar.render import RenderError, renderer_for
# 老名字：本模块和视图层一直按「数字人错误」来 catch，现在它覆盖所有服务商
DigitalHumanError = AvatarError
from src.app.digital_human.services.digital_human_common import (
    CACHE_STATS_TTL, META_SUFFIX, PRESET_DIR, VAR_RE, _CACHE_KEY_RE, _CACHE_STATS_CACHE,
    _cache_files, _service_endpoint, _service_keys, _wait_file, cache_files, cache_stats,
    clear_cache, explicit_record_dir, has_placeholder, legacy_preset_key, preset_dir, preset_key,
    preset_mp4, record_dir_ok, record_dir_path, remove_cache, wav_duration,
)

# 2026-11-28（并行管线第 3 步）：后台补缓存是 GPU 活，同一时刻只跑一条；
# 单条超过这个秒数就放弃（下次同一句再试），避免引擎卡死把槽位占住。
RENDER_TIMEOUT = 900.0
# 秒级引擎（Duix）单句很快，卡住就早点放弃；扩散类（LatentSync / Sonic / EchoMimic /
# Hallo3 / AniPortrait）要几分钟，给足时间。
RENDER_TIMEOUT_FAST = 120.0
# 录制收尾后等录像落盘的最长时间（ffmpeg 收尾 + mux 要一点时间）；
# 只给「预合成」用——那边等不到文件就得报错，慢一点也要等。
RECORD_SETTLE = 12.0
# 实时口播顺手录缓存是「有更好、没有也不影响播报」的事，不能为了它把播报队列钉住：
# 2026-11-29 用户现场，录像迟迟等不到时，每句都要白等 RECORD_SETTLE 的 12 秒才念下一句
# （听感是「念完一句停半天」），这里缩到 3 秒。
AUTO_CACHE_SETTLE = 3.0
# 说完到停录之间的缓冲：多录一点尾巴，剪不掉总比缺半句好
TAIL_PAD = 0.55
# 第三步：会话租约。窗口每 3 秒重连一次的保活会续约；默认 120 秒没续约就回收槽位，
# 避免关掉页面后 LiveTalking 的模型槽位被一条死会话永久占着（最多 5 个）。
SESSION_LEASE = 120.0
# 会话池落盘：客户端重启后租约还在（未过期的会话继续用，过期的自动回收）。
SESSION_LEASE_FILE = CACHE_DIR / "dh_sessions.json"


class DigitalHuman:
    """运行期单例：一个实例管一份配置，播报队列/接口都从 `runtime.digital` 拿它。"""

    def __init__(self, cfg: Any, tts: Any = None, video: Any = None) -> None:
        self._cfg = cfg
        self.tts = tts
        self.video = video
        # 本机 LiveTalking 的客户端：切到 Vidu 时它不会被调用，会话 id 留着不主动清
        # （切回来时绿幕窗口重连会重新报一个，主动清反而会把正在播的那条会话丢掉）
        self.client = LiveTalking(cfg)
        # 云端 Vidu 的客户端：第一次真正用的时候才建（没用 Vidu 的人不付 websockets 的启动代价）
        self._vidu_client: Any = None
        # 离线渲染型（Duix / LatentSync / Sonic / EchoMimic / Hallo3 / AniPortrait）的客户端
        self._render_client: Any = None
        # 后台补缓存的渲染任务：{wav md5: task}，同一句话只排一次
        self._render_tasks: dict[str, asyncio.Task] = {}
        self._render_lock: asyncio.Semaphore | None = None
        # 上一次用过的服务商：配置里改了 provider 之后要把旧那一路的连接收掉
        self._provider_seen = ""
        # 云端空闲自动挂断：最后一句念完后计时，到点没新内容就 hangup（省分钟数）
        self._idle_handle: Any = None
        self._idle_seconds = 0.0
        # 计时代次：定时器已经触发、_idle_close 正在 await 时，单靠 handle.cancel()
        # 拦不住它（handle 已被置空），靠代次让它动手前放弃。
        self._idle_gen = 0
        # 探测结果按服务商分别缓存：{key: (时间, 在线, 错误)}
        self._probe_cache: dict[str, tuple[float, bool, str]] = {}
        # Vidu 这个进程跑下来的累计花费（挂断时按 live.credits_cost 累加）：省钱的账要看得见
        self._vidu_spend: dict[str, float] = {"credits": 0.0, "seconds": 0.0, "sessions": 0.0}
        self._error = ""
        self._last_mode = ""
        # 2026-12：当前是否正在实时口播（绿幕窗口据此在「初始视频 / 数字人」之间切换）
        self._speaking = False
        # 2026-12-03：这一句属于哪一类播报（script = 实时话术 / reply = 回复 / 空 = 没在播）。
        # 由 Broadcaster 在把这条交给数字人前后写入，绿幕窗口读它决定「这一刻渲不渲染数字人」
        # （图层的 dhScript / dhReply 两个开关）。
        self.speaking_kind = ""
        # 预合成批处理（后台任务，界面轮询 status 看进度）
        self._task: asyncio.Task | None = None
        self._cancel = False
        self._total = 0
        self._done = 0
        self._current = ""
        self._failed: list[dict[str, str]] = []
        self._finished_at = 0.0
        # 实时口播顺手录缓存（2026-12）：{mode, wav, text, token/session}；念完在 wait_done 里收尾
        self._cache_rec: dict[str, Any] | None = None
        # 本地录制（2026-12 用户：「统一本地录制存储缓存」）：绿幕窗口录 #dh 的画面，
        # 客户端用原 wav 混音成缓存 mp4。录不了时 _start_cache_rec 会退回服务商 /record。
        self.recorder = LocalRecorder(cfg)
        # 这一句投递时用的会话 id（wait_done / 录制收尾都认它）：播报途中绿幕窗口重连
        # 会换掉 client.session，不钉住就会提前放行下一句、录到别人那一段
        self._say_session = ""
        # 「录制目录指错了、一直录不出文件」的告警只打一次（每个会话一次）
        self._cache_rec_warned = False
        # 多通道（2026-12 用户：「能通过多个数字人通道播放」）：别家通道的 LiveTalking 客户端
        # 按需创建、进程内复用（当前这家仍走 self.client）。
        self._channel_clients: dict[str, Any] = {}
        # 正在通知 LiveTalking 释放会话的后台任务：不 await（关窗口不能等网络），但要留引用
        # 免得任务被 GC 掉，退出时也能知道还有几条没通知完
        self._release_tasks: set[Any] = set()
        # 会话池（2026-12 用户：「把这些会话放到一个会话池中，如果没过期就一直使用这个会话」）：
        # 播报会话（main）和各家预览会话（preview:<provider>）都记在这里。LiveTalking 的
        # /offer 不能复用旧 id（一条连接一个会话），所以这里能保证的是：同一条会话在没被
        # 判死之前一直拿去投音频，重复上报同一个 id 不再刷「数字人会话已就绪」。
        self._pool = SessionPool(preview_ttl=float(getattr(self.conf, "preview_session_ttl", 1800.0) or 1800.0),
                                 lease_file=SESSION_LEASE_FILE)
        # 第三步可观测：预合成命中 / 实时兜底次数（常用句渲染命中率）。
        self._preset_hits = 0
        self._preset_misses = 0
        # P1 镜像（2026-12）：WebRTC 模式下只有上播窗口 / 多路格子连引擎，画面缩帧上报到这里，
        # 数字人管理预览、直播间取景框改看镜像流（不再各自 /offer，不会再顶满 5 条会话上限）。
        self.mirror = PreviewMirror()
        # 数字人管理正在看哪家（预览镜像的 provider）：只有观看者的刷新会让它活着，
        # 页面关掉后 12 秒内自动失效，隐藏直播窗口随即回到「当前服务商」。
        self._preview_provider = ""
        self._preview_ts = 0.0
        # 第四步：全局 worker 注册中心（可选）。挂上以后各 LiveTalking 客户端的地址池
        # 会把自己的注册节点也并进来，跨主机多 worker 与配置地址走同一套故障切换。
        self._registry = None

    def set_worker_registry(self, registry: Any) -> None:
        """接上全局 worker 注册中心，并把当前所有数字人客户端都挂上。"""
        self._registry = registry
        self._attach_registry_client(self.client, self.provider)
        for key, client in (getattr(self, "_channel_clients", None) or {}).items():
            self._attach_registry_client(client, key)

    def _attach_registry_client(self, client: Any, provider: str) -> None:
        fn = getattr(client, "attach_registry", None)
        if not callable(fn):
            return
        try:
            fn(getattr(self, "_registry", None), provider)
        except Exception as exc:  # noqa: BLE001 - 注册中心接线失败不影响本机链路
            logger.debug("数字人 worker 注册中心接线失败（忽略）：{}", exc)

    # ── 配置 ──
    @property
    def cfg(self) -> Any:
        return self._cfg

    @cfg.setter
    def cfg(self, value: Any) -> None:
        """配置整份换新（runtime.apply_config）时，常驻客户端手里的 cfg 也要跟着换。

        这些客户端是长命的（会话 / WS / httpx 连接都挂在里面），但它们的 self.cfg 是建
        实例那一刻拿的。只换自己这份的话，LiveTalking 那一路还按旧配置的地址 / 形象跑
        ——界面改完保存了、却要重启客户端才生效（2026-12 用户现场）。
        """
        previous = getattr(self, "_cfg", None)
        self._cfg = value
        parts = [
            getattr(self, "client", None),
            getattr(self, "recorder", None),
            getattr(self, "_vidu_client", None),
            getattr(self, "_render_client", None),
        ]
        parts.extend((getattr(self, "_channel_clients", {}) or {}).values())
        for part in parts:
            if part is None:
                continue
            try:
                part.cfg = value
            except Exception:  # noqa: BLE001 - 个别客户端不让写 cfg 也不能挡住配置更新
                pass
        # 2026-12 省钱：配置里关掉数字人 / 换成别家时，Vidu 的旧会话不能继续在云端按秒计费
        # （以前只在「下次说话」时才由 _ensure_provider 收，主播不说话就一直烧）。
        if getattr(self, "_vidu_client", None) is not None and (not self.enabled or self.provider != "vidu"):
            self._close_vidu_soon("配置里关掉了数字人或换了服务商")
        # 2026-12 用户：「avatar_id 输入在请求中没起作用，一直用某个人的」。除了 /offer 里
        # 要带上形象（见 LiveTalking.offer），还差这一步：改形象之前建的那条会话里跑的还是
        # 上一个人，池里不扔掉它，播报 / 试一句就继续喂给旧形象（地址换了同理）。
        if previous is not None and previous is not value:
            self._drop_stale_endpoint_sessions(previous, value)

    def _drop_stale_endpoint_sessions(self, old: Any, new: Any) -> None:
        """地址 / 形象 / 传输类型换了：把指着旧端点的那几条会话从池里摘掉（并让引擎放掉槽位）。

        形象的「这个人是哪个」只在 /offer 建会话那一刻由 LiveTalking 定死，改配置不会把
        已经连上的那一路换人——不清理的话，「改完形象 → 试一句」念的还是上一个人，
        界面看起来就是「这个输入框没用」。清理之后，预览 iframe / 绿幕窗口下一次心跳
        （见 wall.js 的 syncDigital，形象变了就重连）就会按新形象重建会话。
        """
        pool = getattr(self, "_pool", None)
        if pool is None:  # pragma: no cover - 构造期还没建池
            return
        keys = list(dict.fromkeys(_service_keys(old) + _service_keys(new)))
        for key in keys:
            if _service_endpoint(old, key) == _service_endpoint(new, key):
                continue
            try:
                if key == self.provider:
                    self.release_session(kind="main", provider=key)
                self.release_session(kind="preview", provider=key)
                self.release_session(kind="channel", provider=key)
            except Exception as exc:  # noqa: BLE001 - 清会话失败不能挡住配置保存
                logger.debug("配置换了端点，清理 {} 的旧会话失败（忽略）：{}", key, exc)
            logger.info("数字人端点 / 传输类型变了（{}）：旧会话已作废，下次连接按新配置重建", key)

    @property
    def conf(self) -> Any:
        return getattr(self.cfg, "digital_human", None)

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.conf, "enabled", False))

    def meta(self, key: str | None = None) -> dict[str, Any]:
        return dh_provider_meta(self.conf, str(key or self.provider).strip())

    @property
    def provider(self) -> str:
        """当前生效的数字人服务商（live_talking / vidu…）；自定义服务商也认。"""
        name = str(getattr(self.conf, "provider", "") or "").strip()
        return name if self.meta(name) else "live_talking"

    @property
    def provider_label(self) -> str:
        """当前服务商给人看的名字（队列「服务商」列用）。"""
        try:
            return str(dh_provider_meta(self.conf, self.provider).get("label") or self.provider or "")
        except Exception:  # noqa: BLE001
            return str(self.provider or "")

    def service(self, key: str | None = None) -> Any:
        """某一家服务商的连接配置（server_url / avatar_id / api_key / model）。"""
        getter = getattr(self.conf, "service", None)
        if callable(getter):
            return getter(key)
        return self.conf

    def stream(self, key: str | None = None) -> str:
        """这一家的**画面**怎么取（和 transport 是两件事）。

        webrtc —— 老路径：一个页面一条 PeerConnection；
        mjpeg  —— 引擎自己渲染一条会话，HTTP multipart 把同一份 JPEG 分发给所有页面。

        优先级（2026-12 用户：「也增加一个传输类型下拉框，支持 mjpeg 和 webRTC」）：
          1. 界面「传输类型」下拉框 = services.<key>.stream（用户明确选过，以它为准）；
          2. 服务商元数据里的出厂默认（meta.stream）；
          3. 都没有 → webrtc（老服务商行为不变）。
        同一个引擎两种启动方式都能接（LiveTalking 带 --output mjpeg 就是 mjpeg 那条），
        所以「引擎怎么起的」只能由用户告诉自己，不能写死在元数据里。
        """
        name = str(key or self.provider).strip()
        meta = dh_provider_meta(self.conf, name)
        default = str(meta.get("stream") or "webrtc").strip().lower() or "webrtc"
        chosen = str(getattr(self.service(name), "stream", "") or "").strip().lower()
        return chosen if chosen in DH_STREAM_MODES else default

    def can_offer(self, key: str | None = None) -> bool:
        """这家能不能走 WebRTC offer（建一条 PeerConnection）。

        2026-12 用户加了「传输类型」下拉框之后，绿幕页到底该建 PeerConnection 还是拉
        /stream.mjpg 只能按**通道**判，不能按服务商名字判：
          · 云端（Vidu）自己推 RTC      → 不建；
          · 离线渲染型没有实时画面      → 不建；
          · 传输类型 = MJPEG           → 不建（画面在 multipart 里，没有 SDP 可换）；
          · 传输类型 = WebRTC           → 建（live_talking 与直播数字人改回 WebRTC 都走这条）。
        """
        name = str(key or self.provider).strip()
        if str(self.meta(name).get("kind") or "local") == "cloud":
            return False
        if not self.caps(name).get("live"):
            return False
        return self.stream(name) == "webrtc"

    def attach_stream_session(self, provider: str, sid: str) -> str:
        """把「引擎自己渲染的那条会话」（MJPEG 模式）挂到某一家服务商上。

        和 set_session 的区别：这条会话不是浏览器建的，而是客户端调 /stream/open 要来的；
        音频（/humanaudio）必须投给它，所以除了记会话池，还要把客户端上的 session 指过去——
        当前这一家走 self.client，其它家走各自的通道客户端（say() 就是这么分的）。
        """
        name = str(provider or "").strip() or self.provider
        if not sid:
            return ""
        client = self.client if name == self.provider else self.channel_client(name)
        if client is None:
            return ""
        binder = getattr(client, "bind_session", None)
        if callable(binder):
            binder(sid, str(getattr(client, "base", "") or ""))
        else:
            client.session = sid
        slot = SESSION_MAIN if name == self.provider else channel_slot(name)
        self._pool.claim(slot, sid, provider=name, source="stream", owner="stream", lease=SESSION_LEASE)
        return sid

    def caps(self, key: str | None = None) -> dict[str, Any]:
        getter = getattr(self.conf, "caps", None)
        if callable(getter):
            return getter(key)
        return {}

    @property
    def session(self) -> str:
        if self.provider == "vidu":
            return str(getattr(self._vidu_client, "session", "") or "") if self._vidu_client else ""
        if self.caps().get("render"):
            # 离线渲染型没有「会话」：一次请求一段 mp4
            return ""
        return self.client.session

    @property
    def rtc(self) -> dict[str, Any] | None:
        """云端 Vidu 的观看端入会凭证（绿幕窗口拿它进 RTC 频道）；本机服务商没有。"""
        if self.provider != "vidu" or self._vidu_client is None:
            return None
        return self._vidu_client.rtc

    # ── 云端空闲自动挂断（按分钟计费的 Vidu，2026-11-28）────────────────
    def _cancel_idle_close(self) -> None:
        handle, self._idle_handle = self._idle_handle, None
        self._idle_gen += 1
        if handle is not None:
            try:
                handle.cancel()
            except Exception:  # noqa: BLE001
                pass

    def _schedule_idle_close(self) -> None:
        """最后一句念完：启动计时，空闲到点就挂断云端会话（下次播报重建）。"""
        self._cancel_idle_close()
        if self.provider != "vidu":
            return
        try:
            seconds = float(getattr(self.conf, "remote_idle_seconds", 15.0) or 0.0)
        except (TypeError, ValueError):
            seconds = 60.0
        if seconds <= 0:
            return
        self._idle_seconds = seconds
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._idle_gen += 1
        gen = self._idle_gen
        self._idle_handle = loop.call_later(
            seconds, lambda: asyncio.ensure_future(self._idle_close(gen)))

    async def _idle_close(self, gen: int = 0) -> None:
        self._idle_handle = None
        # 到点时已经排了新的计时（新一句在播/刚念完），这次作废
        if gen != self._idle_gen:
            return
        if self.provider != "vidu" or not self._vidu_client:
            return
        if self._speaking:
            # 正在念：别在句子中间挂断（下一句念完 wait_done 会重新计时）
            return
        client = self._vidu_client
        try:
            await self._bill_vidu(client)
            # 拉账单要几秒，这期间可能已经开始说下一句了：再确认一次再动手
            if gen != self._idle_gen or self._speaking:
                return
            await client.close()
            logger.info("云端数字人空闲 {:.0f}s，已挂断会话（下次播报再建，省分钟数）", self._idle_seconds)
        except Exception as exc:  # noqa: BLE001
            logger.debug("空闲挂断失败（忽略）：{}", exc)
        self._publish()

    # ── 云端花费（Vidu 按秒计费：挂断前记一笔，花钱的地方才看得见） ──
    async def _bill_vidu(self, client: Any = None) -> None:
        """挂断前拉一次账单（credits_cost / 计费秒数）；失败只记 debug，绝不挡住挂断。"""
        target = client if client is not None else getattr(self, "_vidu_client", None)
        biller = getattr(target, "bill", None)
        if not callable(biller):
            return
        try:
            bill = await biller()
        except Exception as exc:  # noqa: BLE001 - 账单是附加信息
            logger.debug("Vidu 账单读取失败（忽略）：{}", exc)
            return
        if not isinstance(bill, dict):
            return
        credits = float(bill.get("credits") or 0)
        seconds = float(bill.get("seconds") or 0)
        if credits <= 0 and seconds <= 0:
            return
        self._vidu_spend["credits"] += credits
        self._vidu_spend["seconds"] += seconds
        self._vidu_spend["sessions"] += 1
        logger.info("Vidu 累计花费：{} 场 / {:.0f} 秒 / {:.0f} 积分（≈¥{:.2f}）",
                    int(self._vidu_spend["sessions"]), self._vidu_spend["seconds"],
                    self._vidu_spend["credits"], self._vidu_spend["credits"] * 0.03125)

    def _close_vidu_soon(self, reason: str) -> None:
        """在不能 await 的上下文（配置热重载）里也能收掉云端会话。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("没有运行中的事件循环，Vidu 会话只能等下次播报 / 退出时收：{}", reason)
            return
        loop.create_task(self._close_vidu(reason), name="dh-vidu-close")

    async def _close_vidu(self, reason: str = "") -> None:
        """主动收掉 Vidu 会话（关掉数字人 / 换了服务商）：先记账，再挂断。"""
        client, self._vidu_client = getattr(self, "_vidu_client", None), None
        self._cancel_idle_close()
        if client is None:
            return
        logger.info("收掉 Vidu 云端会话：{}", reason or "主动关闭")
        await self._bill_vidu(client)
        try:
            await client.close()
        except Exception as exc:  # noqa: BLE001 - 收尾失败不能影响调用方
            logger.debug("关掉 Vidu 会话失败（忽略）：{}", exc)
        self._publish()

    def set_preview_session(self, provider: str, sessionid: str, role: str = "") -> str:
        """记下某家服务商预览 iframe 的会话，试一句优先投它（声音从预览出）。

        role（2026-12-12 方案 C）：同一个服务商的不同预览位分槽——
        「数字人管理预览」和「画布取景框」各占一个槽，谁重连都不再顶掉对方。
        """
        key = str(provider or "").strip() or self.provider
        sid = str(sessionid or "").strip()
        if sid:
            slot = preview_slot(key, role)
            # 2026-12-12 现场（查了一整天的 ICE 掉线，真凶就在这一行）：
            # 以前这里有「槽里换人就 _release_remote(previous)」——可 previous 常常不是
            # 死会话，而是**另一块页面还在用的活会话**（数字人管理预览 / 画布取景框 /
            # 我自己开的测试页，谁后连谁就把对方的 pc 关掉）。被关的那块 browser 端
            # 立刻 ice=disconnected → failed → 重连 → 再把对方关掉，两边永远在建会话，
            # LiveTalking 日志里就是一遍遍 Creating session → released (client close)。
            # 会话生命周期交给它的持有者（关窗时自己报 release）和 LiveTalking 的空闲回收
            # （disconnected 45 秒），这里只记账、不替别人收尸。
            self._pool.claim(slot, sid, provider=key, source="preview", owner="preview")
        return sid

    def preview_session(self, provider: str | None = None, role: str = "") -> str:
        """预览会话现在还能用的 id（超过 TTL 就当没有：那个预览页早关了）。

        role 为空 = 老行为（只看 `preview:<provider>` 那个槽）。带 role 时先看自己那个槽，
        没有就退回公共槽——老页面（不报 role 的）照样能被「试一句」找到。
        """
        key = str(provider or self.provider or "").strip() or self.provider
        if role:
            mine = self._pool.get(preview_slot(key, role))
            if mine:
                return mine
        return self._pool.get(preview_slot(key))

    # ── P1 镜像（2026-12）：WebRTC 预览只看不连，会话归直播窗口 ─────────────
    # 用户现场：数字人管理里点「检查/启用」、直播间画布还没摆数字人素材，也会出现多次
    # 连接、LiveTalking 会话反复关闭打开。根因是预览 iframe 自己 /offer（每次检测、
    # 保存、刷新都重建），加上隐藏直播窗口预热的那一条，旧会话又要等引擎 45 秒回收，
    # 很快攒到 5 条上限 → 新 offer 被拒 → 重试循环。
    # 现在预览不再 /offer：右栏看的这家只是「请求隐藏直播窗口连哪家」，预览画面从
    # /api/digital-human/mirror.mjpg 镜像流里取（MJPEG 服务商仍走原来的集中分发）。
    PREVIEW_REQUEST_TTL = 60.0
    # 预览 iframe 切服务商 / 刷新时旧的 release beacon 会先到、新的 watch 后到；
    # 留几秒宽限，别让隐藏直播窗口在两次消息之间抢着切回当前服务商（多建一次会话）。
    PREVIEW_RELEASE_GRACE = 8.0

    def set_preview_provider(self, provider: str) -> str:
        """数字人管理正在看哪家（只有本机在看的预览镜像会调用）。"""
        name = str(provider or "").strip().lower()
        if name:
            known = False
            try:
                known = bool(self.meta(name))
            except Exception:  # noqa: BLE001
                known = False
            if not known:
                name = ""
        self._preview_provider = name
        self._preview_ts = time.time() if name else 0.0
        return self._preview_provider

    def release_preview_provider(self, provider: str = "") -> None:
        """预览页走了：先记着，宽限期（PREVIEW_RELEASE_GRACE）内没有新观看者再撤回。"""
        name = str(provider or "").strip().lower()
        if not self._preview_provider:
            return
        if name and name != self._preview_provider:
            return
        if self.mirror.watched(self._preview_provider):
            self._preview_ts = time.time()
            return
        if time.time() - float(getattr(self, "_preview_ts", 0.0)) > float(self.PREVIEW_RELEASE_GRACE):
            self._preview_provider = ""
            self._preview_ts = 0.0

    @property
    def preview_provider(self) -> str:
        """当前有效的预览请求（没人看 / 过期 / 就是当前服务商时返回空）。"""
        name = str(getattr(self, "_preview_provider", "") or "").strip().lower()
        if not name:
            return ""
        now = time.time()
        if self.mirror.watched(name):
            # 有人看着就一直续期（否则看同一家超过 60 秒就被当成过期）
            self._preview_ts = now
        elif now - float(getattr(self, "_preview_ts", 0.0)) > float(self.PREVIEW_RELEASE_GRACE):
            self._preview_provider = ""
            self._preview_ts = 0.0
            return ""
        if name == self.provider:
            return ""
        return name

    def mirror_watched(self, provider: str = "") -> bool:
        """有没有页面在看镜像（上播窗口据此决定要不要上报帧）。"""
        return bool(self.mirror.watched(provider))

    # ── 多通道（2026-12 用户：「能通过多个数字人通道播放」）─────────────────
    # 「数字人管理」里的「启用服务商」以前是互斥的（开一家就关掉别家）。现在可以同时勾
    # 多家：勾上的每一家就是一路通道——画布上「数字人」素材的通道复选各出一路画面，
    # 播报时同一段音频同时投给每一路已连上的通道（各自动嘴，声音只从主通道出）。
    def channels(self) -> list[str]:
        """勾了「启用服务商」的全部通道键：当前这家排第一，其余按配置顺序。

        一家都没勾就返回空清单（2026-12 用户：「首次进入数字人设置，应该所有的服务上都是
        未启用状态的」）——以前无条件把 provider 插到第一位，等于凭空造出一条「通道」，
        界面 / 绿幕窗口都以为有一路已经启用。
        """
        out: list[str] = []
        services = getattr(self.conf, "services", None)
        items = services.items() if hasattr(services, "items") else []
        for key, svc in items:
            name = str(key or "").strip()
            if not name or name in out:
                continue
            if not bool(getattr(svc, "enabled", False)):
                continue
            out.append(name)
        current = self.provider
        if current in out:
            out.remove(current)
            out.insert(0, current)
        return out

    def channel_client(self, key: str) -> Any:
        """某一路通道的 LiveTalking 客户端；当前这家复用 self.client，别家按需建一个。

        云端（vidu）与离线渲染型没有「常驻会话」，多路播报不接管它们（返回 None）。
        """
        name = str(key or "").strip() or self.provider
        if name == self.provider:
            return self.client
        caps = self.caps(name)
        if name == "vidu" or caps.get("render") or not caps.get("live"):
            return None
        client = self._channel_clients.get(name)
        if client is None:
            # 通道客户端也是常驻的：配置传 lambda，改完地址/形象不用重启
            client = LiveTalking(self.cfg, lambda: self.service(name))
            self._attach_registry_client(client, name)
            self._channel_clients[name] = client
        return client

    def channel_session(self, key: str) -> str:
        """这一路通道现在能用的会话 id（当前这家回落到 main / 窗口刚报的那个）。"""
        name = str(key or "").strip() or self.provider
        if name == self.provider:
            sid = self._pool.get(SESSION_MAIN) or str(self.client.session or "").strip()
        else:
            sid = self._pool.get(channel_slot(name))
        if not sid:
            client = self.channel_client(name)
            sid = str(getattr(client, "session", "") or "").strip()
        return sid

    def set_channel_session(self, provider: str, sessionid: str) -> str:
        """某一路通道的窗口连上了：记下它的会话，播报时往这里也投一份音频。"""
        name = str(provider or "").strip() or self.provider
        sid = str(sessionid or "").strip()
        if not sid:
            return ""
        if name == self.provider:
            return self.set_session(sid)
        slot = channel_slot(name)
        self._pool.claim(slot, sid, provider=name, source="wall", owner="wall", lease=SESSION_LEASE)
        client = self.channel_client(name)
        if client is not None:
            binder = getattr(client, "bind_session", None)
            if callable(binder):
                binder(sid, str(getattr(client, "base", "") or ""))
            else:
                client.session = sid
        try:
            label = str(self.meta(name).get("label") or name)
        except Exception:  # noqa: BLE001
            label = name
        logger.info("数字人通道已就绪：{} · {}", label, sid)
        return sid

    def channels_view(self) -> list[dict[str, Any]]:
        """给界面 / 绿幕窗口看的通道清单（这一路已连上没有、是不是当前这家）。"""
        out: list[dict[str, Any]] = []
        for name in self.channels():
            try:
                meta = self.meta(name)   # 每家的标签得按它自己取，别拿当前这家的
            except Exception:  # noqa: BLE001
                meta = {}
            caps = self.caps(name)
            out.append({
                "key": name,
                "label": str(meta.get("label") or name),
                "current": name == self.provider,
                "live": bool(caps.get("live")),
                "hasSession": bool(self.channel_session(name)),
            })
        return out

    # ── 数字人克隆（LiveTalking 形象生成 API，2026-12） ─────────────────────
    # 界面「数字人管理 › LiveTalking › 数字人克隆」：上传一段正脸底片视频，让 LiveTalking 生成
    # 新形象（data/avatars/<avatar_id>），生成完把 avatar_id 写回配置。这里只做 选对客户端 /
    # 参数校验 / 结果整形，真正的生成跑在 LiveTalking 的 GPU 任务里。
    def avatar_provider(self, provider: str | None = None) -> str:
        """这家能不能用形象生成 API：只有 LiveTalking 协议（transport=live）的服务商有。"""
        key = str(provider or "").strip() or self.provider
        meta = self.meta(key)
        if not meta:
            raise AvatarError("未知的数字人服务商：%s" % (key or "（空）"))
        if str(meta.get("transport") or "") != "live":
            label = str(meta.get("label") or key)
            raise AvatarError("%s 不是 LiveTalking 协议的服务商，没有数字人克隆接口："
                              "要用克隆请选 LiveTalking 或自己添加的 LiveTalking 服务商" % label)
        return key

    def avatar_client(self, provider: str | None = None) -> LiveTalking:
        """拿这一家的 LiveTalking 客户端（当前这家复用常驻实例，别家走通道客户端）。"""
        key = self.avatar_provider(provider)
        if key == self.provider:
            return self.client
        client = self.channel_client(key)
        if client is not None:
            return client
        return LiveTalking(self.cfg, lambda: self.service(key))

    async def avatars(self, provider: str | None = None) -> dict[str, Any]:
        """形象库 + 生成任务：列表读不到任务不算失败（老版本可能只有 /api/avatar）。"""
        key = self.avatar_provider(provider)
        client = self.avatar_client(key)
        items = await client.avatars()
        tasks: list[dict[str, Any]] = []
        try:
            tasks = await client.avatar_tasks()
        except AvatarError as exc:
            logger.debug("读取形象生成任务失败（忽略）：{}", exc)
        return {"provider": key, "items": items, "tasks": tasks}

    async def create_avatar(self, provider: str | None, video: Any, filename: str, *,
                            avatar_id: str, name: str = "", description: str = "",
                            model: str = "", params: dict[str, Any] | None = None,
                            mime: str = "video/mp4") -> dict[str, Any]:
        key = self.avatar_provider(provider)
        client = self.avatar_client(key)
        return await client.avatar_create(
            video, filename, avatar_id=avatar_id, name=name, description=description,
            model=model, params=params, mime=mime)

    async def avatar_task(self, provider: str | None, task_id: str) -> dict[str, Any]:
        key = self.avatar_provider(provider)
        return await self.avatar_client(key).avatar_task(task_id)

    async def delete_avatar(self, provider: str | None, avatar_id: str) -> bool:
        key = self.avatar_provider(provider)
        return await self.avatar_client(key).avatar_delete(avatar_id)

    async def avatar_thumbnail(self, provider: str | None, avatar_id: str) -> tuple[bytes, str]:
        key = self.avatar_provider(provider)
        return await self.avatar_client(key).avatar_thumbnail(avatar_id)

    async def _speak_channels(self, audio: bytes, filename: str) -> int:
        """同一段音频投给每一路已连上的通道：主通道失败算失败，其余尽力（记一条警告）。"""
        main_sid = self.channel_session(self.provider)
        if main_sid:
            self.client.session = main_sid
        targets: list[tuple[str, Any]] = [(self.provider, self.client)]
        for name in self.channels():
            if name == self.provider:
                continue
            client = self.channel_client(name)
            sid = self.channel_session(name)
            if client is None or not sid:
                continue
            client.session = sid
            targets.append((name, client))
        results = await asyncio.gather(
            *(client.speak(audio, filename) for _name, client in targets),
            return_exceptions=True)
        primary_error: Exception | None = None
        for (name, _client), result in zip(targets, results):
            if not isinstance(result, Exception):
                continue
            if name == self.provider:
                primary_error = result
                continue
            logger.warning("数字人通道 {} 没接住这一段（其余通道照播）：{}", name, result)
            if "没有这个会话" in str(result) or "session not found" in str(result).lower():
                self._pool.release(channel_slot(name))
        if primary_error is not None:
            raise primary_error
        return len(targets)

    def session_pool(self) -> dict[str, Any]:
        """会话池一眼账（/api/digital-human/session-pool 与状态里给界面看）。"""
        self._reap_expired_sessions()
        return self._pool.summary()

    def _reap_expired_sessions(self) -> list[dict[str, Any]]:
        """回收过期租约 / 超时槽，并通知 LiveTalking 释放对应会话。"""
        pool = getattr(self, "_pool", None)
        reclaim = getattr(pool, "reclaim_expired", None)
        if not callable(reclaim):
            return []
        try:
            rows = list(reclaim() or [])
        except Exception as exc:  # noqa: BLE001
            logger.debug("回收过期数字人会话失败（忽略）：{}", exc)
            return []
        if not rows:
            return []
        client = getattr(self, "client", None)
        for row in rows:
            sid = str(row.get("sid") or "").strip()
            provider = str(row.get("provider") or "").strip()
            if not sid:
                continue
            self._release_remote(sid, provider)
            if client is not None and sid == str(getattr(client, "session", "") or "").strip():
                client.session = ""
            logger.info("数字人会话租约过期，已回收：{}（{}，{}）", sid,
                        row.get("slot") or "", row.get("reason") or "lease")
        self._publish()
        return rows

    def preset_stats(self) -> dict[str, Any]:
        """预合成命中 / 实时兜底统计（常用句渲染命中率）。"""
        hits = int(getattr(self, "_preset_hits", 0) or 0)
        misses = int(getattr(self, "_preset_misses", 0) or 0)
        total = hits + misses
        return {"hits": hits, "misses": misses, "total": total,
                "hitRate": round(hits / total, 3) if total else 0.0}

    def workers(self) -> list[dict[str, Any]]:
        """当前 LiveTalking 客户端的多 worker 状态（主用 / 备用 / 熔断冷却）。"""
        fn = getattr(self.client, "workers", None)
        try:
            return list(fn()) if callable(fn) else []
        except Exception:  # noqa: BLE001
            return []

    def _release_remote(self, sid: str, provider: str = "") -> None:
        """通知 LiveTalking 放掉一条会话（不阻塞调用方）。

        浏览器那边 pc.close() 服务端收不到，不显式 POST /close 的话那条会话的模型槽位就
        一直占着，攒满 max_session 之后所有新窗口都被拒（"Maximum session limit reached"）。
        云端（vidu）/ 离线渲染客户端没有这个方法，hasattr 兜住。
        """
        target = str(sid or "").strip()
        if not target:
            return
        name = str(provider or "").strip() or self.provider
        client = self.client if name == self.provider else self.channel_client(name)
        if client is None or not hasattr(client, "release"):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(client.release(target))
        self._release_tasks.add(task)
        task.add_done_callback(self._release_tasks.discard)

    def release_session(self, kind: str = "", provider: str = "", sid: str = "", role: str = "") -> str:
        """把一条会话从池里摘掉，并让 LiveTalking 那边也放掉槽位；返回被释放的会话 id。

        kind：``（默认）/ "main" 播报窗口、"preview" 预览 iframe、"channel" 上播那一路。
        窗口关掉 / 预览 iframe 关掉 / 格子窗口退出都走这里——以前只清本地池引用，
        服务端会话其实一直活着（2026-12 用户现场：日志刷 "Maximum session limit reached (5/5)"）。
        """
        name = str(provider or "").strip() or self.provider
        slot = slot_for(kind, name, role)
        current = str(self._pool.get(slot) or "").strip()
        mine = str(sid or "").strip()
        # 只准关自己那条（2026-12-12 用户现场：两块预览 iframe 互相杀会话）。
        # 「数字人管理 › 数字人画面」和「直播间 › 画布数字人素材取景框」都是预览，共用
        # preview:<provider> 这一个槽：谁重新连上就把槽覆盖成自己的 id。这时另一块断开、
        # 报一条空 sessionid 进来，按老逻辑就会把「槽里当前那条」——也就是别人的活会话——
        # 连服务端一起关掉。被关的那块随即 failed → 重连 → 再关对方，两边永远在杀来杀去。
        # 带了 sid 又对不上槽里当前值，说明我那条早就被顶掉了：只清本地记录，不动别人的会话。
        if mine and current and mine != current:
            logger.debug("数字人会话 {} 已被新连接顶掉（槽里现在是 {}），不释放它", mine, current)
            self._publish()
            return ""
        target = mine or current
        self._pool.release(slot)
        # 预览 / 通道会话可能被当成主会话「借用」（views.py：没有绿幕窗口时，预览那条就是唯一
        # 能出声的会话，直接记成 main）。它关掉后这个 id 已经死了，主会话不能再指着它——
        # 否则「试一句」永远打在一个不存在的会话上，日志里只剩「没有这个会话」
        # （2026-12 用户：「数字人总是连接释放，会话是不过期的，能不能一直都能用」）。
        if target and target == str(self.client.session or "").strip():
            self.client.session = ""
            if slot != SESSION_MAIN and self._pool.get(SESSION_MAIN) == target:
                self._pool.release(SESSION_MAIN)
        if target:
            logger.info("数字人会话已释放：{}（{}）", target, kind or "main")
        self._release_remote(target, name)
        self._publish()
        return target

    async def _release_all(self) -> None:
        """退出 / 停播前把池里每条会话都通知一遍 LiveTalking（尽力而为，别拖住退出）。"""
        pool = self._pool.summary()
        items = [pool.get("main")] + list(pool.get("previews") or []) + list(pool.get("channels") or [])
        sids: list[tuple[str, str]] = []
        for item in items:
            if isinstance(item, dict) and str(item.get("sid") or "").strip():
                sids.append((str(item["sid"]).strip(), str(item.get("provider") or "")))
        self._pool.clear()
        self.client.session = ""
        jobs = []
        for sid, prov in sids:
            client = self.client if (not prov or prov == self.provider) else self.channel_client(prov)
            if client is None or not hasattr(client, "release"):
                continue
            jobs.append(client.release(sid))
        if not jobs:
            return
        try:
            await asyncio.wait_for(asyncio.gather(*jobs, return_exceptions=True), timeout=4.0)
        except Exception as exc:  # noqa: BLE001 - 通知没发完也不能卡住退出
            logger.debug("释放数字人会话超时（忽略）：{}", exc)

    def _drop_session(self, sid: str = "") -> None:
        """会话被 LiveTalking 判死：把池里引用它的槽全清掉，别拿死 id 继续投音频。"""
        target = str(sid or self.client.session or "").strip()
        if target:
            self._pool.release_sid(target)
        if not target or target == str(self.client.session or "").strip():
            self.client.session = ""

    async def heartbeat(self) -> dict[str, Any]:
        """视频播报期间的心跳：确认 LiveTalking 会话还活着，别拿着死 session 一直投音频。

        只有「确实没有这个会话」才算死（alive=False）；查询超时 / 引擎忙着出画面
        （流式模型上很常见）是**未知**（alive=None），前台绝不能因此把正在播的队列停掉
        ——2026-11-29 用户报「刚口播几个字视频就自动关闭」，这类小请求超时正是诱因之一。
        """
        if self.provider != "live_talking":
            sid = str(self.session or "").strip()
            if not sid:
                # 云端 / 离线渲染没有「常驻会话」：云端空闲挂断（省按秒计费）、渲染型一段 mp4 播完，
                # 都是正常状态，下一条播报会自动重建。这里必须报「未知（None）」而不是 false——
                # 前端把 alive=false 当「会话失效」，连报两次就停掉整个视频队列
                # （2026-12-05 现场：Vidu 空闲 15 秒挂断后一开播就被判死、队列立刻停）。
                return {"alive": None, "session": "", "error": "", "pool": self.session_pool()}
            return {"alive": True, "session": sid, "error": "", "pool": self.session_pool()}
        sid = self._pool.get(SESSION_MAIN) or str(self.client.session or "").strip()
        if not sid:
            return {"alive": False, "session": "", "error": "LiveTalking 会话还没建立",
                    "pool": self.session_pool()}
        try:
            await self.client.speaking(session=sid)
        except DigitalHumanError as exc:
            msg = str(exc)
            if "没有这个会话" in msg or "session not found" in msg.lower():
                self._drop_session(sid)
                self._error = ""
                self._publish()
                return {"alive": False, "session": "", "error": "LiveTalking 会话已失效",
                        "pool": self.session_pool()}
            if getattr(exc, "worker_down", False):
                # 主 worker 挂了：会话作废、立刻推状态让绿幕窗口连到备用 worker
                self._drop_session(sid)
                self._error = "数字人 worker 已切换，等待窗口重连"
                self._publish()
                return {"alive": None, "session": "", "error": msg, "pool": self.session_pool()}
            self._pool.mark(SESSION_MAIN, None)
            return {"alive": None, "session": sid, "error": msg, "pool": self.session_pool()}
        except Exception as exc:  # noqa: BLE001
            self._pool.mark(SESSION_MAIN, None)
            return {"alive": None, "session": sid, "error": str(exc), "pool": self.session_pool()}
        # 探到了：把「最后使用时间」推一下并续约——会话池据此认为它还新鲜，一直用它
        self._pool.mark(SESSION_MAIN, True)
        self._pool.renew(SESSION_MAIN, owner="wall")
        return {"alive": True, "session": sid, "error": "", "pool": self.session_pool()}

    def set_session(self, sessionid: str) -> str:
        """绿幕窗口 WebRTC 连上后回报的会话 id（没有它就没法投音频）。

        2026-12 会话池：同一个 id 反复上报只刷新时间，不再一遍遍打「数字人会话已就绪」；
        只有真的换了一条会话（窗口重连）才算新会话，顺手给自动录缓存一次新机会。
        """
        sid = str(sessionid or "").strip()
        previous = str(self.client.session or "").strip()
        if not sid:
            # 窗口关掉时 sendBeacon 会发一个空 id：池里那条别再拿去投音频，服务端也要放掉
            self.release_session(kind="main")
            return ""
        self._pool.claim(SESSION_MAIN, sid, provider=self.provider, source="wall",
                         owner="wall", lease=SESSION_LEASE)
        binder = getattr(self.client, "bind_session", None)
        if callable(binder):
            binder(sid, str(getattr(self.client, "base", "") or ""))
        else:
            self.client.session = sid
        if sid != previous:
            # 新会话 = 重新给「自动录缓存」一次机会（上一次可能只是录制目录指错了）
            self._cache_rec_warned = False
            logger.info("数字人会话已就绪：{}", sid)
        else:
            logger.debug("数字人会话池：还在用同一个会话 {}", sid)
        self._error = ""
        self._publish()
        return sid

    # ── 服务商切换 / 客户端 ──
    def _vidu(self, key: str | None = None) -> Any:
        """云端 Vidu 客户端。当前这一家复用一份（会话 / WS 都在里面），别家临时建一个用完就关。"""
        from src.utils.avatar.vidu.provider import ViduAvatar  # 延迟导入：不用 Vidu 的人不加载 websockets

        name = str(key or self.provider).strip() or "vidu"
        if name == self.provider and not self._vidu_client:
            # 传 lambda 而不是 self.service(name) 的快照：这个客户端是常驻的（会话 / WS 都在里面），
            # 配置却是整份换新对象。传快照的话，界面里补好 avatar_id / 密钥、保存成功了，
            # 它读到的还是建实例时那份空配置 —— 试一句永远报「先在数字人管理里填 Vidu 的数字人 id」。
            self._vidu_client = ViduAvatar(self.cfg, lambda: self.service(name))
        if name == self.provider:
            return self._vidu_client
        return ViduAvatar(self.cfg, self.service(name))

    def _render(self) -> Any:
        """离线渲染型客户端：当前这一家复用一份（保持连接 / 串行锁）。"""
        if self._render_client is None:
            # 同 Vidu：渲染器是常驻的，配置用 lambda 现取（参考图 / 地址 / 数据目录改完立刻生效）
            self._render_client = renderer_for(self.cfg, lambda: self.service(), self.provider)
        return self._render_client

    async def _ensure_provider(self) -> None:
        """配置里换了服务商：把上一路挂着的连接收掉，别让两家抢同一个声音通道。"""
        name = self.provider
        # 当前客户端按当前服务商匹配注册中心节点（切服务商后能力过滤要跟着换）
        self._attach_registry_client(self.client, name)
        old = self._provider_seen
        if not old:
            self._provider_seen = name
            return
        if old == name:
            return
        self._provider_seen = name
        logger.info("数字人服务商切换：{} → {}", old, name)
        if self._render_client is not None:
            try:
                await self._render_client.close()
            except Exception as exc:  # noqa: BLE001 - 收尾失败不影响切换
                logger.debug("关掉渲染客户端失败（忽略）：{}", exc)
            self._render_client = None
        if old == "vidu" and self._vidu_client is not None:
            try:
                await self._bill_vidu()
                await self._vidu_client.close()
            except Exception as exc:  # noqa: BLE001 - 收尾失败不影响切换
                logger.debug("关掉 Vidu 会话失败（忽略）：{}", exc)
            self._vidu_client = None

    async def _probe_one(self, key: str) -> dict[str, Any]:
        """真探一家服务商（key 是当前这一家时复用 / 缓存客户端）。"""
        meta = self.meta(key)
        if (meta.get("caps") or {}).get("render"):
            client = self._render() if key == self.provider else renderer_for(self.cfg, self.service(key), key)
            try:
                return await client.probe()
            finally:
                if key != self.provider:
                    try:
                        await client.close()
                    except Exception:  # noqa: BLE001
                        pass
        if key == "vidu":
            # 必须把 key 传进去：self._vidu() 不传参时按「当前服务商」取配置，
            # 当前是 LiveTalking 却来探 Vidu，就会拿 LiveTalking 那份（api_key 空）
            # 去 ping，报「还没填 Vidu 的 API Key」；更糟的是它还会把这份错绑的客户端
            # 缓存成 self._vidu_client，之后切到 Vidu 也一直读错配置，必须重启才好。
            client = self._vidu(key)
            try:
                return await client.ping()
            finally:
                if key != self.provider:
                    await client.close()
        lt = self.client if key == self.provider else LiveTalking(self.cfg, self.service(key))
        # 「检测」只查服务在不在线；不建立 WebRTC 会话、不触达 /offer（用户只调试连接）
        return await lt.ping()

    # ── 状态 ──
    async def probe(self, force: bool = False, provider: str | None = None) -> dict[str, Any]:
        """服务商在不在线（15 秒缓存；有活跃会话时直接认为在线，不再打云端）。

        2026-11-28 用户：跑一段就卡断——状态轮询太频繁，Vidu 那边每个探测都是一次真实请求，
        还会和正在跑的会话抢连接。会话在就直接返回在线，别为了一个徽标去打扰云端。
        """
        if not self.enabled and not provider:
            return {"online": False, "error": ""}
        if not provider and self.session:
            return {"online": True, "error": ""}
        key = str(provider or self.provider).strip() or self.provider
        if not self.meta(key):
            return {"online": False, "error": "未知的数字人服务商"}
        if not force:
            cached = self._probe_cache.get(key)
            if cached and time.time() - cached[0] < 15.0:
                return {"online": bool(cached[1]), "error": cached[2]}
        old_deep = getattr(self, "_probe_deep", False)
        self._probe_deep = bool(force)
        try:
            info = await self._probe_one(key)
        except AvatarError as exc:
            info = {"online": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - 探测不该把接口打崩
            info = {"online": False, "error": "探测失败：%s" % exc}
        finally:
            self._probe_deep = old_deep
        online = bool(info.get("online"))
        error = str(info.get("error") or "")
        self._probe_cache[key] = (time.time(), online, error)
        return {"online": online, "error": error}

    def providers_view(self) -> list[dict[str, Any]]:
        """左栏服务商列表（界面直接用这份，别在前端再写一遍元数据）。"""
        rows: list[dict[str, Any]] = []
        def row_of(key: str, meta: dict[str, Any]) -> dict[str, Any]:
            svc = self.service(key)
            switched_on = bool(getattr(svc, "enabled", False))
            # 「当前使用」= 这家既是 provider、又真的勾了「启用服务商」。一家都没启用时
            # 不该有任何一家顶着「当前使用」（2026-12 用户：首次进入应该全是未启用）。
            current = switched_on and key == self.provider
            cached = self._probe_cache.get(key)
            return {
                "key": key,
                "label": meta.get("label", key),
                "initial": meta.get("initial", (meta.get("label") or key)[:1].upper()),
                "color": meta.get("color", "#888"),
                "kind": meta.get("kind", "local"),
                "kindLabel": meta.get("kindLabel", "本地"),
                "fields": list(meta.get("fields") or ()),
                "defaults": dict(meta.get("defaults") or {}),
                "caps": dict(meta.get("caps") or {}),
                # 画面通道：mjpeg = 集中分发（本文件 stream()），webrtc = 一页一会话。
                # stream 是**出厂默认**（界面下拉框的兜底项），streamMode 是这家现在实际走哪条
                # （用户在下拉框里选过就以选择为准，见 stream()）。
                "stream": str(meta.get("stream") or "webrtc"),
                "streamMode": self.stream(key),
                # 能不能在界面上选传输类型：只有实时服务商（transport=live）才有「画面通道」，
                # 离线渲染（出片）/ 云端 RTC（Vidu）不归这两种管，前端据此出不出那个下拉框。
                "streamable": str(meta.get("transport") or "") == "live",
                "streams": list(DH_STREAM_MODES),
                # 2026-12 用户：「LiveTalking 中增加数字人克隆功能」。只有带形象生成 API 的
                # LiveTalking 协议服务商（出厂 live_talking / 用户自加的自定义服务商）才亮这个入口。
                "avatarApi": bool(meta.get("avatar_api")),
                "hint": str(meta.get("hint") or ""),
                # 说明弹窗的四段文案（功能 / 最低要求 / 优势 / 劣势）；自定义服务商为空，界面自己兜底
                "about": dict(DIGITAL_HUMAN_PROVIDERS_ABOUT.get(key) or {}),
                "enabled": switched_on,
                "on": switched_on,
                "current": current,
                "session": self.session if current else "",
                # 预览 iframe 自己建的会话（preview:<key> 槽）：数字人管理右栏的徽标 / 提示只看
                # 这一家自己的，别拿「当前启用那家」的会话冒充——用户点 Vidu 时看到
                # 「数字人已连上」其实是 LiveTalking 的会话（2026-12-05 用户现场）。
                "previewSession": self.preview_session(key),
                "online": (cached[1] if cached else None),
                "onlineError": (cached[2] if cached else ""),
            }

        for key, meta in DIGITAL_HUMAN_PROVIDERS.items():
            rows.append(row_of(key, meta))
        for item in getattr(self.conf, "custom_providers", None) or []:
            raw_key = item.get("key") if isinstance(item, dict) else getattr(item, "key", "")
            key = str(raw_key or "").strip()
            if not key or key in DIGITAL_HUMAN_PROVIDERS:
                continue
            meta = self.meta(key)
            if meta:
                rows.append(row_of(key, meta))
        return rows

    def snapshot(self) -> dict[str, Any]:
        """同步快照（塞在 /status 里给顶栏看）：不做网络探测，只报已知状态。"""
        if hasattr(self, "_pool"):
            self._reap_expired_sessions()
        cached = self._probe_cache.get(self.provider)
        svc = self.service()
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            # 画面通道（2026-12-12）：webrtc / mjpeg。界面靠它区分「本地要等会话」和
            # 「云端自己出画面」——以前是按 provider != live_talking 硬判的，加了第二家
            # 本地服务商（livestream_avatar）就判错了。
            "stream": self.stream(),
            "session": self.session,
            # P1 镜像（2026-12）：数字人管理正在预览别家时，隐藏直播窗口按这个 provider 连；
            # hasMirror=有人在看镜像（上播窗口据此上报缩帧）。
            "previewProvider": self.preview_provider,
            "hasMirror": self.mirror_watched(),
            # 2026-12 用户：「改了形象，画面还是上一个人」。形象 / 地址是绿幕窗口那一侧的
            # 重连依据（wall.js 的心跳只看这份快照）：这里不报，窗口就永远觉得「没变化」，
            # 一直在旧会话上看旧形象。
            # active worker 地址（多 worker 时备用接管后变化，绿幕窗口据此重连）
            "server": str(getattr(self.client, "base", "") or getattr(svc, "server_url", "") or "").strip(),
            "workers": self.workers(),
            "presetStats": self.preset_stats(),
            "avatarId": str(getattr(svc, "avatar_id", "") or "").strip(),
            "online": (cached[1] if cached else None),
            "onlineError": (cached[2] if cached else ""),
            "cacheCount": cache_stats()["count"],
            "viduSpend": dict(self._vidu_spend),
            "error": self._error,
            "lastMode": self._last_mode,
            "speaking": bool(self._speaking),
            "presetRunning": bool(self._task is not None and not self._task.done()),
            # 绿幕窗口 / 预览取景框也要靠这份心跳活着（2026-12：它们以前各自轮询 /digital-human、
            # /digital-human/view）。rtc 是 Vidu 入会凭证，view 是拖完的位置 / 缩放。
            "rtc": self.rtc,
            "view": {
                "x": float(getattr(self.conf, "view_x", 0.0) or 0.0),
                "y": float(getattr(self.conf, "view_y", 0.0) or 0.0),
                "scale": float(getattr(self.conf, "view_scale", 1.0) or 1.0),
            },
        }

    async def status(self, force: bool = False, probe_current: bool = True) -> dict[str, Any]:
        """运行状态快照。

        probe_current=False 表示「只读缓存，不去探当前启用那家」。给「检测某一家」的接口用：
        2026-12-05 用户点开某家的「检测」，接口顺手把当前服务商也真探了一遍（缓存过期时是
        一次真实请求），用户看到的是「我明明只检测 Vidu，它却连了 LiveTalking」。
        """
        conf = self.conf
        await self._ensure_provider()
        if probe_current:
            online = await self.probe(force=force)
        else:
            cached = self._probe_cache.get(self.provider)
            online = {"online": (cached[1] if cached else None),
                      "error": (cached[2] if cached else "")}
        cache = cache_stats()
        svc = self.service()
        meta = self.meta()
        return {
            "enabled": self.enabled,
            # 当前服务商 + 左栏清单：界面上「左边服务商 / 右边这家配置」全靠这两项
            "provider": self.provider,
            "providerLabel": str(meta.get("label") or self.provider),
            # 画面通道（2026-12-12）：界面据此判断「要不要等本地会话」——
            # 以前写死 provider !== 'live_talking'，加第二家本地服务商就判错。
            "stream": self.stream(),
            "previewProvider": self.preview_provider,
            "hasMirror": self.mirror_watched(),
            "caps": self.caps(),
            "rtc": self.rtc,
            "server": getattr(self.client, "base", "") or getattr(svc, "server_url", ""),
            "workers": self.workers(),
            "presetStats": self.preset_stats(),
            "avatarId": getattr(svc, "avatar_id", ""),
            "online": online.get("online"),
            "onlineError": online.get("error") or "",
            "session": self.session,
            "presetEnabled": bool(getattr(conf, "preset_enabled", True)),
            "recordDir": str(getattr(conf, "record_dir", "") or ""),
            "recordDirOk": record_dir_ok(self.conf),
            "windowWidth": int(getattr(conf, "window_width", 720) or 720),
            "windowHeight": int(getattr(conf, "window_height", 1280) or 1280),
            # 数字人在画布里的位置 / 缩放（预览里拖动、四角缩放后写回，见 /digital-human/view）
            "view": {
                "x": float(getattr(conf, "view_x", 0.0) or 0.0),
                "y": float(getattr(conf, "view_y", 0.0) or 0.0),
                "scale": float(getattr(conf, "view_scale", 1.0) or 1.0),
            },
            "cache": cache,
            "viduSpend": dict(self._vidu_spend),
            "error": self._error,
            "lastMode": self._last_mode,
            "speaking": bool(self._speaking),
            "preset": {
                "running": bool(self._task is not None and not self._task.done()),
                "total": self._total,
                "done": self._done,
                "current": self._current,
                "failed": list(self._failed)[-8:],
                "finishedAt": self._finished_at,
            },
            "renderQueue": self.render_queue(),
            "providers": self.providers_view(),
            # 多通道（2026-12）：勾了「启用服务商」的每一路；hasSession=这一路窗口连上了
            "channels": self.channels_view(),
            # 会话池（2026-12）：现在这条播报会话还是不是新鲜、各家预览会话还在不在
            "sessionPool": self.session_pool(),
        }

    def _publish(self) -> None:
        try:
            bus.publish({"type": "digital_human", "enabled": self.enabled, "session": self.session})
        except Exception as exc:  # pragma: no cover
            logger.debug("数字人状态广播失败：{}", exc)

    def _push_wall_state(self) -> None:
        """把最新画面状态（尤其云端 rtc 凭证）立刻推给绿幕窗口，别等它 3 秒轮询。

        2026-12 用户：「视频置底、数字人置顶，直播窗口里视频一直遮挡着数字人」——查下来
        层级是对的（video z=2 / avatar z=3），真正的原因是云端会话在这一句里才建，rtc 凭证
        以前要等 wait_done 的推送才带给窗口：整句播完窗口都没入会，画面上当然只有背景视频。
        """
        video = getattr(self, "video", None)
        publisher = getattr(video, "_publish", None)
        if callable(publisher):
            try:
                publisher()
            except Exception as exc:  # noqa: BLE001 - 推状态失败不影响播报
                logger.debug("推送画面状态失败：{}", exc)
        self._publish()

    def duration_of(self, wav: Any) -> float:
        """这条音频有多长（秒）：播报队列拿它算「等数字人念完」的上限。"""
        try:
            return wav_duration(Path(wav))
        except Exception:  # noqa: BLE001
            return 0.0

    def duration_of_video(self, path: Any) -> float:
        """缓存片有多长（秒）：缓存片可能没有对应音频（音频缓存被清过）。

        本地录制转码时会把 duration 写进同名 .json；没有就退回同名 wav 的时长。
        都读不出来返回 0，调用方按「音频时长 + 20 秒」的下限处理。
        """
        try:
            target = Path(path)
        except (TypeError, ValueError):
            return 0.0
        if target.suffix.lower() not in (".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv"):
            return self.duration_of(target)
        try:
            meta = json.loads(target.with_suffix(META_SUFFIX).read_text(encoding="utf-8"))
            seconds = float(meta.get("duration") or 0.0)
            if seconds > 0:
                return seconds
        except (OSError, ValueError, TypeError):
            pass
        wav = target.with_suffix(".wav")
        if wav.is_file():
            return self.duration_of(wav)
        return 0.0

    def _set_speaking(self, on: bool) -> None:
        """切「正在口播」并立刻推一次 video 状态：绿幕窗口不用等 3 秒轮询。"""
        on = bool(on)
        if self._speaking == on:
            return
        self._speaking = on
        video = getattr(self, "video", None)
        if video is not None and hasattr(video, "_publish"):
            try:
                video._publish()
            except Exception as exc:  # noqa: BLE001 - 推状态失败不影响播报
                logger.debug("推送数字人口播状态失败：{}", exc)

    def _fail(self, message: str) -> None:
        self._error = message
        self._set_speaking(False)
        logger.warning("数字人：{}", message)
        self._publish()

    @property
    def speaking(self) -> bool:
        """正在实时口播吗（wall_state 用它决定初始视频 / 数字人谁露脸）。"""
        return bool(self._speaking)

    # ── 播报：交给数字人 ──
    def cached_video_for_text(self, text: str = "", *, wav: Path | str | None = None,
                              service: str | None = None, voice: str | None = None,
                              params_override: dict[str, str] | None = None,
                              speed: float | None = None, volume: float | None = None) -> Path | None:
        """这句话有没有现成的数字人缓存片——**不要求音频缓存还在**。

        缓存片名就是 TTS 缓存 wav 的文件名（`<sha1>.mp4`），所以要判断「能不能直接播片」，
        不必先合成音频：按同一套音色参数算出 wav 路径，再去缓存目录里找同名 mp4。
        播报队列在 TTS 之前调用它（见 Broadcaster._cached_digital_video），命中就直接播片，
        既不合成音频、也不连数字人会话。

        给了 wav 就先按那个文件名找（音频缓存命中 / 预取结果都是最准的键）；
        找不到再按「文字 + 音色」算。任何异常都当没有，绝不影响正常播报。

        params_override 必须和真正合成时用的那套一致（MOSS 端口 / Index 地址），
        否则算出来的 key 跟缓存片名字对不上，每次都当「没有缓存」重跑一遍。
        """
        if not self.enabled or self.video is None:
            return None
        if not bool(getattr(self.conf, "preset_enabled", True)):
            return None
        if wav is not None:
            try:
                found = preset_mp4(Path(wav))
            except Exception as exc:  # noqa: BLE001 - 坏路径不能挡住播报
                logger.debug("按 wav 查数字人缓存片失败（忽略）：{}", exc)
                found = None
            if found is not None:
                return found
        raw = str(text or "").strip()
        target = getattr(self.tts, "cache_target", None)
        if not raw or not callable(target):
            return None
        try:
            path = target(raw, service=service, voice=voice, params_override=params_override,
                          speed=speed, volume=volume)
        except Exception as exc:  # noqa: BLE001 - 算键失败就当没有缓存
            logger.debug("算数字人缓存片缓存键失败（忽略）：{}", exc)
            return None
        return preset_mp4(path) if path is not None else None

    async def play_cached(self, cached: Path | str) -> bool:
        """直接播一条数字人缓存片：不建会话、不投音频、不转录。

        返回 False 时调用方照旧走实时口型 / 本机播放器，画面和声音都不会丢。
        """
        if not self.enabled or self.video is None:
            return False
        path = Path(cached)
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                return False
            ok = await self.video.play(path, loop=False, source="digital")
        except Exception as exc:  # noqa: BLE001 - 缓存片播不了不能把播报打断
            logger.debug("数字人缓存片播不了（{}）：{}", path, exc)
            return False
        if ok:
            self._last_mode = "preset"
            self._set_speaking(False)
            self._preset_hits = int(getattr(self, "_preset_hits", 0) or 0) + 1
        return bool(ok)

    def _can_auto_cache(self, wav: Path) -> bool:
        """这条能不能顺手录缓存：开关开着、会话在、还没有现成缓存片。

        「录缓存」是本地渲染服务商的能力（要它把会话录成 mp4），云端 Vidu 没有这条路。
        2026-12：不再要求先配「录制目录」——没配就用 HTTP 从 LiveTalking 取回录像。
        """
        # 本地录制不依赖服务商的 /record（云端也能攒缓存）；老路才要求 caps.record
        if not (self._local_record() or bool(self.caps().get("record"))):
            return False
        if not bool(getattr(self.conf, "auto_cache", True)):
            return False
        # 「优先播预合成」只决定播的时候先找现成片（见 :688 / :730 / :778），
        # 不该连「录不录新缓存」一起管：2026-12 用户把录制单独做成一个开关，
        # 关掉预合成优先还想继续攒缓存是合理需求（以前这条把录制一起关了）。

        if not (self.channel_session(self.provider) or self.client.session):
            return False
        if preset_mp4(Path(wav)) is not None:
            return False
        # 同一句刚播过一遍、录像还在后台转码：等它落盘，别再录第二段
        key = preset_key(wav)
        try:
            if self._local_record() and self.recorder.pending_key(key):
                logger.debug("这句还在录 / 转码，跳过重复录制：{}", Path(wav).name)
                return False
        except Exception as exc:  # noqa: BLE001 - 查询失败按没有处理，不影响播报
            logger.debug("查询本地录制队列失败（忽略）：{}", exc)
        return True

    def _local_record(self) -> bool:
        """这段缓存走不走本地录制：本地录制开着、有 ffmpeg、不是离线渲染型。

        离线渲染型（Duix / Sonic…）本来就按句出片，用不上录制；LiveTalking / Vidu
        这类实时型才需要「录一段」。
        """
        try:
            if not self.recorder.available():
                return False
        except Exception:  # noqa: BLE001 - 配置半截也不要让播报链路炸
            return False
        return not bool(self.caps().get("render"))

    async def _start_cache_rec(self, wav: Path, text: str) -> None:
        """开始录这一句的缓存：默认本地录（绿幕窗口），失败才退回服务商 /record。"""
        # 本地录制：绿幕窗口录 #dh 的画面，后端拿原 wav 混音。不等 ACK（不能挡播报），
        # 窗口没开时这段收尾会自然超时，只影响缓存、不影响这一句出声。
        if self._local_record():
            token = await self.recorder.begin(
                Path(wav), str(text or ""), duration=self.duration_of(wav), out_dir=PRESET_DIR)
            if token:
                self._cache_rec = {"mode": "local", "token": token, "wav": Path(wav),
                                   "text": str(text or "")}
                logger.debug("数字人：本地录制这一句（{}）", Path(wav).name)
                return
            logger.debug("本地录制没起来，退回服务商录制")
        # 录像是按会话 id 落盘的：用「这一句即将投递的那个会话」（会话池主槽），
        # 而不是等到 `_speak_channels` 里才被赋值的 client.session
        session = str(self.channel_session(self.provider) or self.client.session or "").strip()
        try:
            await self.client.record("start_record", session=session)
            self._cache_rec = {"wav": Path(wav), "text": str(text or ""), "session": session}
            logger.debug("数字人：这一遍顺手录缓存（%s，会话 %s）", Path(wav).name, session or "?")
        except DigitalHumanError as exc:
            # 录不了不影响播报，下一次再从实时走
            self._cache_rec = None
            logger.debug("开始录缓存失败（忽略）：{}", exc)

    async def _record_source(self, settle: float, session: str = "") -> Path | None:
        """刚录好的 mp4 在哪：配了录制目录就先认本机文件，否则从 LiveTalking 拉回来。

        2026-12 用户现场：LiveTalking 的 app.py 里没有 `--record_path`（`app.py:111`
        只有 `GET /record/<会话id>` 把 data/record 下的文件回给我们）。所以不再要求主播
        把录像目录指到缓存目录：配了就读本机那份，没配（或没等到）就用 HTTP 取。
        """
        session = str(session or getattr(self.client, "session", "") or "").strip()
        if not session:
            return None
        local = explicit_record_dir(self.conf)
        if local is not None:
            candidate = local / (session + ".mp4")
            if await _wait_file(candidate, settle, min_size=2048):
                return candidate
        fetcher = getattr(self.client, "fetch_record", None)
        if fetcher is None:
            return None
        try:
            return await fetcher(VIDEO_CACHE_DIR, session)
        except DigitalHumanError as exc:
            logger.debug("从 LiveTalking 取录像失败（忽略）：{}", exc)
            return None

    def _warn_cache_rec_miss(self, source: Path | None, session: str = "") -> None:
        """录不出缓存片：只提醒一次（每个会话），别每句都刷一条 warning。

        2026-12 起 LiveTalking 已移除服务端 `/record`，默认走客户端本地录制
        （绿幕窗口 MediaRecorder + ffmpeg）。本地录制不可用/窗口关了才会到这里；
        不修不影响播报，只是缓存永远补不上。
        """
        if self._cache_rec_warned:
            logger.debug("这次口播没录出文件，跳过缓存：{}", source)
            return
        self._cache_rec_warned = True
        logger.warning(
            "录制缓存拿不到录像（会话 {}）：当前 LiveTalking 已移除服务端录制，"
            "请确认本地录制可用（ffmpeg + 绿幕窗口），或不要关闭数字人窗口。"
            "不修只影响缓存，不影响播报。",
            session or getattr(self.client, "session", "") or "?")

    async def _finish_cache_rec(self) -> None:
        rec = self._cache_rec
        self._cache_rec = None
        if not rec:
            return
        if rec.get("mode") == "local":
            # 本地录制：停录 + 上传 + 转码都扔后台，wait_done 立刻放行下一句。
            # 2026-12 用户问过「会不会影响播报速度」——影响只可能来自这里，所以绝不同步等。
            token = str(rec.get("token") or "")
            if not token:
                return
            # 先同步叫停（清掉「正在录」标记），下一句 say() 才能立刻开新的一段；
            # 上传 + 转码留在后台，不挡队列。
            self.recorder.request_stop(token)
            if self.recorder.finish_background(token) is None:
                logger.debug("没有事件循环，本地录制这一段直接放弃：{}", token)
            return
        wav = Path(rec.get("wav"))
        text = str(rec.get("text") or "")
        # 按「这一遍投递时用的会话」停录 / 取片：中途绿幕窗口重连会换掉 client.session，
        # 拿新会话去取录像只会 404，或者拿到别的会话那一段（用户：「缓存存的不是这句」）
        session = str(rec.get("session") or "").strip() or str(self.client.session or "").strip()
        try:
            try:
                await self.client.record("end_record", session=session)
            except DigitalHumanError as exc:
                logger.warning("停录失败：{}", exc)
            # 自动存缓存别用预合成的 12 秒：录不出来就早点放下一句
            source = await self._record_source(AUTO_CACHE_SETTLE, session=session)
            if source is None:
                self._warn_cache_rec_miss(None, session)
                return
            key = preset_key(wav)
            if not key:
                return
            preset_dir()
            target = PRESET_DIR / (key + ".mp4")
            if target.is_file() and target.stat().st_size > 0:
                # 同一句已经有缓存片了（并发预合成 / 上层刚播过）：别再覆盖一遍
                logger.debug("数字人缓存片已存在，跳过重复保存：{}", target.name)
                try:
                    source.unlink()
                except OSError:
                    pass
                return
            temp = PRESET_DIR / (key + ".part.mp4")
            shutil.copyfile(source, temp)
            temp.replace(target)
            (PRESET_DIR / (key + META_SUFFIX)).write_text(
                json.dumps({"text": text, "wav": wav.name, "created": time.time(),
                            "mode": "auto", "duration": round(self.duration_of(wav), 3)},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            try:
                source.unlink()
            except OSError:
                pass
            logger.info("数字人口播已自动存缓存：{}（{} 字，会话 {}）", target.name, len(text), session or "?")
            self._publish()
        except Exception as exc:  # noqa: BLE001 - 缓存失败不能影响播报
            logger.warning("自动存缓存失败：{}", exc)

    async def say(self, wav: Path, text: str = "") -> str:
        # 有新内容要念：取消空闲挂断（别在说话途中把会话关了）
        self._cancel_idle_close()
        """把这一条交给数字人，返回 "preset"（放缓存片）/ "realtime"（实时对口型）/ ""（没接管）。

        返回非空就代表「这条的声音由数字人窗口出」，调用方必须跳过本机播放器。
        """
        if not wav or not Path(wav).is_file():
            return ""
        if not self.enabled:
            # 数字人没启用时绝不能把声音抢到 LiveTalking：本机播放器才是唯一出声方。
            return ""
        # 视频占画面时数字人让位（2026-12-12 用户现场：「送礼物播放视频，但数字人也在播报」）。
        # 光靠 VideoSync 那里调一次 hush() 只打断「当前这一句」，队列 0.5 秒后就把下一条又投进来，
        # 于是视频原声和数字人念白叠着播。这里视频优先：等那段视频真正放完再开口。
        #   · source=digital 是数字人自己的缓存片，不能等自己（也不能被自己打断）；
        #   · 等的时候用 wait_done 的兜底超时，窗口没了 / ended 丢了也不会把队列卡死。
        video = self.video
        if video is not None:
            try:
                if video.playing and video.source != "digital":
                    logger.info("视频正在播，先让数字人等着念：{}", str(text or "")[:24])
                    await video.wait_done(timeout=float(getattr(video.conf, "record_timeout", 90.0) or 90.0))
            except Exception as exc:  # noqa: BLE001 - 等视频不该把播报链路弄挂
                logger.debug("等视频播完失败（继续念）：{}", exc)
        await self._ensure_provider()
        path = Path(wav)
        if self.provider == "vidu":
            return await self._say_vidu(path)
        if self.caps().get("render"):
            return await self._say_render(path, text)
        try:
            if bool(getattr(self.conf, "preset_enabled", True)) and bool(self.caps().get("preset")):
                cached = preset_mp4(path)
                # source="digital"：这段 mp4 就是数字人自己，别反过来把它打断
                if cached is not None and await self.play_cached(cached):
                    return "preset"
                if cached is not None:
                    # 绿幕窗口没起来 / 播不了：退回实时，至少还有声音
                    logger.debug("数字人缓存片播不了，改走实时：{}", cached.name)
            audio = path.read_bytes()
            if self._can_auto_cache(path):
                # 这一遍顺手录下来：念完在 wait_done 里收尾成缓存片，下次同一句话直接播片
                await self._start_cache_rec(path, text)
            self._set_speaking(True)
            self._preset_misses = int(getattr(self, "_preset_misses", 0) or 0) + 1
            await self._speak_channels(audio, path.name)
            # 这一句真正投递到的会话：wait_done 用它查「还在说吗」——
            # 播报途中窗口重连会换 client.session，查新会话永远回「没在说」，队列会提前放行
            self._say_session = str(self.client.session or "").strip()
            self._error = ""
            self._last_mode = "realtime"
            return "realtime"
        except DigitalHumanError as exc:
            msg = str(exc)
            # 会话被 LiveTalking 清掉时，别继续拿着旧 id 当「已连接」（会话池里那条一起作废）
            if "没有这个会话" in msg or "session not found" in msg.lower():
                self._drop_session()
            # 第三步热备：worker 挂了（已自动切到备用地址）——旧会话作废、通知窗口重连，
            # 本条播报回落本机扬声器，不把队列卡死。
            if getattr(exc, "worker_down", False):
                self._drop_session()
                self._error = "数字人 worker 已切换，窗口重连后恢复（%s）" % msg
                self._publish()
                return ""
            self._fail(msg)
            return ""
        except OSError as exc:
            self._fail("读不到这条播报的音频：%s" % exc)
            return ""
        except Exception as exc:  # noqa: BLE001
            self._fail("数字人播报失败：%s" % exc)
            return ""

    async def prewarm(self) -> None:
        """排队时就先把云端会话建好：绿幕窗口趁 TTS 合成的时间入会，开口时画面已经在了。

        云端按秒计费，所以只在「这条确定要走数字人」时由播报队列调用；失败一律吞掉
        （真正播报时 say() 还会再建一次）。
        """
        if self.provider != "vidu" or not self.enabled:
            return
        try:
            await self._vidu().ensure_session()
            self._push_wall_state()
        except Exception as exc:  # noqa: BLE001 - 预热失败不影响播报
            logger.debug("Vidu 预热会话失败（忽略）：{}", exc)

    async def _say_vidu(self, path: Path) -> str:
        """云端 Vidu：wav 转 24k PCM 推上去，画面由它渲染后经 RTC 推到绿幕窗口。

        Vidu 不给录像，所以没有「预合成缓存」那条路，一律实时对口型。
        """
        # 2026-11-28：缓存优先——同一句话之前被别的服务商（LiveTalking 录制 / 离线渲染）
        # 生成过 mp4 的话，直接播片，连会话都不用建（Vidu 本身不录像，所以只查不写）。
        if bool(getattr(self.conf, "preset_enabled", True)) and self.video is not None:
            cached = preset_mp4(path)
            if cached is not None:
                if await self.play_cached(cached):
                    return "preset"
                logger.debug("Vidu 走了缓存片但窗口播不了，改实时：{}", cached.name)
        try:
            self._set_speaking(True)
            # 上一句念完排的空闲挂断计时：现在要开口了，必须先取消，
            # 否则它到点会在这一句中间把会话挂掉（声音突然没了）。
            self._cancel_idle_close()
            client = self._vidu()
            # 先把云端会话建好、把 rtc 推给窗口，再推音频：窗口入会（1~3 秒）和说话同时进行，
            # 否则整句都看不到人（见 _push_wall_state 的注释）。
            await client.ensure_session()
            self._push_wall_state()
            await client.speak(path.read_bytes(), path.name)
            self._error = ""
            self._last_mode = "realtime"
            self._preset_misses = int(getattr(self, "_preset_misses", 0) or 0) + 1
            return "realtime"
        except AvatarError as exc:
            self._fail(str(exc))
            return ""
        except OSError as exc:
            self._fail("读不到这条播报的音频：%s" % exc)
            return ""
        except Exception as exc:  # noqa: BLE001
            self._fail("Vidu 播报失败：%s" % exc)
            return ""

    # ── 离线渲染型（Duix / Gradio 三兄弟 / Hallo3 / AniPortrait） ──
    def _save_cache(self, key: str, data: bytes, text: str = "", duration: float = 0.0) -> Path:
        """把渲染出来的 mp4 写进预合成缓存（和 LiveTalking 录出来的片子同一个目录、同一套命名）。"""
        preset_dir()
        target = PRESET_DIR / (key + ".mp4")
        if target.is_file() and target.stat().st_size > 0:
            # 同一句已经在别的路径（预合成 / 上一次播报）攒好了：别再覆盖一遍
            logger.debug("数字人缓存片已存在，跳过重复写盘：{}", target.name)
            return target
        temp = PRESET_DIR / (key + ".part.mp4")
        temp.write_bytes(data)
        temp.replace(target)
        (PRESET_DIR / (key + META_SUFFIX)).write_text(
            json.dumps({"text": text, "created": time.time(), "mode": "render",
                        "duration": round(float(duration or 0.0), 3)},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info("数字人渲染已入缓存：{}（{} 字）", target.name, len(text or ""))
        self._publish()
        return target

    async def _say_render(self, path: Path, text: str = "") -> str:
        """离线渲染型：有缓存片就播片；没有就这一句先用本机播放器出声，后台补一条缓存。

        为什么不在这里等：这类引擎单句要几十秒到几分钟（Duix 秒级、扩散类分钟级），
        等它就把播报队列钉死了。所以「先出声、下次播片」，主播听感不掉线，缓存越用越全。
        """
        if bool(getattr(self.conf, "preset_enabled", True)) and self.video is not None:
            cached = preset_mp4(path)
            if cached is not None and await self.play_cached(cached):
                return "preset"
        self._queue_render(path, text)
        self._preset_misses = int(getattr(self, "_preset_misses", 0) or 0) + 1
        return ""

    def _queue_render(self, path: Path, text: str = "") -> None:
        """后台补缓存：同一句话（同一段 wav）只排一次，别让队列把 GPU 打爆。"""
        key = preset_key(path)
        if not key or key in self._render_tasks or preset_mp4(path) is not None:
            return
        try:
            task = asyncio.create_task(self._render_one(path, key, text),
                                       name="dh-render-" + key[:8])
        except RuntimeError:  # 没有运行中的事件循环（单元测试直接调 say 时）
            return
        self._render_tasks[key] = task
        task.add_done_callback(lambda _t, k=key: self._render_tasks.pop(k, None))

    def _render_timeout(self) -> float:
        """单个引擎的渲染上限：Duix 秒级，其余扩散类给 900s。"""
        return RENDER_TIMEOUT_FAST if self.provider == "duix_avatar" else RENDER_TIMEOUT

    def _render_sem(self) -> asyncio.Semaphore:
        """渲染并发槽（懒建：Semaphore 要绑在运行中的事件循环上）。"""
        if self._render_lock is None:
            self._render_lock = asyncio.Semaphore(1)
        return self._render_lock

    async def _render_one(self, wav: Path, key: str, text: str) -> None:
        """后台渲染一条缓存片。

        2026-11-28（并行管线第 3 步）：加**并发上限 + 超时**——
        GPU 类引擎同一时刻只跑一条（信号量），单条超过 RENDER_TIMEOUT 就放弃这次，
        下次同一句再试；这样某个引擎卡死时不会把渲染槽永久占住。
        """
        try:
            async with self._render_sem():
                data = await asyncio.wait_for(
                    self._render().render(wav.read_bytes(), wav.name),
                    timeout=self._render_timeout(),
                )
            if data:
                self._save_cache(key, data, text, wav_duration(wav))
                self._error = ""
        except RenderError as exc:
            self._fail(str(exc))
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.warning("数字人渲染超时（%.0fs），这次放弃、下次再试：%s", self._render_timeout(), wav.name)
        except Exception as exc:  # noqa: BLE001 - 后台任务不能把进程带崩
            self._fail("数字人渲染失败：%s" % exc)

    def render_queue(self) -> int:
        """还压在后台补缓存的条数（界面显示「补缓存中 N 条」）。"""
        return len(self._render_tasks)

    async def wait_done(self, mode: str, wav: Path, timeout: float | None = None) -> None:
        """等这一条念完再放行下一条（不然队列会一口气全推过去，数字人叠音）。

        预合成片靠绿幕窗口播完回调（video_sync 的 playing 翻假）；实时模式问 LiveTalking。
        超时就当念完（GPU 卡住/窗口关了也别把整场播报钉在这里）。
        """
        estimate = wav_duration(Path(wav)) if wav else 0.0
        limit = float(timeout if timeout is not None else estimate + 20.0)
        if mode == "preset":
            self._set_speaking(False)
            await self._wait_video_done(limit)
            return
        if self.provider == "vidu":
            # 云端没有「还在说吗」的接口：按已推的 PCM 算出剩余时长 + 一点渲染尾巴
            try:
                await self._vidu().wait_done(limit)
            except AvatarError as exc:
                self._fail(str(exc))
            finally:
                self._set_speaking(False)
                # 这一句念完：开始空闲计时，到点没新内容就挂断会话（按分钟计费别白烧）
                self._schedule_idle_close()
            return
        try:
            await self._wait_speaking_done(limit, estimate, self._say_session)
        finally:
            self._set_speaking(False)
        # 实时口播念完：把这一遍的录像收成缓存（下次直接播片）
        await self._finish_cache_rec()

    async def _wait_video_done(self, limit: float) -> None:
        # 2026-12 提速：绿幕窗口播完会把 video._done 置位，直接用事件等（wait_done），
        # 不再 0.15 秒轮询 _playing——省掉播完到放行下一句之间最多 150ms 的空白。
        waiter = getattr(self.video, "wait_done", None)
        if callable(waiter):
            try:
                await waiter(timeout=float(limit))
                return
            except TypeError:
                pass                      # 老接口 / 测试假 video 只收位置参数
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 事件版等不了就退回下面的轮询
                logger.debug("等缓存片播完（事件版）失败，退回轮询：{}", exc)
        started = time.time()
        # 先等它真的开始播（playing 置真），再等它播完；窗口没开就直接算完
        while time.time() - started < limit:
            if not bool(getattr(self.video, "_playing", False)):
                await asyncio.sleep(0.15)
                continue
            break
        while time.time() - started < limit:
            if not bool(getattr(self.video, "_playing", False)):
                return
            await asyncio.sleep(0.15)

    async def _wait_speaking_done(self, limit: float, estimate: float = 0.0,
                                  session: str = "") -> None:
        """等这一条真念完（实时口播）。

        2026-11-29 用户报「数字人是流式的，一条音频，视频刚口播几个字，就自动关闭，
        播报下一条了」：流式引擎在音频刚投进去、还没开始渲染的那几百毫秒里，
        /is_speaking 会先回 **False**（不是「念完了」）。原来一看到 False 就返回，
        队列立刻把下一句推过去——上一句被掐断，绿幕窗口也把数字人换回初始视频。
        同理，引擎在 GPU 上忙着出画面时这个查询会超时，也不能当成「念完了」。

        现在的判定：
        1. 先等它开口（见过一次 True）；之后连续两次 False 才算说完（单次翻转是引擎间隙）；
        2. 就算已经是 False，也要过了这条音频该有的时长（estimate 的 90%）才认——
           流式引擎开口比投递晚一点，不能「投完音频就算念完」；
        3. 一直不报 True 的引擎按「音频时长 + 1s」兜底（至少 2.5s，短句也给引擎留够开口
           的时间）；查询超时/引擎忙只记日志继续等，连续失败到兜底时间再放行——
           绝不 0.2 秒就收工。
        """
        started = time.time()
        # 这条音频「该念多久」的下限：90%（至少 0.8s）；读不出时长就至少 1.5s
        floor = max(0.8, estimate * 0.9) if estimate > 0 else 1.5
        # 引擎从不报状态时的兜底：音频时长 + 1 秒尾巴（短句至少给 2.5s）
        fallback = max(estimate + 1.0, 2.5) if estimate > 0 else 3.0
        saw_speaking = False
        idle_hits = 0
        errors = 0
        while time.time() - started < limit:
            elapsed = time.time() - started
            try:
                speaking = await self.client.speaking(session=session)
                errors = 0
            except DigitalHumanError as exc:
                msg = str(exc)
                if "没有这个会话" in msg or "session not found" in msg.lower():
                    # 会话真没了：清掉旧 id（含会话池里那条），让下一条播报重新等窗口连上
                    self._drop_session()
                    self._fail(msg)
                    return
                errors += 1
                if errors == 1:
                    logger.debug("查询数字人口播状态失败（继续等）：{}", msg)
                if errors >= 2 and elapsed >= fallback:
                    logger.warning("连续查不到数字人口播状态（{}），按音频时长放行这一条", msg)
                    return
                speaking = None
            if speaking is True:
                saw_speaking = True
                idle_hits = 0
                # 本地录制：第一次开口 = 片头待机结束，记下来给转码裁头用（重复调用无副作用）
                try:
                    self.recorder.mark_speaking()
                except Exception as exc:  # noqa: BLE001 - 裁头失败只影响画质，不能影响播报
                    logger.debug("记录本地录制开口时刻失败（忽略）：{}", exc)
            elif speaking is False:
                idle_hits += 1
                if not saw_speaking:
                    # 还没见它开口：这次 False 只是「音频进了队列、还没开始渲染」
                    if elapsed >= fallback:
                        return
                elif idle_hits >= 2 and elapsed >= floor:
                    # 引擎说「不在说了」可能比最后一段声音早一拍：补一点尾音（最多 0.25s，
                    # 2026-12 提速从 0.45 收紧，配合 0.1 秒轮询，念完到放行下一句更干脆），
                    # 别让画面/队列抢在最后一个字前面（本来就没到音频时长才补）
                    if estimate > 0:
                        await asyncio.sleep(max(0.0, min(0.25, estimate - elapsed)))
                    return
            else:
                idle_hits = 0
                if elapsed >= fallback:
                    return
            # 0.2 → 0.1 秒：两次 False 的确认从 0.4 秒缩到 0.2 秒
            await asyncio.sleep(0.1)
        logger.warning("等数字人口播结束超时（{:.0f} 秒），先放下一句", limit)

    async def _drop_cache_rec(self) -> None:
        """打断 / 让位时把没录完的缓存丢掉（别留半截录像，也别让录制一直开着）。"""
        if not self._cache_rec:
            return
        rec = self._cache_rec
        self._cache_rec = None
        if rec.get("mode") == "local":
            await self.recorder.cancel(str(rec.get("token") or ""))
            return
        session = str((rec or {}).get("session") or "").strip()
        try:
            await self.client.record("end_record", session=session)
        except DigitalHumanError as exc:
            logger.debug("停录（丢弃）失败：{}", exc)

    async def hush(self) -> None:
        """只让 LiveTalking 闭嘴，**不动绿幕窗口里正在放的那段视频**。

        「视频占画面」时用它（VideoSync._yield_digital）：数字人让位，但画面已经被别人的
        视频接管了，不能像 interrupt() 那样顺手把「当前这条」也停掉 —— 那会把刚起来的
        关键词视频一起掐掉。清掉 _last_mode 是必须的：缓存片不再是我们正在放的那条，
        否则下一次 interrupt() 会去停别人的视频。
        """
        self._set_speaking(False)
        await self._drop_cache_rec()
        try:
            if self.provider == "vidu":
                await self._vidu().interrupt()
            else:
                await self.client.interrupt()
        except AvatarError as exc:
            logger.debug("让数字人闭嘴失败：{}", exc)
        self._last_mode = ""
        # 让位给视频后数字人不再出声：同样按空闲处理，别让云端会话一直开着
        self._schedule_idle_close()

    async def interrupt(self) -> None:
        """打断：不是清队列，只是让数字人立刻闭嘴（画面回 idle）。"""
        self._set_speaking(False)
        await self._drop_cache_rec()
        try:
            if self.provider == "vidu":
                await self._vidu().interrupt()
            else:
                await self.client.interrupt()
        except AvatarError as exc:
            logger.debug("打断数字人失败：{}", exc)
        if self.video is not None and self._last_mode == "preset":
            try:
                await self.video.stop()
            except Exception as exc:  # pragma: no cover
                logger.debug("停缓存片失败：{}", exc)
        # 2026-12 省钱：点「停止」后也要排空闲挂断。以前只有「正常念完」才排，
        # 主播停一次，云端会话就一直挂着按秒计费（Vidu 1 积分/秒）。
        self._schedule_idle_close()

    # ── 预合成 ──
    async def build_preset(self, text: str) -> dict[str, Any]:
        """把一句话合成成数字人 mp4 存进缓存（已缓存就直接返回）。

        流程：TTS 出 wav → 让它开始录 → 投音频 → 等它念完 → 停录 → 把
        `<录制目录>/<sessionid>.mp4` 复制成缓存片。LiveTalking 的录制是按会话名
        覆盖写同一个文件的，所以必须「录完立刻复制走」。
        """
        text = str(text or "").strip()
        if not text:
            raise DigitalHumanError("要预合成的文本是空的")
        if not bool(self.caps().get("preset")):
            raise DigitalHumanError(
                "当前服务商（%s）不支持本地预合成：它不给录像，只能实时对口型。"
                "要做预合成请到「系统设置 › 数字人管理」切到 LiveTalking。"
                % str(self.meta().get("label") or self.provider))
        # 先按「文字 + 音色」找现成缓存片：命中的话连 TTS 都不用跑
        early = self.cached_video_for_text(text)
        if early is not None:
            return {"path": str(early), "name": early.name, "cached": True, "text": text}
        if self.caps().get("render"):
            # 离线渲染型：预合成就是它的主场（TTS 出 wav → 调服务出一段 mp4 → 入缓存）
            return await self._build_render_preset(text)
        if not self.client.session:
            raise DigitalHumanError("数字人窗口还没连上：先打开「数字人窗口」（预合成要靠它的会话录）")
        if self.tts is None:
            raise DigitalHumanError("TTS 还没就绪，合成不了音频")
        wav = await self.tts.synthesize_wav(text)
        if wav is None:
            raise DigitalHumanError("这句话没合成出声音（AI 语音关着？）")
        wav = Path(wav)
        dest = preset_mp4(wav)
        if dest is not None:
            return {"path": str(dest), "name": dest.name, "cached": True, "text": text}

        timeout = float(getattr(self.conf, "record_timeout", 90.0) or 90.0)
        estimate = wav_duration(wav)
        if self._local_record():
            # 统一本地录制：本机窗口录画面 + 原 wav 混音，不依赖服务商的 /record
            return await self._build_local_preset(text, wav, timeout=timeout, estimate=estimate)
        self._publish()
        await self.client.record("start_record")
        try:
            await self.client.speak(wav.read_bytes(), wav.name)
            await self._wait_speaking_done(min(timeout, estimate + 25.0), estimate)
            await asyncio.sleep(TAIL_PAD)
        finally:
            try:
                await self.client.record("end_record")
            except DigitalHumanError as exc:
                logger.warning("停录失败：{}", exc)

        source = await self._record_source(RECORD_SETTLE)
        if source is None:
            raise DigitalHumanError(
                "LiveTalking 没录出这一段（会话 %s）：确认它那边 ffmpeg 可用、"
                "说完后窗口别马上关（录像写在它的 data/record，客户端用 /record/<会话id> 取回来）"
                % (self.client.session or "?"))
        key = preset_key(wav)
        if not key:
            raise DigitalHumanError("算不出这条音频的缓存键（wav 读不了）")
        preset_dir()
        target = PRESET_DIR / (key + ".mp4")
        temp = PRESET_DIR / (key + ".part.mp4")
        shutil.copyfile(source, temp)
        temp.replace(target)
        (PRESET_DIR / (key + META_SUFFIX)).write_text(
            json.dumps({"text": text, "wav": wav.name, "created": time.time(),
                        "duration": round(wav_duration(wav), 3)},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        # 同一会话的录像文件下一句就会被覆盖，复制完就删掉，免得占磁盘
        try:
            source.unlink()
        except OSError:
            pass
        logger.info("数字人预合成完成：{}（{} 字）", target.name, len(text))
        self._publish()
        return {"path": str(target), "name": target.name, "cached": False, "text": text}

    async def _build_local_preset(self, text: str, wav: Path, *, timeout: float,
                                  estimate: float) -> dict[str, Any]:
        """一条本地录制预合成：窗口开录 → 投音频 → 等念完 → 停录上传 → 转缓存片。

        和实时自动缓存唯一的区别是这里同步等结果（批量预合成本来就是后台任务，
        而且必须知道这一条到底成没成，好在清单里报失败原因）。
        """
        token = await self.recorder.begin(wav, text, duration=estimate, out_dir=PRESET_DIR)
        if not token:
            raise DigitalHumanError(
                "本地录制不可用：没找到 ffmpeg，或「缓存来源」被设成了服务商录制"
                "（系统设置 › 数字人管理）")
        try:
            await self.recorder.wait_ready(token, 3.0)
            await self.client.speak(wav.read_bytes(), wav.name)
            await self._wait_speaking_done(min(timeout, estimate + 25.0), estimate)
            await asyncio.sleep(TAIL_PAD)
            target = await self.recorder.finish(token, timeout=max(10.0, estimate + 8.0))
        finally:
            await self.recorder.cancel(token)
        if target is None:
            raise DigitalHumanError(
                "本地录制没拿到可用片段：绿幕窗口是不是刚关掉 / 数字人画面断了？"
                "（这一段没有缓存，直播时仍会实时对口型）")
        logger.info("数字人本地录制预合成完成：{}（{} 字）", target.name, len(text))
        self._publish()
        return {"path": str(target), "name": target.name, "cached": False, "text": text}

    async def _build_render_preset(self, text: str) -> dict[str, Any]:
        """离线渲染型的一条预合成：TTS → 服务出片 → 写进缓存目录。"""
        if self.tts is None:
            raise DigitalHumanError("TTS 还没就绪，合成不了音频")
        wav = await self.tts.synthesize_wav(text)
        if wav is None:
            raise DigitalHumanError("这句话没合成出声音（AI 语音关着？）")
        wav = Path(wav)
        dest = preset_mp4(wav)
        if dest is not None:
            return {"path": str(dest), "name": dest.name, "cached": True, "text": text}
        key = preset_key(wav)
        if not key:
            raise DigitalHumanError("算不出这条音频的缓存键（wav 读不了）")
        self._publish()
        try:
            data = await self._render().render(wav.read_bytes(), wav.name)
        except RenderError as exc:
            raise DigitalHumanError(str(exc)) from exc
        if not data:
            raise DigitalHumanError("渲染服务没返回视频（检查它在不在运行）")
        target = self._save_cache(key, data, text, wav_duration(wav))
        return {"path": str(target), "name": target.name, "cached": False, "text": text}

    async def start_batch(self, texts: list[str]) -> dict[str, Any]:
        """批量预合成（后台跑，界面轮询 status 看进度）。"""
        items: list[str] = []
        for raw in texts or []:
            text = str(raw or "").strip()
            if text and text not in items:
                items.append(text)
        if not items:
            return {"ok": False, "error": "没有要预合成的文本"}
        if self._task is not None and not self._task.done():
            return {"ok": False, "error": "已经在预合成了，等它跑完或先停掉"}
        self._total = len(items)
        self._done = 0
        self._failed = []
        self._current = ""
        self._cancel = False
        self._finished_at = 0.0
        self._task = asyncio.create_task(self._run_batch(items), name="dh-preset")
        return {"ok": True, "total": self._total}

    async def _run_batch(self, items: list[str]) -> None:
        try:
            for text in items:
                if self._cancel:
                    break
                self._current = text
                self._publish()
                try:
                    await self.build_preset(text)
                    self._done += 1
                except DigitalHumanError as exc:
                    self._failed.append({"text": text[:60], "error": str(exc)})
                    logger.warning("预合成失败（{}）：{}", text[:20], exc)
                    if "窗口还没连上" in str(exc):
                        break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._failed.append({"text": text[:60], "error": str(exc)})
                    logger.warning("预合成异常（{}）：{}", text[:20], exc)
        finally:
            self._current = ""
            self._finished_at = time.time()
            self._publish()

    def cancel_batch(self) -> bool:
        if self._task is None or self._task.done():
            return False
        self._cancel = True
        return True

    # ── 预合成清单（话术 + 关键词，界面「全部预合成」用） ──
    def preset_plan(self) -> dict[str, list[dict[str, str]]]:
        """捞「每句都一模一样」的固定句子，变量句单独归到 skipped。

        带 {用户名} / {礼物名} / {当前时间} 这类占位的话术**不做预合成**：
        每次渲染出来的字都不一样 → 合成出的 wav 不同 → 缓存永远命不中，录了等于白录。
        这类句子直播时走实时（投给 LiveTalking 现算口型）就够。
        """
        rows: list[dict[str, str]] = []
        skipped: list[dict[str, str]] = []
        seen: set[str] = set()

        def add(text: Any, source: str) -> None:
            line = str(text or "").strip()
            if not line or line in seen:
                return
            seen.add(line)
            if has_placeholder(line):
                skipped.append({"text": line, "source": source})
                return
            rows.append({"text": line, "source": source})

        templates = getattr(self.cfg, "templates", None)
        if templates is not None:
            for key, label in (("welcome", "欢迎"), ("follow", "关注"), ("gift", "礼物"),
                               ("like", "点赞"), ("timer", "定时"), ("enter", "进场"),
                               ("fansclub", "粉丝团")):
                for line in getattr(templates, key, []) or []:
                    add(line, "话术模板·" + label)
        script = getattr(self.cfg, "script", None)
        for line in getattr(script, "items", []) or []:
            add(line, "话术轮播")
        realtime = getattr(self.cfg, "realtime_script", None)
        for line in getattr(realtime, "pool", []) or []:
            add(line, "实时话术")
        for rule in getattr(self.cfg, "keyword_rules", []) or []:
            keyword = str(getattr(rule, "keyword", "") or "").strip()
            label = ("关键词·" + keyword) if keyword else "关键词"
            replies = getattr(rule, "replies", None) or []
            for line in replies:
                add(line, label)
            add(getattr(rule, "reply", ""), label)
        return {"items": rows, "skipped": skipped}

    def preset_texts(self) -> list[dict[str, str]]:
        """只留能预合成的那些（兼容旧调用方）。"""
        return self.preset_plan()["items"]

    # ── 试一句（界面右栏「说这句」） ──
    async def test_speak(self, text: str, provider: str = "") -> dict[str, Any]:
        """合成一句话直接投给「右栏正在看的那家」：不排队、不记账，听完就不用管。

        2026-12 用户现场：左栏选中 LiveTalking（没启用），真正启用的是 Vidu，点「说这句」
        报的却是 Vidu 的错误——因为这里以前永远问 self.provider（当前启用的那家）。
        现在带上界面选中的 provider；不是当前这家就走预览会话（右栏 iframe 已经连上了）。
        """
        text = str(text or "").strip()
        if not text:
            raise DigitalHumanError("要说的话是空的")
        want = str(provider or "").strip() or self.provider
        if want != self.provider or not self.enabled:
            # 试一句是「配置期的试听」：不要求先打开「启用数字人」（那是播报总开关），
            # 也不要求这家是当前服务商。能连上的（LiveTalking 协议）走它自己的预览会话；
            # 云端 / 渲染型借不到预览会话，_test_speak_other 会给出「先启用」的可执行提示。
            return await self._test_speak_other(text, want)
        if self.tts is None:
            raise DigitalHumanError("TTS 还没就绪，合成不了音频")
        await self._ensure_provider()
        if self.caps().get("render"):
            # 离线渲染型：试一句就是「现在渲染一段并放出来」，慢但直观（生成完直接进缓存）
            return await self._test_render(text)
        preview_sid = self.preview_session()
        if self.session == "" and self.provider != "vidu" and not preview_sid:
            # 2026-12-12 用户现场：LiveTalking 重启过之后右侧预览一直黑着，这句提示只让人
            # 「先打开绿幕窗口」，可预览本来也该有一条会话——把两条能立刻照做的路都写出来。
            raise DigitalHumanError(
                "数字人画面还没连上（WebRTC 会话由直播窗口建立，预览只是镜像）："
                "稍等一两秒再试，或确认直播窗口已打开 / 在数字人管理点一次刷新预览"
            )
        wav = await self.tts.synthesize_wav(text)
        if wav is None:
            raise DigitalHumanError("这句话没合成出声音（AI 语音关着？）")
        wav = Path(wav)
        if preview_sid and self.provider != "vidu":
            # 2026-11-29 用户：点「说这句」就是让右侧预览发生口播，不要打开直播挂件。
            # 直接投预览 iframe 的会话；预览带 sound=1，声音也从那里出。
            client = LiveTalking(self.cfg, self.service(self.provider))
            client.session = preview_sid
            try:
                await client.speak(wav.read_bytes(), wav.name)
            except DigitalHumanError as exc:
                # 预览会话可能已经被 LiveTalking 换掉：退回主会话再试一次
                logger.debug("预览会话投音频失败，改走主会话：{}", exc)
                mode = await self.say(wav)
                if not mode:
                    raise DigitalHumanError(str(exc))
                return {"text": text, "wav": str(wav), "provider": self.provider}
            self._error = ""
            return {"text": text, "wav": str(wav), "provider": self.provider, "preview": True}
        mode = await self.say(wav)
        if not mode:
            raise DigitalHumanError(self._error or "数字人没有接受这段音频")
        return {"text": text, "wav": str(wav), "provider": self.provider}


    async def _test_speak_other(self, text: str, want: str) -> dict[str, Any]:
        """试一句「别家」服务商（右栏选中的那家，可能还没启用）。

        这类调用只走预览会话：右栏 iframe（/wall?preview=1&provider=…）连上后会把 sessionid
        报给 set_preview_session()，声音就从预览里出，不占播报会话、也不改「当前服务商」。
        云端（Vidu）和离线渲染型没有可借的预览会话 —— 让用户先启用，给一句能照做的话，
        而不是抛一个看起来像 bug 的底层错误。
        """
        meta = self.meta(want) or {}
        label = str(meta.get("label") or want)
        caps = self.caps(want)
        # kind 是界面标签（自建「公司远端正」也标云端），能不能借预览会话要看 transport：
        # 只有 LiveTalking 协议（transport == "live"）才有可投的预览会话；Vidu 走 RTC、渲染型走 mp4。
        if caps.get("render"):
            if want == self.provider:
                # 当前这家就是渲染型（只是没打开「启用数字人」）：照样能渲染 + 当预览放
                return await self._test_render(text)
            raise DigitalHumanError(
                f"{label} 是离线渲染服务商：先点右上角「启用服务商」，再在「预合成」里试")
        if str(meta.get("transport") or "") not in ("", "live"):
            raise DigitalHumanError(
                f"{label} 是云端服务商：先点右上角「启用服务商」，再试说")
        sid = self.preview_session(want)
        if not sid:
            # P1 镜像（2026-12）：预览页不再自己 /offer，右栏看的这家由上播窗口按 preview_provider
            # 连的那条会话顶着（别家走 channel:<want> 槽，当前这家走 main）。试一句直接投它。
            pp = str(getattr(self, "_preview_provider", "") or "").strip().lower()
            if pp == want.lower():
                sid = self._pool.get(channel_slot(want)) or ""
                if not sid and want == self.provider:
                    sid = self.session
        if not sid:
            raise DigitalHumanError(
                f"{label} 还没有连上：等右边的预览出画面再试（或先点「检测」看它起没起来）")
        if self.tts is None:
            raise DigitalHumanError("TTS 还没就绪，合成不了音频")
        wav = await self.tts.synthesize_wav(text)
        if wav is None:
            raise DigitalHumanError("这句话没合成出声音（AI 语音关着？）")
        wav = Path(wav)
        from src.utils.avatar.live_talking import LiveTalking  # noqa: PLC0415

        client = LiveTalking(self.cfg, self.service(want))
        client.session = sid
        try:
            await client.speak(wav.read_bytes(), wav.name)
        except DigitalHumanError as exc:
            raise DigitalHumanError(f"{label} 没接住这段音频：{exc}") from exc
        return {"text": text, "wav": str(wav), "provider": want, "providerLabel": label, "preview": True}

    async def _test_render(self, text: str) -> dict[str, Any]:
        """试一句（离线渲染型）：合成 → 渲染 → 入缓存 → 丢给绿幕窗口播。"""
        wav = await self.tts.synthesize_wav(text)
        if wav is None:
            raise DigitalHumanError("这句话没合成出声音（AI 语音关着？）")
        wav = Path(wav)
        key = preset_key(wav)
        if not key:
            raise DigitalHumanError("算不出这条音频的缓存键（wav 读不了）")
        cached = preset_mp4(wav)
        if cached is not None:
            target = cached
        else:
            try:
                data = await self._render().render(wav.read_bytes(), wav.name)
            except RenderError as exc:
                raise DigitalHumanError(str(exc)) from exc
            if not data:
                raise DigitalHumanError("渲染服务没返回视频（检查它在不在运行）")
            target = self._save_cache(key, data, text)
        played = False
        if self.video is not None:
            played = await self.video.play(target, loop=False, source="digital")
            if played:
                self._last_mode = "preset"
        return {"text": text, "wav": str(wav), "provider": self.provider,
                "video": str(target), "played": bool(played)}

    # ── 生命周期 ──
    async def close(self) -> None:
        self._cancel_idle_close()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._task = None
        for task in list(self._render_tasks.values()):
            task.cancel()
        self._render_tasks.clear()
        try:
            await self.recorder.shutdown()
        except Exception as exc:  # noqa: BLE001 - 退出时别卡在停录上
            logger.debug("关闭本地录制失败（忽略）：{}", exc)
        await self._release_all()
        self.client.close()
        if self._render_client is not None:
            try:
                await self._render_client.close()
            except Exception as exc:  # noqa: BLE001 - 退出时别卡在关连接上
                logger.debug("关闭渲染客户端失败（忽略）：{}", exc)
            self._render_client = None
        if self._vidu_client is not None:
            try:
                await self._vidu_client.close()
            except Exception as exc:  # noqa: BLE001 - 退出时别卡在关连接上
                logger.debug("关闭 Vidu 会话失败（忽略）：{}", exc)
            self._vidu_client = None


