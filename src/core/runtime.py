# -*- coding: UTF-8 -*-
"""运行期总装：把配置、TTS、播放、AI、调度、任务、直播源、话术串成一个单例。

界面永远只跟 runtime 打交道：改配置走 apply_config，看状态走 status，
要出声就走 broadcaster，不许绕过这里去碰底层。
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

from loguru import logger

from src.config import APP_VERSION, AppConfig, get_config, reload_config, save_config
from src.app.ai.services.ai_client import AIClient
from src.utils.audio.mic import mic, resolve_input_device
from src.utils.audio.player import AudioPlayer, list_devices
from src.utils.audio.recorder import VoiceRecorder
from src.app.sources.services.platform_login import PlatformLogin
from src.core import notice_filter
from src.core.cache_share import CacheStore
from src.core.events import CHAT, EMOJI, LiveEvent, Outbound, bus
from src.core.metrics import metrics
from src.core.scheduler import WorkerRegistry
from src.app.library.services.library_service import keyword_rules
from src.app.broadcast.services.broadcast_service import Broadcaster
from src.app.script.services.script_loop import ScriptLoop
from src.utils.sources.manager import SourceManager
from src.app.chat.services import filters as flt
from src.app.chat.services.task_engine import TaskEngine
from src.utils.tts.manager import TTSManager
from src.app.video.services.video_sync import VideoSync
from src.app.digital_human.services.digital_human import DigitalHuman
from src.app.phone.services.phone_cam import PhoneCam
from src.app.sessions.services.session_service import tracker as session_tracker

LOG_LIMIT = 500


def _tts_fingerprint(cfg: Any) -> str:
    """TTS 那段配置的指纹：只有它真变了才值得让播报队列重排。

    TTS 相关的一共三块（顶层的启用/模式/当前服务/音色/预取，加上服务商参数与通道池），
    其它段（画面、礼物、话术……）改一下不该把整队音频重新合成一遍。
    """
    tts = getattr(cfg, "tts", None)
    if tts is None:
        return ""
    dump = getattr(tts, "model_dump", None)
    if callable(dump):
        try:
            return repr(dump(mode="json"))
        except Exception:  # noqa: BLE001 - 指纹算不出来就当没变
            return ""
    return repr(getattr(tts, "__dict__", tts))


class Runtime:
    def __init__(self) -> None:
        self.cfg: AppConfig = get_config()
        # 第四步全局调度器控制面：worker 注册中心（TTS / 数字人数据面横向扩）与
        # 内容寻址共享缓存。两者都只是记账，没有它们本机链路照旧能跑。
        self.registry = WorkerRegistry()
        self.cache_store = CacheStore()
        # 默认素材不在这里铺：这时数据库还没 bootstrap，先写会把用户的
        # 老 txt 挡在迁移之外。铺默认值统一放到 lifespan 里 bootstrap 之后。
        self.tts = TTSManager(self.cfg)
        self.player = AudioPlayer()
        self.mic = mic
        # 麦克风录音（克隆管理页的「录制声音」）：一次只录一条，录完交给 audio 域写进音色目录
        self.recorder = VoiceRecorder()
        self.video = VideoSync(self.cfg)
        # 数字人（LiveTalking）：播报的音频交给它出声，本机播放器让开。配置关着时它什么都不做。
        self.digital = DigitalHuman(self.cfg, self.tts, self.video)
        attach_registry = getattr(self.digital, "set_worker_registry", None)
        if callable(attach_registry):
            attach_registry(self.registry)
        # 反过来挂一份：视频要占画面时先让数字人让位（VideoSync._yield_digital 用它）
        self.video.digital = self.digital
        # 手机摄像头（2026-12 扫码直连）：手机页跑在一个**独立**的 https 小服务上
        # （主服务只绑回环、也不该开给局域网），帧由它转成 /api/phone/stream 的 MJPEG。
        # 反向挂给 video：wall_state 要带一份 phone 状态给绿幕窗口，canvasLayers 里
        # 手机素材的取流地址也由 VideoSync 拼（它才知道哪些图层上播）。
        self.phone = PhoneCam(self.cfg)
        self.video.phone = self.phone
        self.ai = AIClient(self.cfg)
        self.broadcaster = Broadcaster(self.cfg, self.tts, self.player, self.video, self.mic,
                                       dh=self.digital)
        self.broadcaster.registry = self.registry
        self.broadcaster.cache_store = self.cache_store
        self.tasks = TaskEngine(self.cfg, self.ai, self.broadcaster, video=self.video)
        self.sources = SourceManager(self.cfg, self.on_event)
        self.script = ScriptLoop(self.cfg, self.ai, self.broadcaster, self.tts)
        # 直播场次：开始监听 / 开始播报时开一场，停止或退出时结束（系统设置 › 直播场次）
        self.sessions = session_tracker
        # 上一次「停止播报」时话术轮播是否开着：暂停 → 继续时把它接回来，
        # 但「开始播报」本身不去主动打开轮播（2026-12 用户要求，见 start_broadcast）
        self._script_resume = False
        # 扫码登录中心：抖音/视频号/B站/淘宝/美团共用一套，cookie 落 config.sources.<平台>
        self.cookies = PlatformLogin(
            lambda: self.cfg,
            save=lambda: save_config(self.cfg),
            publish=bus.publish,
        )
        self.started_at = time.time()
        self._logs: deque[dict[str, Any]] = deque(maxlen=LOG_LIMIT)
        self._started = False

    # ── 生命周期 ──
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        # 上次崩溃 / 强退留下的「进行中」场次先收尾，免得新的一场和旧的并在一起
        self.sessions.boot()
        self._refresh_mic()
        # 这里不再自动开播，界面上那个「启动后自动播报」复选也早就去掉了（2026-12 用户要求）。
        # 主播点顶栏「开始播报」只起播报器与回复任务；话术轮播要「实时话术 › 轮播控制 › 启动」
        # 开着（realtime_script.auto_start）才会在开播时起来，或者中控台暂停 → 继续接回。
        # 画布里已经有手机摄像头素材（上次关软件前摆好了）：顺手把那个 https 小服务拉起来，
        # 不然绿幕窗口里这一层永远是「等待手机画面」。没这个素材就一个端口都不占。
        try:
            await self.phone.start_if_used(self.video.has_phone_layer())
        except Exception as exc:  # pragma: no cover - 起不来只影响这一路素材
            logger.debug("启动手机摄像头连接服务失败（忽略）：{}", exc)
        logger.info("运行期已就绪（版本 {}）", APP_VERSION)

    async def stop(self) -> None:
        await self.cookies.stop_all()
        self.sessions.end("程序退出")
        await self.stop_broadcast()
        await self.sources.stop()
        await self.video.stop()
        await self.phone.stop()
        await self.script.stop()
        await self.digital.close()
        await self.tts.close()
        self.recorder.cancel()
        self.mic.stop()
        self._started = False
        logger.info("运行期已停止")

    # ── 配置 ──
    def _propagate_config(self, cfg: AppConfig) -> None:
        """把配置对象下发到所有部件，并补齐关键词规则兜底。

        部件都持有同一份 cfg 引用（reload_config 也是就地刷新），所以这里只需要
        逐个赋值；个别部件的 setter 异常不能打断整个下发流程。
        """
        for part in (self.tts, self.ai, self.broadcaster, self.tasks, self.sources,
                     self.script, self.video, self.digital, self.phone):
            try:
                part.cfg = cfg
            except Exception:  # pragma: no cover
                pass
        try:
            self.sources.apply_config(cfg)
        except Exception:  # pragma: no cover - 配置下发不能影响保存
            pass
        cfg.keyword_rules = list(cfg.keyword_rules) or keyword_rules()

    def apply_config(self, cfg: AppConfig) -> AppConfig:
        """整份配置下发到每个部件；写盘由 save_config 统一负责。"""
        old_tts = _tts_fingerprint(self.cfg)
        self.cfg = cfg
        self._propagate_config(cfg)
        save_config(cfg)
        self._refresh_mic()
        self._sync_tts(old_tts)
        bus.publish({"type": "config_updated"})
        logger.info("配置已更新并保存")
        return self.cfg

    def reload_config(self) -> AppConfig:
        """从本地数据库重读配置（备份还原后用）：就地刷新，不写盘、不换对象。"""
        old_tts = _tts_fingerprint(self.cfg)
        cfg = reload_config(self.cfg)
        self._propagate_config(cfg)
        self._refresh_mic()
        self._sync_tts(old_tts)
        bus.publish({"type": "config_updated"})
        return cfg

    def _sync_tts(self, old_tts: str) -> None:
        """TTS 那段配置真的变了，才让播报队列重排。

        每次保存配置都会走到这里（界面上改一下画面尺寸也算），而重排会把队列条目的
        通道绑定和已合成音频全清掉——白改的配置不该让整队重新合成一遍，所以先比指纹。
        """
        if _tts_fingerprint(self.cfg) == old_tts:
            return
        refresh = getattr(self.broadcaster, "refresh_tts", None)
        if not callable(refresh):
            return
        try:
            refresh()
        except Exception:  # noqa: BLE001 - 配置保存不能因为重排失败而报错
            logger.warning("TTS 配置变了，重排待播队列失败", exc_info=True)

    def rearm_mic(self) -> None:
        """录音结束后把音频回避的麦克风监视器放回去。

        录音前 audio 域会先 mic.stop() 让出设备（有些驱动同一块声卡只让开一路），
        录完调这里恢复。别在调用方直接写 runtime._refresh_mic()：那是私有方法，
        将来改名会静默漏掉这条恢复路径。
        """
        self._refresh_mic()

    def _refresh_mic(self) -> None:
        conf = self.cfg.audio.duck
        if not conf.enabled:
            if self.mic.running:
                self.mic.stop()
            return
        if self.mic.running:
            return
        # 刚失败过就别再试：resolve_input_device() 会同步枚举设备，每次保存配置都扫一遍
        # 会把事件循环卡住（设备多 / 驱动异常时尤其明显）。
        if not self.mic.can_retry():
            return
        # 配置里可能是 "default"、序号或设备名；解析不了就交给监视器自己挑一个可用的。
        self.mic.start(resolve_input_device(self.cfg.audio.input_device))

    # ── 事件 ──
    async def on_event(self, event: LiveEvent) -> None:
        # 平台的「安全提示 / 直播间公告」会伪装成一条普通聊天（抖音那条观众栏显示
        # 「观众」的长段《欢迎来到直播间……》就是），过滤只在这一处做：往下走会同时
        # 占一行实时消息流、还触发 AI 回复。所有源（协议 / 网页 / Hook / 外部推送 /
        # 演示数据）都经过 on_event，所以一处判断覆盖全部平台。
        if event.kind in (CHAT, EMOJI) and notice_filter.is_system_notice(event.content, event.user):
            logger.debug(
                "丢弃系统提示：{} | {}",
                notice_filter.drop_reason(event.content, event.user),
                (event.content or "")[:60],
            )
            return
        # 内容 / 用户名过滤规则不只管「不回复」，也要让这条弹幕从实时消息流里消失。
        # 规则和任务引擎共用 filters.event_filter_reason()；这里只拦下发，历史 / 统计仍由
        # tasks.handle() 照常落库、记 filtered_* 计数，所以任务引擎那边不要删。
        reason = flt.event_filter_reason(getattr(self.cfg, "ai_reply", None),
                                        event.kind, event.content, event.user)
        if reason:
            logger.debug(
                "实时消息流已过滤（{}）：{} | {}",
                reason,
                event.user or "-",
                (event.content or "")[:60],
            )
        else:
            bus.publish({"type": "event", "event": event.to_dict()})
        await self.tasks.handle(event)

    async def push_event(self, event: LiveEvent) -> None:
        """外部抓取程序推进来的消息，直接进任务引擎。"""
        await self.on_event(event)

    # ── Cookie 抓取 ──
    # 手工粘贴的 Cookie 统一走 cookies.save()（app/sources/views.py 的两个 save 路由），
    # 失败原因要能回给界面，所以这里不再保留那个「吞掉 ValueError 只打 warning」的私有钩子。

    # ── 直播源 ──
    async def start_source(self, name: str | None = None) -> dict[str, Any]:
        # 先清在线人数：新源（尤其协议直连）可能要很久才发统计，甚至永远不发，
        # 不清就会把上一条源的数字当成这场直播的人数（界面「观看 / 在线」+ {在线人数} 变量）。
        self.tasks.reset_viewers()
        status = await self.sources.start(name)
        bus.publish({"type": "source", "status": status})
        if status.get("running"):
            label = str(status.get("label") or name or "")
            self.sessions.ensure(source=str(status.get("name") or name or ""),
                                 source_name=label, trigger="source")
            self.sessions.note("开始监听", label)
        return status

    async def stop_source(self) -> dict[str, Any]:
        status = await self.sources.stop()
        self.tasks.reset_viewers()
        bus.publish({"type": "source", "status": status})
        self.sessions.note("停止监听")
        if not self.broadcasting:
            self.sessions.end("停止监听")
        return status

    # ── 播报 ──
    async def start_broadcast(self, mode: str = "audio") -> dict[str, Any]:
        """「开始播报」只开出声通道：播报器 + 任务引擎（互动回复 / 定时插播）。

        话术轮播不在这里自动打开——2026-12 用户反馈：点顶栏「开始播报」把「音频话术 ›
        开始轮播当前文件」也一起点亮了，那不是他想要的。现在只有「实时话术 › 轮播控制 ›
        启动」（realtime_script.auto_start）开着时，开播才按上次的来源把轮播池跑起来。

        唯一例外是「中控台暂停 → 继续」：暂停前轮播开着，继续播报时把它接回来（_script_resume），
        否则在「直播中控台」点一次暂停，轮播就再也回不来了。这个标记只由「暂停播放」
        （/broadcast/stop {keepScript:true}）写，顶栏「停止直播」等真停入口不会写
        （见 stop_broadcast）。接不回来只记日志，不让按钮报错。
        """
        # 2026-12 用户：「开启启动视频直播，点击开始直播就是视频直播，不开启就是语音直播」——
        # 播报模式直接按入口传入的 mode 走，不再看画布上有没有数字人素材 / 是否启用数字人而偷偷降成 audio。
        mode = "video" if str(mode).lower() == "video" else "audio"
        # 音频 / 视频两条队列互斥：切模式时先把上一条彻底停掉（真停，不记轮播），
        # 别把上一条「暂停前轮播开着」带到新模式里（否则开视频会把音频轮播接回来）。
        if self.broadcaster.running and self.broadcaster.mode != mode:
            await self.stop_broadcast()
            self._script_resume = False
        await self.broadcaster.start(mode)
        await self.tasks.start()
        # 没有直播源时也算一场（类型记「本地」）；有源就沿用源那场的类型，不重复开
        src = self.sources.status()
        running = bool(src.get("running"))
        self.sessions.ensure(
            source=str(src.get("name") or "local") if running else "local",
            source_name=str(src.get("label") or "") if running else "本地",
            trigger="broadcast",
        )
        self.sessions.note("开始" + ("视频播报" if mode == "video" else "音频播报"), "播报器 + 回复任务")
        bus.publish({"type": "broadcast", "running": True})
        # 2026-11-29 用户：界面「开播自动轮播」打开时，开播就把轮播池跑起来（只是标注意图，
        # 打开开关本身不播报）。没有内容 / 没开这个开关，维持原来的「要另点开始轮播」。
        if not self._script_resume and bool(getattr(self.cfg.realtime_script, "auto_start", False)):
            try:
                await self._start_script_remembered()
            except RuntimeError as exc:
                logger.info("开播自动轮播没起来（没有话术内容）：{}", exc)
            except Exception as exc:  # noqa: BLE001 - 自动接回失败不许挡住开播
                logger.warning("开播自动轮播失败：{}", exc)
            else:
                logger.info("开播自动轮播已启动")
            return self.status()
        if not self._script_resume:
            logger.info("开始播报（播报器 + 回复任务）；实时话术轮播未启动")
            return self.status()
        self._script_resume = False
        try:
            await self._start_script_remembered()
        except RuntimeError as exc:
            # 没有话术内容（ScriptLoop.start 用 RuntimeError 表达），只说明不报警
            logger.info("继续播报，但没有接回话术轮播：{}", exc)
        except Exception as exc:
            logger.warning("继续播报成功，但接回话术轮播失败：{}", exc)
        else:
            logger.info("继续播报（播报器 + 话术轮播）")
        return self.status()

    async def stop_broadcast(self, keep_script: bool = False) -> dict[str, Any]:
        """停止播报，顺便决定「下次开播要不要把话术轮播接回来」。

        keep_script 只有「中控台 › 暂停播放」传 True：那只是暂停，点「继续播放」时
        把暂停前开着的轮播接回来。**其它入口（顶栏「停止直播」、画面窗口关掉、
        退出登录、音频 / 视频切换）都是真停，一律不记**——2026-12-04 用户反馈：
        「没启动实时话术轮播池，点开播，却还是把实时话术播出去了」。根因就是以前
        不管从哪停都记 _script_resume，下一次开播自动把上一场的轮播接回来，
        跟「启动」开关（realtime_script.auto_start）完全无关。
        """
        # 先记住轮播状态，再停：只有「暂停」且音频模式才保留接回资格；
        # 视频模式不接管音频轮播，切回来时也不该自己跑。
        mode = self.broadcaster.mode
        self._script_resume = bool(
            keep_script
            and mode != "video"
            and bool(getattr(self.script, "running", False))
        )
        await self.script.stop()
        await self.tasks.stop()
        await self.broadcaster.stop()
        bus.publish({"type": "broadcast", "running": False})
        self.sessions.note("停止" + ("视频播报" if mode == "video" else "音频播报"))
        if not self.sources.status().get("running"):
            self.sessions.end("停止播报")
        logger.info("停止播报")
        return self.status()

    @property
    def broadcasting(self) -> bool:
        return self.broadcaster.running

    # ── 话术循环 ──
    async def _start_script_remembered(self) -> None:
        """按「上次用的取材来源」起轮播（开播自动轮播 / 暂停→继续都走这里）。

        来源记在 realtime_script.source（/script/start 落盘）。auto 现在等于
        「轮播池优先」（set_source 里解析：池子里有内容就直接按 pool 起），所以
        用户在轮播池里改好的话术一定播得到。记住的来源没有内容（比如轮播池被清空）
        就退回 auto 再起一次，免得界面上明明有别的話术却一条都不播。
        """
        wanted = str(getattr(self.cfg.realtime_script, "source", "") or "").strip()
        applied = self.script.set_source(wanted)
        try:
            await self.start_script()
        except RuntimeError:
            if applied == "auto":
                raise
            logger.info("取材来源「{}」没有内容，退回自动来源再起一次", applied)
            self.script.set_source("auto")
            await self.start_script()

    async def start_script(self) -> dict[str, Any]:
        if not self.broadcaster.running:
            await self.broadcaster.start()
        await self.script.start()
        bus.publish({"type": "script", "status": self.script.status()})
        return self.script.status()

    async def stop_script(self) -> dict[str, Any]:
        await self.script.stop()
        bus.publish({"type": "script", "status": self.script.status()})
        return self.script.status()

    async def test_speak(self, text: str, category: str = "test") -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "内容为空"}
        ok = await self.broadcaster.enqueue(Outbound(category=category, text=text, source="test"), force=True)
        return {"ok": ok, "queued": ok}

    async def stop_audio(self) -> dict[str, Any]:
        """掐掉现在正在响的那一段声音：不清队列、不关轮播，队列里剩下的照旧往下播。

        返回 stopped / current 是给界面说实话用的：没有声音在播时点「停止当前声音」
        本来就不会有任何效果，以前一律回 ok=True，界面只能假装「已停止」。
        """
        was = self.player.playing
        name = self.player.current
        self.player.stop()
        # 数字人那条链路不经过 player：顺手让它闭嘴，否则点了「停止当前声音」画面还在动嘴
        await self.digital.interrupt()
        return {"ok": True, "stopped": was, "current": name}

    # ── 设备 ──
    def devices(self) -> dict[str, Any]:
        try:
            items = list_devices()
        except Exception as exc:
            return {"ok": False, "error": str(exc), "outputs": [], "inputs": []}
        outputs = [d for d in items if (d.get("max_output_channels") or 0) > 0]
        inputs = [d for d in items if (d.get("max_input_channels") or 0) > 0]
        return {"ok": True, "outputs": outputs, "inputs": inputs, "all": items}

    # ── 状态 ──
    def drop_stats(self, light: bool = True) -> dict[str, Any]:
        """三层队列的丢弃计数：消息总线 / 播报队列 / 后台写库。

        light=True 只回「丢了没有」的计数（心跳每 3 秒一次，别把不断变化的 published /
        queued 也塞进去，否则心跳响应永远在变、前端又得整份替换）；light=False 给
        /status 回完整快照，排查「少消息」时能分清是哪个环节丢的。
        """
        from src.core import db as db_module

        if light:
            writer = db_module.writer_status()
            return {
                "bus": {"dropped": int(bus.dropped)},
                "broadcast": {"dropped": int(self.broadcaster.dropped)},
                "db": {"dropped": int(writer.get("dropped", 0)),
                       "failed": int(writer.get("failed", 0))},
            }
        return {
            "bus": bus.status(),
            "broadcast": {"dropped": int(self.broadcaster.dropped)},
            "db": db_module.writer_status(),
        }

    def scheduler_status(self, light: bool = True) -> dict[str, Any]:
        """跨主机全局调度器的可观测快照：worker、分阶段延迟、缓存命中、丢弃。"""
        snap = self.registry.snapshot()
        tts_cache = {}
        try:
            fn = getattr(self.tts, "cache_hit_stats", None)
            if callable(fn):
                tts_cache = fn()
        except Exception:  # noqa: BLE001
            tts_cache = {}
        digital_preset = {}
        try:
            fn = getattr(self.digital, "preset_stats", None)
            if callable(fn):
                digital_preset = fn()
        except Exception:  # noqa: BLE001
            digital_preset = {}
        dropped = int(getattr(self.broadcaster, "dropped", 0) or 0)
        played = int(getattr(self.broadcaster, "played", 0) or 0)
        base: dict[str, Any] = {
            "workerCount": int(snap.get("count", 0) or 0),
            "workersByKind": {k: len(v) for k, v in (snap.get("byKind") or {}).items()},
            "ttsCache": tts_cache,
            "digitalPreset": digital_preset,
            "dropped": dropped,
            "played": played,
            "dropRate": round(dropped / (dropped + played), 4) if (dropped + played) else 0.0,
            "queueSize": int(getattr(self.broadcaster, "queue_size", 0) or 0),
        }
        if light:
            return base
        base.update({
            "ok": True,
            "workers": snap,
            "metrics": metrics.snapshot(),
            "cache": {
                "shared": self.cache_store.stats(),
                "tts": tts_cache,
                "digital": digital_preset,
            },
        })
        return base

    def status(self) -> dict[str, Any]:
        # 这两份以前在同一个 return 里各算两三次（resolved() 每次都要按配置挑通道、
        # broadcaster.status() 要排整堆）：拼一次就够，/status 是界面切页时真会调的接口。
        broadcaster = self.broadcaster.status()
        resolved = self.cfg.ai.resolved()
        return {
            "version": APP_VERSION,
            "uptime": round(time.time() - self.started_at, 1),
            "broadcasting": self.broadcaster.running,
            "broadcaster": broadcaster,
            "script": self.script.status(),
            "source": self.sources.status(),
            "tasks": self.tasks.stats(),
            "drops": self.drop_stats(light=False),
            "scheduler": self.scheduler_status(light=True),
            "tts": self.tts.status(),
            "ai": {
                "provider": self.cfg.ai.current_model,
                "model": (resolved.model if resolved else ""),
                "replyEnabled": bool(self.cfg.ai_reply.enabled),
                "hasKey": bool(resolved.api_key if resolved else ""),
            },
            "video": self.video.status(),
            "digital": self.digital.snapshot(),
            "mic": self.mic.status(),
            "devices": {"output": self.cfg.audio.output_device, "input": self.cfg.audio.input_device},
            "playing": self.player.playing,          # 现在有没有声音在响（顶栏喇叭图标靠它变灰 / 说清状态）
            "currentAudio": self.player.current,     # 正在播的文件名
            "queueSize": broadcaster["queueSize"],
        }

    # ── 日志 ──
    def push_log(self, message: str) -> None:
        record = {"ts": time.time(), "time": time.strftime("%H:%M:%S"), "message": message}
        self._logs.append(record)

    def log_tail(self, limit: int = 200) -> list[dict[str, Any]]:
        return list(self._logs)[-max(1, limit):]

    def clear_logs(self) -> None:
        self._logs.clear()


runtime = Runtime()


def install_log_sink(rt: Runtime | None = None) -> int:
    """把 loguru 的日志接进环形缓冲，界面「日志」页直接读它。"""
    target = rt or runtime

    def _sink(message) -> None:
        try:
            record = message.record
            target.push_log(f"{record['level'].name} | {record['message']}")
        except Exception:
            pass

    return logger.add(_sink, level="INFO", enqueue=False, format="{message}")