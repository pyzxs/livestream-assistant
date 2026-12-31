# -*- coding: UTF-8 -*-
"""音画同步（绿幕画面）。

思路与同类直播助手一致：把「变量 → 视频文件夹」的对应关系配好，播报某个用户名 / 某个商品时，
从对应文件夹里挑一段视频交给**绿幕播放窗口**（外壳开的无边框子窗口，页面由 /wall 提供）播放，
主播用直播伴侣「窗口捕获」+ 色度抠像就能只留人。

这里只负责挑片、记录「现在放哪一段」并通过事件总线通知窗口（bus 的 {"type": "video"}），
真正的解码交给窗口里的 <video>：音画都由播报驱动，不会再出现外挂 ffplay 的双时钟漂移。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from loguru import logger

from src.app.phone.const import PHONE_STREAM_PATH
from src.app.video.services.video_assets import (
    BACKGROUND_EXTS, BACKGROUND_MODE_LABEL, BACKGROUND_MODES, BACKGROUND_PRESETS,
    CANVAS_RATIOS, HEX_COLOR, MAX_BACKGROUND_BYTES, MAX_VIDEO_BYTES, NAMED_VARIABLES,
    ONCE_NO_WALL_TIMEOUT, ONCE_WAIT_TIMEOUT, SCENE_PREFIX, SLIDE_TRANS_KEYS,
    VIDEO_EXTS, WALL_BACKGROUND_PATH, WALL_MEDIA_PATH, _capture_rect, _safe_int,
    _slide_int, _video_frame_mode, background_color, background_file, background_mode,
    create_folder, delete_video, folder_dir, list_folders, list_image_files, list_video_files,
    list_videos, media_file, mentions, named_value, normalize_rotation, ratio_key_for,
    resolve_video, save_background, save_video, video_rel_in_video_dir,
)
from src.config import VIDEO_CACHE_DIR, VIDEO_DIR, VideoSyncConfig
from src.config.models import video_frame_override, video_transition_key
from src.core.events import bus

class VideoSync:
    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self._playing = False
        self._current = ""      # 窗口标题 / 界面显示的片名
        self._rel = ""          # 相对 data/视频 的路径，绿幕窗口靠它取流
        # 这条片是谁的：video = 关键词 / 话术挂的视频素材，digital = 数字人自己的预合成片。
        # 绿幕窗口靠它决定「声音算数字人的还是算素材的」（音量各走各的，见 wall.js apply()）。
        self._source = ""
        self._loop = True
        # 下一条视频动作自己的显示方式 / 入场转场：调用方先 set_next_video_look()，play() 消费。
        # 显式 setter 而不是给 play() 加参数：测试里的假视频只实现 play(video, loop, source)，
        # 老脚本 / 数字人 / 事件视频不走 setter，play() 时自动回默认（跟随全局 / 直接切）。
        self._next_look_frame = ""
        self._next_look_trans = "none"
        self._queue_video_frame = ""
        self._queue_video_trans = "none"
        self._seq = 0           # 每次起播 +1：窗口只认这个序号，换片就换源
        self._started_at = 0.0
        self._index: dict[str, int] = {}
        self._error = ""
        self._plays = 0
        # 绿幕窗口的最近一次心跳（wall.js 每 3 秒打一次 /status/light?wall=1）。
        # 队列视频靠它判断窗口在不在：不在就别空等 ended（见 wall_online / 播报队列的超时选择）。
        self._wall_seen = 0.0
        # 窗口被收起（Electron hide）时页面心跳带 hidden=1：窗口还在，但放视频没有画面。
        # 队列视频据此快速失败 / 不直接开播，别再对着藏着的窗口空等 180 秒（2026-12-23）。
        self._wall_hidden = False
        # 队列里的视频条目等它播完：绿幕窗口对非循环视频触发 ended → /api/video/stop → set
        self._done = asyncio.Event()
        self._done.set()
        # 非循环视频的兜底收尾任务（见 _watch_once）：换片 / 收画面之后自己退出
        self._once_tasks: set[asyncio.Task] = set()
        # 数字人（runtime 建好 DigitalHuman 后注入）：视频要占画面时先把它打断。
        # 用「注入」而不是在 __init__ 里建，是因为 DigitalHuman 反过来还要拿 self.video，
        # 两个对象互相引用，先把 VideoSync 造出来、再挂回去最省事。
        self.digital: Any = None
        # 播报队列注入的探测：下一个要播的是不是视频。绿幕窗口据此在两条视频之间保留
        # 上一帧（2026-12-25 用户：每条关键词 / 礼物视频之间都闪一下初始画面）。
        self._queue_next_video_probe: Any = None
        # 分通道推送用：上一次发出去的布局 / 播放计划版本（没变就别重复发全量）
        self._last_layout_sent = ""
        self._last_playback_sent = ""

    def set_queue_next_video_probe(self, probe: Any) -> None:
        """让播报队列告诉窗口「下一个还是视频」（Broadcaster.queue_next_is_video）。"""
        self._queue_next_video_probe = probe

    def set_next_video_look(self, video_frame: Any = "", video_trans: Any = "none") -> None:
        """告诉视频服务：下一条 play() 用哪种画面摆法 / 入场转场。

        video_frame："" = 跟随全局 video_sync.video_frame；full / contain / avatar 为覆盖。
        video_trans：视频动作自己的入场转场 key（none = 直接切，见 VIDEO_TRANS_KEYS）。
        由关键词 / 礼物动作在播放前设置；脚本 / 数字人 / 事件视频不调它，play() 自动用默认值。
        """
        self._next_look_frame = video_frame_override(video_frame)
        self._next_look_trans = video_transition_key(video_trans)

    def _queue_next_video(self) -> bool:
        probe = getattr(self, "_queue_next_video_probe", None)
        if probe is None:
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - 探测失败按「没有」处理
            return False

    @property
    def cfg(self) -> Any:
        return self._cfg

    @cfg.setter
    def cfg(self, value: Any) -> None:
        self._cfg = value
        # 画布派生数据（图层 / 构图 / 场景表 / 预热图）只跟配置有关：整份配置一换就作废。
        # 见 _canvas_state（绿幕窗口每 3 秒心跳都读 wall_state，不做缓存就是每拍几十次 stat）。
        self._canvas_cache = None

    @property
    def conf(self) -> VideoSyncConfig:
        return self.cfg.video_sync

    # ── 挑片 ──
    def pick(self, context: dict[str, Any] | None = None,
             variables: list[str] | None = None, text: str = "") -> Path | None:
        """按规则挑一个视频。

        三种触发方式，优先级从高到低：
        1. variables：话术里出现的 {变量名}（播报前被抽出来塞进 meta["video_vars"]），
           只要有同名规则就直接播它的文件夹 —— 「念到这句就切画面」；
        2. context：变量名是 用户名 / 礼物名 这类「有值」的变量（弹幕事件带了真实值），
           用值去文件夹里匹配（先同名，再按子目录/文件名包含）；
        3. text：这条播报是被哪条弹幕激发的（meta["message"]），弹幕正文里点了变量名也算
           —— 主播自己在直播间发一条「视频」就能看到画面，不必先去改话术。
        """
        if not self.conf.enabled:
            return None
        wanted = {str(v).strip() for v in (variables or []) if str(v).strip()}
        if wanted:
            for rule in self.conf.rules:
                if not rule.variable or not rule.folder:
                    continue
                if rule.variable.strip() in wanted:
                    return self._choose(rule, "")
            return None
        context = context or {}
        for rule in self.conf.rules:
            if not rule.variable or not rule.folder:
                continue
            value = named_value(rule.variable, context)
            if not value:
                continue
            picked = self._choose(rule, value)
            if picked is not None:
                return picked
        body = str(text or "").strip()
        if body:
            for rule in self.conf.rules:
                if not rule.variable or not rule.folder:
                    continue
                if mentions(rule.variable, body):
                    picked = self._choose(rule, "")
                    if picked is not None:
                        return picked
        return None

    def _choose(self, rule, value: str) -> Path | None:
        """按规则选一个视频文件：顺序取下一个 / 随机取一个。"""
        videos = self._match(rule.folder, value)
        if not videos:
            return None
        if rule.mode == "sequential":
            idx = self._index.get(rule.folder, 0) % len(videos)
            self._index[rule.folder] = idx + 1
            return videos[idx]
        return random.choice(videos)

    def _match(self, folder: str, value: str) -> list[Path]:
        """先找同名视频，再找同名子目录（礼物/小星星/*.mp4），最后退回整个文件夹。"""
        videos = list_videos(folder)
        if not value:
            return videos
        exact = [p for p in videos if p.stem == value]
        if exact:
            return exact
        by_dir = [p for p in videos if value in p.parent.name]
        if by_dir:
            return by_dir
        named = [p for p in videos if value in p.stem]
        return named or videos

    # ── 播放 ──
    def _relative(self, video: Path) -> str:
        """视频相对 data 的取流路径（绿幕窗口按这个路径取流）；不在目录里返回空串。

        - 普通视频素材：相对 data/视频 的路径（保持老口径）；
        - 数字人预合成片（data/cache/video）：加 cache/ 前缀，media_file 认这个前缀。
        """
        try:
            target = Path(video).resolve()
        except OSError:
            return ""
        if target.suffix.lower() not in VIDEO_EXTS or not target.is_file():
            return ""
        for root, prefix in ((VIDEO_DIR.resolve(), ""), (VIDEO_CACHE_DIR.resolve(), "cache/")):
            if root == target or root in target.parents:
                return prefix + target.relative_to(root).as_posix()
        return ""

    async def play(self, video: Path | None, loop: bool | None = None,
                   source: str = "video") -> bool:
        """让绿幕窗口放一段视频：只改状态 + 通知窗口，解码在浏览器里做。

        source 只有两档，决定要不要让数字人让位：
        - "video"（默认）：关键词挂的视频 / 话术里的视频台词 —— 画面是「别人的视频」，
          先让数字人闭嘴（LiveTalking /interrupt_talk），整块绿幕给它；
        - "digital"：数字人自己预合成的 mp4（DigitalHuman.say() 传进来），那本来就是数字人
          在说话，不能反过来把它打断，所以跳过让位。
        """
        if video is None:
            return False
        if loop is None:
            loop = bool(getattr(self.conf, "loop_video", True))
        rel = self._relative(video)
        if not rel:
            self._error = "视频不在 data/视频 目录下（或不是视频文件）：%s" % video
            logger.warning(self._error)
            return False
        self._error = ""
        self._current = Path(video).name
        self._rel = rel
        self._source = "digital" if str(source or "").strip() == "digital" else "video"
        self._loop = bool(loop)
        # 消费「下一条视频的显示方式 / 转场」：每条 play() 都从头定，不会把上一条的覆盖带到下一条。
        self._queue_video_frame = getattr(self, "_next_look_frame", "") or ""
        self._queue_video_trans = getattr(self, "_next_look_trans", "none") or "none"
        self._next_look_frame = ""
        self._next_look_trans = "none"
        self._seq += 1
        seq = self._seq          # 这一段自己的序号：await 期间可能又换片，收尾只能认这一个
        self._plays += 1
        self._playing = True
        self._done.clear()
        self._started_at = time.time()
        logger.info("音画同步播放 {}（播放音量 {:.2f}，{}，来源 {}）", self._current, self._play_volume(),
                    "循环" if self._loop else "放一遍", source)
        self._publish()
        await self._yield_digital(source)
        # 「放一遍」的视频挂一个兜底收尾：窗口正常时 ended 会自己 POST /api/video/stop，
        # 这里只兜「窗口没开 / 被藏起来 / 那次 ended 没收到」——否则状态一直停在播放中，
        # 下次打开窗口又把上一段（比如打赏的跳舞视频）放出来，而不是画布上的场景。
        if not loop:
            self._watch_once(seq)
        return True

    def _watch_once(self, seq: int) -> None:
        """给这一段「只放一遍」的视频挂个收尾任务（seq 用来认「还是不是我那一段」）。"""
        # await 期间已经换片 / 已经收画面：这一段不是当前画面，不用管
        if seq != self._seq or not self._playing:
            return
        limit = ONCE_WAIT_TIMEOUT if self.wall_online() else ONCE_NO_WALL_TIMEOUT
        try:
            task = asyncio.create_task(self._settle_once(seq, limit), name="video-once-settle")
        except RuntimeError:  # pragma: no cover - 没有事件循环（同步调用 / 单元测试）
            return
        self._once_tasks.add(task)
        task.add_done_callback(self._once_tasks.discard)

    async def _settle_once(self, seq: int, timeout: float) -> None:
        """等这一段播完就收画面；期间换片了就不许它去停新的那一段。

        每秒查一次而不是直接 await 一个大超时：换片时 _done 会被 clear()，只等它的话
        旧任务要挂到超时才退；每秒看一眼 seq / _playing 就能马上收工。
        """
        deadline = time.monotonic() + max(1.0, float(timeout))
        while True:
            if self._seq != seq or not self._playing:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self._done.wait(), timeout=min(1.0, remaining))
                break
            except asyncio.TimeoutError:
                continue
        if self._seq != seq or not self._playing:
            return
        logger.info("「放一遍」的视频到点收画面（{} 秒内没等到结束）：{}",
                    int(timeout), self._current)
        await self.stop()

    async def _yield_digital(self, source: str) -> None:
        """视频占了画面：让数字人先闭嘴（LiveTalking /interrupt_talk，画面回 idle）。

        只打断「正在念的这一句」，**不关会话、不关绿幕窗口**：视频放完数字人接着待机，
        下一条播报照常投给它（会话 id 还在）。LiveTalking 掉线 / 没会话时静默跳过 ——
        数字人出问题不该把视频画面一起卡住。
        """
        if source == "digital":
            return
        digital = self.digital
        if digital is None or not bool(getattr(digital, "enabled", False)):
            return
        # 2026-12-03：原来这里有一个 digital_human.pause_during_video 开关，可关掉只会让数字人
        # 「白吃 GPU 被视频盖住」，用户要求连配置带代码一起删——现在视频占画面一律让位。
        try:
            await digital.hush()
            logger.info("视频占画面：已让数字人让位（口播打断，画面回待机）")
        except Exception as exc:  # noqa: BLE001
            logger.debug("让数字人让位失败（继续放视频）：{}", exc)

    def note_wall_seen(self, hidden: bool = False) -> None:
        """真正的绿幕窗口每次心跳打卡（/status/light?wall=1 调用）。

        hidden=True：窗口被收起（页面心跳带 hidden=1），它还在心跳、
        但视频不会起播（wall.js 的 WALL_HIDDEN 会把播放按下）。queue 视频据此知道
        「现在放不出画面」，别等 180 秒超时（见 wall_visible）。

        画布 / 数字人管理里嵌的预览 iframe 也跑同一份 wall.js，但它们是 ?preview=1 /
        ?only=dh / solo，不带 wall=1（见 wall.js 的 pollPulse）——不能算「窗口开着」，
        否则窗口关着时 wall_online() 仍为真，队列会空等、开窗还会补出上一段视频。
        """
        self._wall_seen = time.time()
        self._wall_hidden = bool(hidden)

    def wall_online(self, within: float = 15.0) -> bool:
        """绿幕窗口最近是否还连着：3 秒一轮心跳，容忍 15 秒内丢几次。"""
        if not self._wall_seen:
            return False
        return (time.time() - self._wall_seen) <= max(1.0, float(within))

    def wall_visible(self, within: float = 15.0) -> bool:
        """绿幕窗口在不在、且此刻是露出来的（能显示队列视频）。"""
        return self.wall_online(within) and not bool(self._wall_hidden)

    @property
    def playing(self) -> bool:
        """现在是不是真的在放（有片子、并且没被停）。"""
        return bool(self._playing and self._rel)

    @property
    def source(self) -> str:
        """这段视频是谁要放的：video（关键词 / 礼物 / 场景）或 digital（数字人自己的缓存片）。"""
        return str(self._source or "").strip() or "video"

    async def wait_done(self, timeout: float = 180.0) -> bool:
        """等这段视频播完（窗口 ended → /api/video/stop）。超时返回 False。"""
        try:
            await asyncio.wait_for(self._done.wait(), timeout=max(1.0, float(timeout)))
            return True
        except asyncio.TimeoutError:
            logger.warning("等待视频播完超时（{} 秒），强制收画面", timeout)
            return False

    async def stop(self) -> None:
        """收画面：窗口收到 playing=false 就停解码，留着绿幕。"""
        was = self._playing
        self._playing = False
        self._done.set()
        self._current = ""
        self._rel = ""
        self._source = ""
        # 显示方式 / 入场转场一起清掉：下一条不设置就是默认（跟随全局 / 直接切）
        self._queue_video_frame = ""
        self._queue_video_trans = "none"
        self._next_look_frame = ""
        self._next_look_trans = "none"
        # 循环标记一起清掉：窗口的 <video loop> 读的就是这个字段。停播之后万一因为
        # WS 断开 / 窗口藏起来那一拍没收到 playing=false，下一条状态里 loop=false 也能
        # 让它「放完就停」，不会按上一场的「循环播放」一直放下去（见 Broadcaster._stop_video）。
        self._loop = False
        if was:
            logger.info("音画同步停播")
        self._publish()

    # ── 直播间画布：摆好的素材要真的出现在绿幕窗口里 ──
    def _canvas_layers(self) -> list[dict[str, Any]]:
        """画布（canvas_layout.layers）里**可见**的图层，转成 /wall 能直接画的形状。

        2026-12 用户：「直播间已经设置了，但在视频直播挂件上未显示」——画布上的图片 / 视频 /
        文字以前只在本机编排与预览里，绿幕窗口完全没读。这里把坐标（百分比）、尺寸、层级、
        透明度、铺满方式一起带过去，取流仍走背景图 / 媒体那两个接口（带 mtime 破缓存）。
        隐藏的图层不出去（数字人这一层例外：它得带 hidden 去挂件，见下面）；音频图层只是挂件，不画。
        """
        # 2026-12-07：按场景表校过的那一张（activeId 指到已删除的场景时别照顶层 layers 播）
        raw = self._canvas_active().get("layers")
        out: list[dict[str, Any]] = []
        for item in (raw or [])[:40]:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "")
            # 2026-12-02 用户：「直播间里已经设成不显示也一样」——数字人这一层不能因为 hidden
            # 整层丢掉：挂件拿不到这一层就退回「画布上没摆过数字人」的老路径，把整窗数字人一直放出来。
            # hidden 原样带给挂件，由它把这一层判掉；其它素材 hidden 就真的不用上播。
            if item.get("hidden") and kind != "avatar":
                continue
            # 2026-12 用户「添加在线幻灯片素材设置」：幻灯片也要上播，图片列表在 slides 里
            # 2026-12 用户「添加素材弹窗，增加一个数字人」：数字人这一层没有素材地址（画面在 /wall 里），
            # 只把框（x/y/w/h/fit/旋转/镜像/不透明度）带过去，/wall 按这个框摆数字人。
            # 2026-12 用户「素材」：摄像头 / 投屏也要上播。这两类图层本来没有 src（画面是真设备流），
            # 由绿幕窗口自己 getUserMedia / getDisplayMedia 开流，后端只把采集参数带过去。
            # 2026-12 手机摄像头：图层里同样没有 src（画面在手机那头），取流地址固定是
            # 主服务上的 MJPEG 出口（手机连没连上由 phone.state() 另外报，窗口据此写提示）。
            if kind not in ("image", "video", "text", "slideshow", "avatar", "camera", "screen", "phone"):
                continue
            src = str(item.get("src") or "").strip().replace("\\", "/")
            url = ""
            slides: list[str] = []
            slide_items: list[dict[str, Any]] = []
            if kind == "image" and src:
                if src.startswith(("http://", "https://", "data:")):
                    url = src
                else:
                    rel = src.split("视频/")[-1]
                    try:
                        path = background_file(rel)
                        url = "{}?name={}&v={}".format(
                            WALL_BACKGROUND_PATH, quote(rel), int(path.stat().st_mtime))
                    except (ValueError, OSError) as exc:
                        logger.warning("画布图片不可用：{}", exc)
                        continue
            elif kind == "video" and src:
                if src.startswith(("http://", "https://")):
                    # 外链视频走同源代理：直接跨域画进 canvas 会被标成「被污染」，getImageData 抛错、抠像失效
                    url = "/api/video/proxy?url=" + quote(src, safe="")
                else:
                    rel = video_rel_in_video_dir(src)
                    try:
                        path = media_file(rel)
                        url = "{}?name={}&v={}".format(
                            WALL_MEDIA_PATH, quote(rel), int(path.stat().st_mtime))
                    except (ValueError, OSError) as exc:
                        logger.warning("画布视频不可用：{}", exc)
                        continue
            elif kind == "slideshow":
                # 图片列表：和图片素材同一个取图接口（path 相对 data/视频，带 mtime 破缓存）。
                # 2026-12-03 用户给的表格布局里每张自己一份「轮播（秒）/ 转场效果 / 转场速度」，
                # 存在图层的 slideItems；老配置只有 slides + 全局参数，这里按全局参数补成逐张条目。
                base_interval = max(1, min(600, int(item.get("slideInterval") or 5)))
                base_trans = (str(item.get("slideTrans") or "fade")
                              if item.get("slideTrans") in SLIDE_TRANS_KEYS else "fade")
                base_speed = max(0, min(3000, int(item.get("slideSpeed") or 500)))
                raw_items = item.get("slideItems")
                if not isinstance(raw_items, list) or not raw_items:
                    raw_items = [{"src": one} for one in (item.get("slides") or [])]
                for one in raw_items[:60]:
                    if not isinstance(one, dict):
                        one = {"src": one}
                    one_rel = str(one.get("src") or "").strip().replace("\\", "/")
                    if not one_rel:
                        continue
                    try:
                        one_path = background_file(one_rel.split("视频/")[-1])
                    except (ValueError, OSError) as exc:
                        logger.warning("画布幻灯片图片不可用：{}", exc)
                        continue
                    one_url = "{}?name={}&v={}".format(
                        WALL_BACKGROUND_PATH, quote(one_rel.split("视频/")[-1]),
                        int(one_path.stat().st_mtime))
                    one_trans = str(one.get("trans") or base_trans)
                    if one_trans not in SLIDE_TRANS_KEYS:
                        one_trans = base_trans
                    slides.append(one_url)
                    slide_items.append({
                        "title": str(one.get("title") or "").strip()[:40],
                        "url": one_url,
                        "interval": max(1, min(600, _slide_int(one.get("interval"), base_interval))),
                        "trans": one_trans,
                        "speed": max(0, min(3000, _slide_int(one.get("speed"), base_speed))),
                    })
                if not slides:
                    continue
                url = slides[0]
            elif kind == "phone":
                # 手机画面走主服务的 MJPEG：画布预览和绿幕窗口各自 <img> 拉这一条，
                # 谁也不抢手机（两处是两个渲染进程，共享不了一路 MediaStream）。
                url = PHONE_STREAM_PATH
            elif kind == "text" and not str(item.get("text") or "").strip():
                continue
            out.append({
                "id": str(item.get("id") or ""),
                "type": kind,
                "url": url,
                "text": str(item.get("text") or ""),
                "x": float(item.get("x") or 0),
                "y": float(item.get("y") or 0),
                "w": max(0.5, float(item.get("w") or 10)),
                "h": max(0.5, float(item.get("h") or 10)),
                "opacity": max(0.05, min(1.0, float(item.get("opacity") or 1))),
                "z": int(item.get("z") or 1),
                # 旋转 / 镜像（2026-12 画布工具栏加的）：挂件以前完全没读到这两项，
                # 主播在画布上转过的素材到了绿幕窗口还是原样躺着——用户报的「和右侧不一致」。
                "rotation": normalize_rotation(item.get("rotation")),
                "flipX": item.get("flipX") is True,
                "flipY": item.get("flipY") is True,
                "fit": "cover" if item.get("fit") == "cover" else "contain",
                "color": str(item.get("color") or "#ffffff"),
                "fontSize": max(8, min(96, int(item.get("fontSize") or 28))),
                # 文字字体 / 描边（2026-12：画布支持字体与描边，挂件要跟预览一致）
                "fontFamily": str(item.get("fontFamily") or "noto"),
                "strokeColor": str(item.get("strokeColor") or "#000000"),
                "strokeWidth": max(0, min(16, int(item.get("strokeWidth") or 0))),
                # 绿幕抠像（2026-12 用户：「视频素材要能绿屏抠图」）：参数口径对齐直播伴侣的高级视频设置。
                # 数字人这一层以前在窗口里一直按绿幕抠，老配置没有 keyEnabled 时要继续抠（缺省 True），
                # 否则升级后整块绿底会突然盖住画面；新配置里显式 false = 实景形象，原样显示。
                "keyEnabled": (True if kind == "avatar" and item.get("keyEnabled") is None
                               else bool(item.get("keyEnabled"))),
                "keyColor": str(item.get("keyColor") or "#00FF00"),
                # 缺省值必须和画布端 canvas.js 的 base 一致（400 / 400 / 100）：
                # 以前这里缺省成 0，等于「相似度 0 = 一个像素都不抠」——开关开着却整块绿底
                # 原样露出来（2026-12 用户：「数字人素材预览区背景要透明」就是这个问题）。
                "keySimilarity": max(0, min(1000, int(item.get("keySimilarity") if item.get("keySimilarity") is not None else 400))),
                "keySmoothness": max(0, min(1000, int(item.get("keySmoothness") if item.get("keySmoothness") is not None else 400))),
                "keyContrast": max(-100, min(100, int(item.get("keyContrast") or 0))),
                "keyBrightness": max(-100, min(100, int(item.get("keyBrightness") or 0))),
                "keySpill": max(0, min(200, int(item.get("keySpill") if item.get("keySpill") is not None else 100))),
                "keyOpacity": max(0, min(255, int(item.get("keyOpacity") if item.get("keyOpacity") is not None else 255))),
                # 人物周边模糊（2026-12 用户：「数字人设置要参考摄像头设置，能够对数字人处理，比如模糊周边」）：
                # 数字人这一层的抠像 alpha 羽化半径，0 = 没设过（窗口按全局 video_sync.person_blur 兜底 3px）。
                # 只对数字人生效：视频素材仍听全局那个开关，别把画布层的值串到礼物视频上。
                "edgeBlur": (max(0, min(12, int(item.get("edgeBlur") or 0))) if kind == "avatar" else 0),
                # 摄像头 / 投屏的采集参数（2026-12）：窗口自己开流，所以设备 / 分辨率 / 帧率必须带过去，
                # 否则窗口开出来的是「系统默认那一路」，分辨率与主播在设置里挑的不一致。
                # 背景替换 / 背景虚化 / 美颜这些只在预览里能做（要分割），窗口侧不承诺——见方案 §4.2。
                "device": str(item.get("device") or "") if kind == "camera" else "",
                # 画面捕捉（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉」）：全屏 / 窗口要抓哪一路。
                # 绿幕窗口是另一个渲染进程，看不到主界面那条 MediaStream，所以它按这四个字段
                # 自己去主进程要同一个采集源（capture-pick）；空 captureMode = 老「投屏」，走系统选择器。
                # 只对 screen 图层下发，别把显示器的值串到摄像头 / 视频素材上。
                "captureMode": (str(item.get("captureMode") or "")
                                if kind == "screen" and item.get("captureMode") in ("screen", "window", "region") else ""),
                # display.id 是 32 位整数（实测有 > 99999 的），别把小屏/多屏的 id 截断成别的屏
                "captureDisplay": (max(-2147483648, min(2147483647, _safe_int(item.get("captureDisplay"))))
                                   if kind == "screen" else 0),
                "captureId": (str(item.get("captureId") or "")[:200] if kind == "screen" else ""),
                "captureName": (str(item.get("captureName") or "")[:120] if kind == "screen" else ""),
                # 实时区域捕捉的选区（0~1）；只对 region 下发，别的模式给 None
                "captureRect": (_capture_rect(item.get("captureRect"))
                                if kind == "screen" and item.get("captureMode") == "region" else None),
                "resW": (max(0, min(7680, int(item.get("resW") or 0))) if kind == "camera" else 0),
                "resH": (max(0, min(7680, int(item.get("resH") or 0))) if kind == "camera" else 0),
                "fps": (max(0, min(120, int(item.get("fps") or 0))) if kind == "camera" else 0),
                "loop": item.get("loop") is not False,
                "muted": item.get("muted") is not False,
                "volume": max(0, min(100, int(item.get("volume") or 100))),
                # 图像幻灯片（2026-12 用户：「添加在线幻灯片素材设置」）：这几项只有 slideshow 有值
                "slides": slides,
                # 逐张参数：窗口按「当前这张」的轮播秒数 / 转场 / 速度播（见 wall.js 的 startSceneSlides）
                "slideItems": slide_items,
                "slideMode": "manual" if item.get("slideMode") == "manual" else "auto",
                "slideInterval": (slide_items[0]["interval"] if slide_items
                                  else max(1, min(600, int(item.get("slideInterval") or 5)))),
                "slideTrans": (slide_items[0]["trans"] if slide_items
                               else (str(item.get("slideTrans") or "fade")
                                     if item.get("slideTrans") in SLIDE_TRANS_KEYS else "fade")),
                "slideSpeed": (slide_items[0]["speed"] if slide_items
                               else max(0, min(3000, int(item.get("slideSpeed") or 500)))),
                "slideLoop": item.get("slideLoop") is not False,
                # 入场转场 / 蒙版（2026-12）：主界面「素材菜单 › 特效 › 入场转场 / 蒙版」里设的，
                # 以前窗口没读到，预览里能淡入、窗口里是硬出现（用户报「和右侧不一致」）。
                # 只放行白名单里的值，脏配置不至于让窗口上空白。
                # 白名单 = fx-model.js 的 TRANS_PRESETS（两边各写一份，改表时一起改；
                # 漏在这里的值会被换成 none，预览能放、窗口硬出现——用户报过的「和右侧不一致」）
                "transKey": (str(item.get("transKey")) if item.get("transKey") in (
                    "fade", "zoomin", "zoomout", "left", "right", "up", "down", "corner",
                    "spin", "spinin", "flipx", "flipy", "bounce", "drop", "swing",
                    "blur", "gray", "flash") else "none"),
                "maskKey": (str(item.get("maskKey")) if item.get("maskKey") in (
                    "round", "circle", "ellipse", "diamond", "hexagon", "star") else "none"),
                # 圆形 / 椭圆的几何（2026-12 用户：「上图圆形蒙版」——要真正的圆，直径 / 圆心 / 羽化能调）。
                # 范围与 fx-model.js 的 MASK_GEOM 同一份口径；这里只传真值，正圆由窗口按图层框的
                # 像素现算（同一份 maskStyleOf），不把 css 字符串冻在配置里。
                "maskSize": max(20, min(100, int(item.get("maskSize") if item.get("maskSize") is not None else 100))),
                "maskX": max(0, min(100, int(item.get("maskX") if item.get("maskX") is not None else 50))),
                "maskY": max(0, min(100, int(item.get("maskY") if item.get("maskY") is not None else 50))),
                "maskFeather": max(0, min(90, int(item.get("maskFeather") or 0))),
                # 素材效果（2026-12 用户：「素材效果」）：画质四轴 / 滤镜。
                # 口径与预览画布完全一致（同一份 fx-model.js 的 filterCssOf），所以这里只做数值收敛，
                # 不再各自解释字段含义——两套渲染器各解释一遍就是「和右侧不一致」的根源。
                # 美颜（beautyOn / smoothMode / skinSmooth / skinWhiten / clarity）与美妆
                # （makeupOn / makeupKey / makeupStrength）已随「摄像头设置」里那两节一起删掉。
                "filterKey": str(item.get("filterKey") or "none"),
                "filterStrength": max(0, min(100, int(item.get("filterStrength") if item.get("filterStrength") is not None else 100))),
                "qBright": max(40, min(200, int(item.get("qBright") if item.get("qBright") is not None else 100))),
                "qContrast": max(40, min(200, int(item.get("qContrast") if item.get("qContrast") is not None else 100))),
                "qSaturate": max(0, min(200, int(item.get("qSaturate") if item.get("qSaturate") is not None else 100))),
                "qWarm": max(-100, min(100, int(item.get("qWarm") or 0))),
                # 画布上把数字人这一层收起来（素材行的眼睛）：挂了 hidden 就整块不许出现。
                # 非数字人图层在上面已经被 hidden 过滤掉了，这里恒 False。
                "hidden": kind == "avatar" and item.get("hidden") is True,
                # 多通道（2026-12 用户：「能通过多个数字人通道播放」）：这一层要出哪几路数字人。
                # 空数组 = 跟「数字人管理」里勾了「启用服务商」的全部通道走（默认）。
                "dhChannels": ([str(x).strip() for x in (item.get("dhChannels") or []) if str(x or "").strip()]
                               if kind == "avatar" else []),
                # 直播播报 / 回复播报（2026-12-03 用户：「增加2个开关组件，1、直播播报 2、回复播报。
                # 如果都不选择，就是在队列中不渲染数字人；如果直播播报开启，播报实时话术；
                # 如果回复播报开启，回复时渲染数字人」）。缺省 True：老配置没有这两个键，
                # 行为保持不变（实时话术和回复都出数字人）。
                "dhScript": item.get("dhScript") is not False,
                "dhReply": item.get("dhReply") is not False,
            })
        out.sort(key=lambda l: l["z"])
        return out

    def _avatar_layer(self) -> dict[str, Any] | None:
        """画布上当前那一个数字人图层。

        规则和绿幕窗口一致（wall.js 的 pickAvatarLayer）：type=avatar 里取 z 最大的那一个
        （画布只允许摆一个数字人）。拿不到就当没有。按场景表校过的那一张读（见
        _canvas_active：activeId 指到已删除的场景时别按顶层 layers 判数字人）。
        """
        raw = self._canvas_active().get("layers")
        best: dict[str, Any] | None = None
        for item in raw or []:
            if not isinstance(item, dict) or str(item.get("type") or "") != "avatar":
                continue
            if best is None or int(item.get("z") or 1) >= int(best.get("z") or 1):
                best = item
        return best

    def has_avatar(self) -> bool:
        """直播间画布上有没有数字人素材（开播走音频还是视频，见 runtime.start_broadcast）。

        2026-12 用户：「直播间没有添加数字人素材，点开始播报不用检测数字人是否连接，
        直接音频播报」——没有这一层就按纯音频开播，不去等 LiveTalking 会话。
        """
        return self._avatar_layer() is not None

    def has_phone_layer(self) -> bool:
        """画布里有没有「手机摄像头」素材（启动时据此决定要不要拉起那个 https 小服务）。

        扫的是**所有场景**，不只是当前这一场：主播可能只在第二场摆了手机素材，
        启动时当前却在第一场——只看当前场景会让那一层切过去以后永远「等待手机画面」。
        """
        doc = getattr(self.conf, "canvas_layout", None)
        groups: list[Any] = [self._canvas_active().get("layers")]
        if isinstance(doc, dict):
            for scene in (doc.get("scenes") or []):
                if isinstance(scene, dict):
                    groups.append(scene.get("layers"))
        for layers in groups:
            for item in (layers or []):
                if isinstance(item, dict) and str(item.get("type") or "") == "phone":
                    return True
        return False

    def phone_state(self) -> dict[str, Any]:
        """手机那一路的轻量状态（由 runtime 反向挂在 self.phone 上；没有就返回空）。"""
        phone = getattr(self, "phone", None)
        if phone is None:
            return {}
        try:
            return phone.state()
        except Exception as exc:  # pragma: no cover - 状态算不出来不该影响画面
            logger.debug("读取手机摄像头状态失败（忽略）：{}", exc)
            return {}

    def digital_warm(self) -> bool:
        """绿幕窗口能不能「先连上、再等人」——没有数字人素材也先把会话建好。

        2026-12 用户：「直播间添加数字人，要等几秒才显示；直播窗口里也要等几秒，
        希望能实时显示」。根因在 LiveTalking：一条 WebRTC 连接就是一个会话，开一条要
        预热模型（实测 2~3 秒，见 digital_human.py 里 local_record 的注释）。以前窗口
        必须等画布上真的摆进 avatar 图层才去 /offer，图层一出现，主播看到的就是这几秒
        空白；直播窗口同样晚几秒才有人。

        这里只回答「值不值得提前连」：数字人总开关开着、当前这家是实时出画的（云端
        Vidu 不走 /offer、离线渲染型压根没有实时画面）。真的连不连由窗口自己按服务在线
        状态判断（wall.js 的 DH_WARM）。

        P1 镜像（2026-12）：**不再要求视频直播（video_sync.enabled）开着**——数字人管理里
        「检查 / 启用」、直播间取景框的预览画面都靠隐藏直播窗口这条会话镜像出来，哪怕画布
        上还没摆数字人素材、视频直播也没开，也得能先连上（用户现场：设置完预览就多连接，
        根因之一就是这里没连 / 那里自己 /offer，两头各开一条）。
        """
        if not bool(getattr(getattr(self.cfg, "digital_human", None), "enabled", False)):
            return False
        digital = getattr(self, "digital", None)
        if digital is None:
            return False
        try:
            if str(getattr(digital, "provider", "") or "") == "vidu":
                return False
            return bool(digital.caps().get("live"))
        except Exception as exc:  # noqa: BLE001 - 判定失败就当不预热，不能影响画面
            logger.debug("数字人预热判定失败（当作不预热）：{}", exc)
            return False

    def _digital_mirror_watched(self) -> bool:
        """有没有页面在看预览镜像（异常一律当作没人看）。"""
        digital = getattr(self, "digital", None)
        fn = getattr(digital, "mirror_watched", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception as exc:  # noqa: BLE001
            logger.debug("读取镜像观看状态失败（忽略）：{}", exc)
            return False

    def digital_renders(self, kind: str) -> bool:
        """这一条播报（script / reply）该不该出数字人画面。

        2026-12-03 用户：「如果都不选择，就是在队列中不渲染数字人；如果直播播报开启，
        播报实时话术；如果回复播报开启，回复时渲染数字人」。判定真源是画布上数字人图层
        的两个开关（DIGITAL_HUMAN 图层 dhScript / dhReply），绿幕窗口与这里共用一份：
        窗口拿它决定藏不藏人，队列拿它决定要不要把这条交给数字人。
        缺省（没有图层 / 不是这两类 / 判定不了）= 渲染，老配置行为不变。
        """
        kind = str(kind or "")
        if kind not in ("script", "reply"):
            return True
        layer = self._avatar_layer()
        if not layer:
            return True
        key = "dhScript" if kind == "script" else "dhReply"
        return layer.get(key) is not False

    def _digital_channels_view(self) -> list[dict[str, Any]]:
        """数字人通道清单（多通道）：拿不到就只报当前这一家，窗口照旧单路。"""
        fn = getattr(self.digital, "channels_view", None)
        if callable(fn):
            try:
                items = fn()
                if isinstance(items, list):
                    return [dict(x) for x in items if isinstance(x, dict)][:8]
            except Exception as exc:  # noqa: BLE001 - 通道清单读不到不能影响画面
                logger.debug("数字人通道清单读不到：{}", exc)
        return []

    def _canvas_frame(self) -> dict[str, int]:
        """画布的像素尺寸（= 绿幕窗口该有的尺寸，和主界面 lib/videoWall.js 的 wallSize 同口径）。

        绿幕窗口把画布图层按「窗口百分比」摆放，窗口不是画布比例时构图就会和右侧预览错开
        （用户截图里的挂件窗口约 601×704，画布却是 720×1280）。窗口拿到这个尺寸后按比例
        居中留黑边（letterbox），图层坐标才有意义；拿不到就退回窗口自身尺寸。
        """
        dh = getattr(self.cfg, "digital_human", None)
        if bool(getattr(dh, "enabled", False)):
            width = int(getattr(dh, "window_width", 0) or 0)
            height = int(getattr(dh, "window_height", 0) or 0)
            if width >= 200 and height >= 200:
                return {"width": min(7680, width), "height": min(7680, height)}
        width = int(getattr(self.conf, "window_width", 0) or 0)
        height = int(getattr(self.conf, "window_height", 0) or 0)
        if width < 200 or height < 200:
            width, height = 720, 480
        return {"width": min(7680, width), "height": min(7680, height)}

    # 「画面比率」的合法像素范围：和主界面 FRAME_PRESETS 一档不差（240..3840）
    FRAME_MIN = 240
    FRAME_MAX = 3840

    def set_frame(self, width: Any, height: Any) -> dict[str, int]:
        """把画面尺寸换成指定像素，返回新的画布尺寸（POST /api/video/wall/frame 调它）。

        写法和主界面「画面比率」下拉（DigitalHumanView.vue 的 onFrame）完全一致：数字人开着就把
        尺寸写 digital_human.window_*，否则写 video_sync.window_*；再把当前激活场景的 ratio
        换成最近的那一档（canvas_layout.ratio 决定画布宽高比、右侧预览与窗口构图）。
        窗口悬浮工具栏的「显示比率」**不调它**（那个只缩放窗口、不改画面比例）。
        尺寸只收 240..3840 的整数，别的抛 ValueError —— 别让它把窗口改成 3 像素。
        """
        try:
            w = int(round(float(width)))
            h = int(round(float(height)))
        except (TypeError, ValueError):
            raise ValueError("画面尺寸必须是数字")
        if not (self.FRAME_MIN <= w <= self.FRAME_MAX and self.FRAME_MIN <= h <= self.FRAME_MAX):
            raise ValueError("画面尺寸要落在 %d..%d 之间" % (self.FRAME_MIN, self.FRAME_MAX))
        dh = getattr(self.cfg, "digital_human", None)
        # 数字人开着时窗口尺寸归 digital_human（lib/videoWall.js 的 sizeOf 也是这个优先级）
        target = dh if bool(getattr(dh, "enabled", False)) else self.conf
        if target is not None:
            try:
                target.window_width = w
                target.window_height = h
            except Exception as exc:  # noqa: BLE001 - 配置模型只读时不能把整条链路带崩
                raise ValueError("画面尺寸写不进配置：%s" % exc)
        ratio = ratio_key_for(w, h)
        doc = getattr(self.conf, "canvas_layout", None)
        if isinstance(doc, dict):
            # 改画面尺寸会动 canvas_layout.ratio 与 window_*：画布快照（构图 / 场景比例）作废
            self._canvas_cache = None
            doc["ratio"] = ratio
            sid = self._canvas_scene_id()
            for scene in (doc.get("scenes") or []):
                if isinstance(scene, dict) and str(scene.get("id") or "").strip() == sid:
                    scene["ratio"] = ratio
                    break
        try:
            from src.config.settings import save_config

            save_config(self.cfg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("改画面尺寸后保存配置失败：{}", exc)
        # 主界面「画面比率」下拉要跟着变（收 config_updated 会重新拉配置）
        try:
            bus.publish({"type": "config_updated"})
        except Exception as exc:  # pragma: no cover
            logger.debug("改画面尺寸后广播配置变更失败：{}", exc)
        # 窗口与预览靠 {"type": "video"} 里的 canvasFrame 重新摆图层
        self.notify_state()
        return self._canvas_frame()

    def _canvas_active(self) -> dict[str, Any]:
        """配置里那张「真正该播」的场景：activeId 指到场景表里没有的一场时，别再照顶层 layers 播。

        2026-12-07 用户：「我有 2 个场景，开始播报时我选择 2，但 1 先播放了。后来我把 1 删除了，
        还是播放 1，重启了几次才没」——场景表里已经没有那一场，顶层 activeId / layers 却还留着它
        （旧副本在别的窗口里被整份 PUT 回来过），窗口就一直按删掉的那一场画。这里按场景表校一遍：
        activeId 不在表里就退到表里第一张；连场景表都没有（老配置）才用顶层声明的那一场。
        """
        doc = getattr(self.conf, "canvas_layout", None)
        if not isinstance(doc, dict):
            return {}
        scenes = [s for s in (doc.get("scenes") or [])
                  if isinstance(s, dict) and str(s.get("id") or "").strip()]
        active = str(doc.get("activeId") or "").strip()
        for scene in scenes:
            if str(scene.get("id") or "").strip() == active:
                return scene
        if scenes:
            return scenes[0]
        return doc

    def _canvas_scene_id(self) -> str:
        """当前激活场景 id：两张空场景 / 图层一模一样的场景，只看图层列表看不出「换场了」。

        2026-12-03 用户（截图圈住「场景转场」）：「上面圈起来的去掉，后端功能也去掉」——
        原来这里还带一份 transition（fade / slide / zoom / blur + 时长），绿幕窗口按它做切场景动画；
        那套连同 canvas_layout.transition 一起下线，现在换场就是直接换（窗口只按场景 id 重画）。
        """
        return str(self._canvas_active().get("id") or "").strip()

    # ── 场景（关键词 / 礼物动作里的「场景」类型）──────────────────────────
    def scenes(self) -> list[dict[str, Any]]:
        """配置里的场景表：界面下拉、动作里的名字回填都用它（没有场景表时返回 []）。"""
        doc = getattr(self.conf, "canvas_layout", None)
        if not isinstance(doc, dict):
            return []
        # 校过的激活 id（activeId 指到已删除的场景时不当成「当前这一场」）
        active = self._canvas_scene_id()
        out: list[dict[str, Any]] = []
        for scene in (doc.get("scenes") or []):
            if not isinstance(scene, dict):
                continue
            sid = str(scene.get("id") or "").strip()
            if not sid:
                continue
            layers = scene.get("layers")
            out.append({
                "id": sid,
                "name": str(scene.get("name") or "").strip() or sid,
                "ratio": str(scene.get("ratio") or ""),
                "count": len(layers) if isinstance(layers, list) else 0,
                "active": sid == active,
            })
        return out

    def scene_of(self, ref: Any) -> dict[str, Any] | None:
        """把动作里存的场景引用解成场景条目：认 'scene:<id>' / 裸 id / 场景名。

        名字匹配放最后并且大小写不敏感：主播在界面上看到的是名字，手填配置时多半也写名字。
        """
        text = str(ref or "").strip()
        if text.lower().startswith(SCENE_PREFIX):
            text = text[len(SCENE_PREFIX):].strip()
        if not text:
            return None
        table = self.scenes()
        for one in table:
            if one["id"] == text:
                return one
        low = text.lower()
        for one in table:
            if str(one["name"]).lower() == low:
                return one
        return None

    def switch_scene(self, ref: Any, source: str = "") -> str:
        """把画面切到 ref 指定的场景，返回切过去那一场的 id（找不到返回 ''）。

        和界面上的 lib/scenes.js:switchScene 一条规矩：顶层的 name / ratio / layers 换成目标那张，
        layers 直接共用同一个列表（界面那边顶层与场景表条目本来就同一个引用，窗口只认顶层）。
        已经在这一场时不算失败（只是什么也不用做）——动作语义是「画面停在这一场」，重复命中不该回退文本。
        """
        target = self.scene_of(ref)
        if target is None:
            return ""
        doc = getattr(self.conf, "canvas_layout", None)
        if not isinstance(doc, dict):
            return ""
        sid = str(target["id"])
        name = str(target["name"])
        if str(doc.get("activeId") or "").strip() != sid:
            # 换场改了 canvas_layout：画布快照（图层 / 场景表 / 预热图）立刻作废
            self._canvas_cache = None
            for scene in (doc.get("scenes") or []):
                if not isinstance(scene, dict) or str(scene.get("id") or "").strip() != sid:
                    continue
                doc["activeId"] = sid
                doc["name"] = name
                doc["ratio"] = str(scene.get("ratio") or doc.get("ratio") or "")
                layers = scene.get("layers")
                doc["layers"] = layers if isinstance(layers, list) else []
                break
            else:  # pragma: no cover - scene_of 已经确认表里有一条
                return ""
            try:
                from src.config.settings import save_config

                save_config(self.cfg)
            except Exception as exc:  # noqa: BLE001
                logger.warning("切换场景后保存配置失败：{}", exc)
            # 绿幕窗口收 config_updated 会立刻 poll（wall.js:1605），不用等它那 3 秒兜底轮询
            try:
                bus.publish({"type": "config_updated"})
            except Exception as exc:  # pragma: no cover
                logger.debug("场景切换后广播配置变更失败：{}", exc)
            logger.info("已切换场景：{}（{}）— {}", name, sid, source or "手动")
        try:
            bus.publish({
                "type": "scene_switch",
                "sceneId": sid,
                "sceneName": name,
                "source": str(source or ""),
            })
        except Exception as exc:  # pragma: no cover
            logger.debug("场景切换事件广播失败：{}", exc)
        # 主界面预览 / 绿幕窗口都靠 {"type": "video"} 里的 canvasScene 跟着换场
        self.notify_state()
        return sid

    # 预热清单的上限：只抓图片，一条 URL 就是一张本地图，24 张足够覆盖一整套场景
    _WARM_MAX = 24

    def _canvas_warm(self) -> list[str]:
        """其它场景要用的图片，先给窗口一个清单（2026-12 用户：「切场景预热」）。

        切场景时窗口第一次看到新图才开始下载，本地接口也要几十毫秒；这一段时间画面是白的，
        主播看到的就是「切场景那一下闪白」。把非当前场景的图片地址提前给窗口，让它用
        `new Image()` 先抓一遍，切过去时直接命中缓存。
        只抓图片 / 幻灯片首图，不碰视频：切场景不该顺带拉几十 MB。
        """
        doc = getattr(self.conf, "canvas_layout", None)
        if not isinstance(doc, dict):
            return []
        active = self._canvas_scene_id()
        out: list[str] = []
        for scene in (doc.get("scenes") or []):
            if not isinstance(scene, dict):
                continue
            if str(scene.get("id") or "").strip() == active:
                continue
            for item in (scene.get("layers") or []):
                if not isinstance(item, dict) or item.get("hidden"):
                    continue
                kind = str(item.get("type") or "")
                srcs: list[str] = []
                if kind == "image":
                    srcs = [str(item.get("src") or "")]
                elif kind == "slideshow":
                    srcs = [str(x or "") for x in (item.get("slides") or [])[:2]]
                for one in srcs:
                    rel = one.strip().replace("\\", "/").split("视频/")[-1]
                    if not rel:
                        continue
                    try:
                        path = background_file(rel)
                    except (ValueError, OSError):
                        continue
                    url = "{}?name={}&v={}".format(
                        WALL_BACKGROUND_PATH, quote(rel), int(path.stat().st_mtime))
                    if url not in out:
                        out.append(url)
                    if len(out) >= self._WARM_MAX:
                        return out
        return out

    # ── 给绿幕窗口的播放状态 ──
    def _canvas_state(self) -> dict[str, Any]:
        """画布派生数据的一次性快照：图层 / 构图 / 当前场景 / 预热图 / 场景表。

        绿幕窗口每 3 秒打一次心跳都读 wall_state，而画布里每一张图片、每一段视频都要
        stat 一次 mtime 拼破缓存 URL（40 层就是每拍几十次磁盘 IO），场景预热还要再扫
        其它场景的图片。这些只跟 canvas_layout + 画面尺寸有关，配置没动就用上一次的。
        以下三处会作废：整份配置替换（cfg setter）、换场（switch_scene）、改画面尺寸
        （set_frame）。都发生在写配置的那一刻，比下一次心跳早，不会漏更新。
        """
        doc = getattr(self.conf, "canvas_layout", None)
        scene = self._canvas_scene_id()
        # 画面尺寸也算进键里：set_frame 会原地改 window_*（不改 cfg 对象），
        # 只按 id 缓存的话「数字人开着 / 关着」切换尺寸会拿旧构图。
        dh = getattr(self.cfg, "digital_human", None)
        frame = (
            bool(getattr(dh, "enabled", False)),
            int(getattr(dh, "window_width", 0) or 0),
            int(getattr(dh, "window_height", 0) or 0),
            int(getattr(self.conf, "window_width", 0) or 0),
            int(getattr(self.conf, "window_height", 0) or 0),
        )
        key = (scene, frame)
        cached = getattr(self, "_canvas_cache", None)
        # 同时按住 doc / cfg 的引用（不做成只有 id）：配置对象被回收后 id 可能被新的
        # dict 复用，只比 id 会误命中旧快照。多留一份引用只是内存里多一张画布配置。
        if (cached is not None and cached[2] is doc and cached[3] is self._cfg
                and cached[0] == key):
            return cached[1]
        state = {
            "layers": self._canvas_layers(),
            "frame": self._canvas_frame(),
            "scene": scene,
            "warm": self._canvas_warm(),
            "scenes": self.scenes(),
        }
        self._canvas_cache = (key, state, doc, self._cfg)
        return state

    def _play_volume(self) -> float:
        """中控台「音频效果控制 › 播放音量」= 视频播放的整体倍率（0~2.0）。

        队列视频 / 画布视频素材的 <video> 以前按 video_sync.volume（界面已没有这一项，
        默认 80%）出声；现在和其它播报一样统一跟 audio.effects.volume 走，改一格两边同步。
        数字人自己的口播 / 缓存片不在这里（见 wall.js 的 dhClip / dhVideo）。
        脏配置（非数字 / NaN）回落 1.0，越界夹进 0~2.0——和 _volume_for 的夹法一致。
        """
        audio = getattr(self._cfg, "audio", None)
        effects = getattr(audio, "effects", None)
        raw = effects.get("volume", 1.0) if isinstance(effects, dict) else 1.0
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return 1.0
        if value != value:          # NaN：别信它
            return 1.0
        return max(0.0, min(2.0, value))

    # 槽位模板里「位置/层级」由模板管，绑定只带内容参数
    _LAYOUT_GEOMETRY_KEYS = ("x", "y", "w", "h", "z", "opacity")

    @staticmethod
    def _version_of(payload: Any) -> str:
        """布局 / 播放计划的稳定短版本号（同一份内容一定是同一个版本）。"""
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha1(raw).hexdigest()[:16]

    def wall_layout(self) -> dict[str, Any]:
        """固定虚拟舞台 + 槽位模板 + 绑定（2026-12 直播窗口运行时改造）。

        以前窗口只会读 canvasLayers 这一整份「图层坐标 + 内容」；画布一动就整场重建 DOM。
        现在拆成两层：
        · template：舞台像素尺寸（stage）+ 每个槽位的位置/层级（slots，id 与图层一致）；
        · bindings：槽位绑定的内容参数（去掉几何键的图层）。
        窗口据此把 DOM 槽位稳住，只换内容时走槽位内双缓冲 / WAAPI 转场。
        JSON 仍保持原有字段名，老窗口读 canvasLayers 也不受影响。
        """
        snap = self._canvas_state()
        frame = snap.get("frame") or {}
        stage = {
            "width": int(frame.get("width") or 1280),
            "height": int(frame.get("height") or 720),
            "unit": 1000,
        }
        slots: list[dict[str, Any]] = []
        bindings: list[dict[str, Any]] = []
        for layer in (snap.get("layers") or []):
            if not isinstance(layer, dict):
                continue
            lid = str(layer.get("id") or "")
            if not lid:
                continue
            slot: dict[str, Any] = {"id": lid}
            for key in self._LAYOUT_GEOMETRY_KEYS:
                if key in layer:
                    slot[key] = layer.get(key)
            slots.append(slot)
            binding = {k: v for k, v in layer.items() if k not in self._LAYOUT_GEOMETRY_KEYS}
            bindings.append({"slot": lid, "layer": binding})
        scene = snap.get("scene")
        payload = {
            "scene": scene,
            "stage": stage,
            "template": {
                "id": "stage-" + str(scene or "default"),
                "scene": scene,
                "name": "画布场景模板",
                "stage": stage,
                "slots": slots,
            },
            "bindings": bindings,
            "scenes": snap.get("scenes") or [],
            "warm": snap.get("warm") or [],
        }
        payload["version"] = self._version_of(payload)
        return payload

    def wall_playback(self) -> dict[str, Any]:
        """本地 cue 时间线要的播放计划（服务端只决策，窗口按 serverNow 锚点精确执行）。

        plan.version 只随「播放内容 / 序号 / 循环 / next 标记」变化；serverNow 是给窗口校准
        本地时钟的锚点，不参与版本号（否则每次心跳都会变）。cues 里 startAt 是服务端毫秒时间戳。
        """
        playing = self._playing and bool(self._rel)
        now_ms = int(time.time() * 1000)
        global_frame = _video_frame_mode(getattr(self.conf, "video_frame", "full"))
        look_frame = getattr(self, "_queue_video_frame", "") if playing else ""
        queue_frame = look_frame if look_frame in ("full", "contain", "avatar") else global_frame
        queue_trans = (getattr(self, "_queue_video_trans", "none") or "none") if playing else "none"
        cues: list[dict[str, Any]] = []
        if playing:
            started = getattr(self, "_started_at", 0.0) or time.time()
            cues.append({
                "id": "video-%d" % int(self._seq),
                "kind": "video",
                "seq": int(self._seq),
                # 起播时刻（服务端时钟）：窗口用它校准后的本地时钟在 startAt 精确执行
                "startAt": int(started * 1000),
                "url": WALL_MEDIA_PATH + "?name=" + quote(self._rel),
                "loop": bool(self._loop),
                "source": str(self._source or "video"),
                "fit": str(getattr(self.conf, "fit", "contain") or "contain"),
                "frame": queue_frame,
                "trans": queue_trans,
            })
        payload = {
            "seq": int(self._seq),
            "playing": playing,
            "queueNextVideo": self._queue_next_video(),
            "cues": cues,
        }
        payload["version"] = self._version_of(payload)
        payload["serverNow"] = now_ms
        return payload

    def wall_state(self) -> dict[str, Any]:
        """窗口渲染要的全部信息：放哪一段（url）、循环、音量、底色 / 背景图、序号。"""
        playing = self._playing and bool(self._rel)
        image_rel = str(getattr(self.conf, "background_image", "") or "").strip()
        video_rel = str(getattr(self.conf, "background_video", "") or "").strip()
        mode = background_mode(
            str(getattr(self.conf, "background_mode", "") or ""), image_rel, video_rel)
        image_url = ""
        if mode == "image" and image_rel:
            try:
                image_path = background_file(image_rel)
                image_url = "{}?name={}&v={}".format(
                    WALL_BACKGROUND_PATH, quote(image_rel), int(image_path.stat().st_mtime))
            except ValueError as exc:
                logger.warning("背景图不可用：{}", exc)
        # 2026-12 用户要「背景也能放视频」：和初始视频同一套取流（data/视频 下的文件），
        # 窗口里静音循环、铺满画面，垫在人物和视频素材下面当直播背景。
        video_url = ""
        if mode == "video" and video_rel:
            video_name = video_rel_in_video_dir(video_rel)
            try:
                video_path = media_file(video_name)
                video_url = "{}?name={}&v={}".format(
                    WALL_MEDIA_PATH, quote(video_name), int(video_path.stat().st_mtime))
            except (ValueError, OSError) as exc:
                logger.warning("背景视频不可用：{}", exc)
        # 纯色背景复用 custom_background 里的十六进制（老字段，界面上新加了颜色选择器）
        color_hex = ""
        if mode == "color":
            raw_color = str(getattr(self.conf, "custom_background", "") or "").strip()
            color_hex = raw_color.upper() if HEX_COLOR.match(raw_color) else ""
        # 选中的那一种没有可用文件（图/视频被删了、颜色非法）就退回透明，
        # 别让窗口刷成黑底——主播会以为「设置没生效」。
        effective = mode
        if ((mode == "image" and not image_url) or (mode == "video" and not video_url)
                or (mode == "color" and not color_hex)):
            effective = "transparent"
        # 2026-11 起默认透明；2026-12 加了「纯色 / 图片 / 视频」三选一，这里把选中的
        # 那一种算成窗口真实用的底色：透明 → transparent，纯色 → 十六进制，图片/视频 → #000
        # （后面那层由图片/视频自己铺满）。
        transparent = effective == "transparent"
        wall_bg_color = "transparent" if transparent else (color_hex if effective == "color" else "#000")
        # 画布派生数据走快照：心跳每 3 秒一次，没改过画布就不该重新 stat 每一张图 / 重算场景表
        snap = self._canvas_state()
        scene_id = snap["scene"]
        # 2026-12 用户：「直播间没有添加数字人素材，直播窗口里不要调 /offer」——
        # 画布上没有 avatar 图层时，绿幕窗口连 /api/digital-human 都不该轮询 / 建会话。
        has_avatar = self.has_avatar()
        # 但「数字人开着 + 实时服务商」时例外：窗口可以先把会话预热好（digitalWarm），
        # 图层一摆上去就立刻有人——见 digital_warm 的注释（2026-12 用户：「要等几秒才显示」）。
        # 这条队列视频自己的显示方式 / 入场转场（2026-12-26 用户）：
        # queueVideoFrame 是「覆盖全局之后实际该用的那一档」，没覆盖就回全局；
        # queueVideoTrans 是绿幕窗口切到这条视频时用的入场转场 key（none = 直接切）。
        # 不播时给空 / none：窗口在两条视频之间「保留上一帧」时用自己缓存的上一段设置，
        # 不会被这两个字段一刷就改回全局。
        global_frame = _video_frame_mode(getattr(self.conf, "video_frame", "full"))
        look_frame = getattr(self, "_queue_video_frame", "") if playing else ""
        queue_frame = look_frame if look_frame in ("full", "contain", "avatar") else global_frame
        queue_trans = (getattr(self, "_queue_video_trans", "none") or "none") if playing else "none"
        return {
            "playing": playing,
            # 下一个队列条目还是视频：窗口在两条视频之间留着上一帧，不闪回底图 / 画布素材
            # （2026-12-25 用户：「每次都闪到初始界面，总有一闪」）。
            "queueNextVideo": self._queue_next_video(),
            "current": self._current if playing else "",
            "seq": self._seq,
            "url": (WALL_MEDIA_PATH + "?name=" + quote(self._rel)) if playing else "",
            # 这一条是谁的：digital = 数字人自己的预合成片（缓存命中 / 预合成），
            # video = 关键词 / 话术挂的视频素材。绿幕窗口按它分音量：
            # 数字人的声音不受「播放器音量」支配，否则把播放器音量调 0 会连数字人一起静音
            # （2026-12-07 用户报障：「数字人不发声了」）。
            "source": (self._source if playing else ""),
            "loop": self._loop,
            # 画面显示方式：绿幕窗口里的 <video> 直接用这个做 object-fit
            "fit": str(getattr(self.conf, "fit", "contain") or "contain"),
            # 视频素材层怎么摆（2026-12-04 用户定案「铺满 + 盖住 + 静音底层」；
            # 2026-12-25 追加：底层视频在插播期间暂停，播完再接着放）：
            # full = 铺满窗口、cover 裁切；contain = 铺满窗口但完整显示（留边、不裁）；
            # avatar = 老行为（落在数字人框里）。三档都压在画布素材之上，只是里面的视频怎么放不同。
            # 2026-12-05 用户：「关键词和礼品播放视频时候直播窗口自动变了宽高」——素材视频比例和
            # 窗口对不上时 cover 会裁人，界面上给了「完整显示（留边）」这一档。
            "videoFrame": _video_frame_mode(getattr(self.conf, "video_frame", "full")),
            # 当前队列视频自己的显示方式 / 入场转场（不播时为空 / none，窗口保留上一段）
            "queueVideoFrame": queue_frame if playing else "",
            "queueVideoTrans": queue_trans,
            # 人物周边模糊：绿幕窗口抠像后把 alpha 羽化（和背景融合得更自然）
            "personBlur": bool(getattr(self.conf, "person_blur", False)),
            # 2026-11-28 初始视频：不接数字人时循环放它，队列有内容时才换掉（省云端数字人费用）
            # 注意：取流接口的 name 是「相对 data/视频」的文件名，而配置里存的是「相对 data」的
            # 视频/xxx.mp4——必须去掉「视频/」前缀，否则 404，页面和预览都会像没上传一样。
            "idleVideoUrl": ("{}?name={}".format(
                WALL_MEDIA_PATH,
                quote(str(getattr(self.conf, "idle_video", "") or "").strip().replace("\\", "/").split("视频/")[-1]))
                if str(getattr(self.conf, "idle_video", "") or "").strip() else ""),
            "idleLoop": bool(getattr(self.conf, "idle_loop", True)),
            # 2026-11-28：数字人没启用时，绿幕窗口不用去轮询 /api/digital-human（省请求）。
            # 2026-12：还要画布上真有数字人素材（没有就不连，见 has_avatar）。
            "digitalEnabled": (has_avatar
                               and bool(getattr(getattr(self.cfg, "digital_human", None), "enabled", False))),
            # 预热：先建会话、再等人（见 digital_warm）。窗口据此在没有 avatar 图层时也连一次，
            # 主播摆上数字人素材的瞬间就有人，不用再等 LiveTalking 那 2~3 秒。
            "digitalWarm": self.digital_warm(),
            # P1 镜像（2026-12）：有人在看预览镜像（数字人管理 / 取景框）时，上播窗口把画面缩帧
            # 上报 /api/digital-human/mirror/frame；没人看就不上报（省 CPU）。
            "digitalMirror": bool(self._digital_mirror_watched()),
            # 数字人管理正在预览哪家（不是当前服务商时，隐藏直播窗口按它连；页关掉自动失效）
            "digitalPreview": str(getattr(self.digital, "preview_provider", "") or ""),
            # 正在实时口播：绿幕窗口这时藏起初始视频、露出数字人；念完再切回初始视频
            "digitalSpeaking": bool(getattr(self.digital, "speaking", False)),
            # 这一条播报属于哪一类（script = 实时话术，reply = 回复弹幕 / 礼物，空 = 没在播）。
            # 绿幕窗口按它 + 图层的 dhScript / dhReply 决定「这一刻渲不渲染数字人」
            # （2026-12-03 用户：「如果都不选择，就是在队列中不渲染数字人」）。
            "digitalKind": str(getattr(self.digital, "speaking_kind", "") or ""),
            # 多通道（2026-12 用户：「能通过多个数字人通道播放」）：勾了「启用服务商」的每一路，
            # 绿幕窗口 / 画布预览按这份清单各连一条 WebRTC（一路一个画面）
            # 没有数字人素材就一路都不出：别让多路格子 iframe 各自去建会话
            "digitalChannels": (self._digital_channels_view() if has_avatar else []),
            # 老「播放器音量」：界面已经没有这一项，字段留着只为兼容；真正生效的视频音量
            # 是新加的 playVolume（中控台「播放音量」），队列视频 / 视频素材都按它乘。
            "volume": max(0, min(100, int(self.conf.volume or 0))),
            "playVolume": self._play_volume(),
            "background": BACKGROUND_MODE_LABEL.get(effective, "透明"),
            "backgroundMode": effective,
            "customBackground": self.conf.custom_background,
            # 纯色背景的颜色（选「图片 / 视频 / 透明」时为空，界面不用猜）
            "backgroundColorHex": color_hex,
            "backgroundColor": wall_bg_color,
            "backgroundImage": image_rel,
            "backgroundImageUrl": image_url,
            "backgroundVideo": video_rel_in_video_dir(video_rel),
            "backgroundVideoUrl": video_url,
            # 直播间画布上的素材（2026-12：挂件上要真的显示出来）
            "canvasLayers": snap["layers"],
            # 手机摄像头（2026-12 扫码直连）：窗口据此在「手机还没连上」时写一句提示，
            # 而不是留一块永远空着的框。手机有没有连上只有主进程知道（见 PhoneCam）。
            "phone": self.phone_state(),
            # 画布像素尺寸：窗口按它做 letterbox，图层百分比才有「和预览一致」的含义
            "canvasFrame": snap["frame"],
            # 当前激活场景（2026-12）：窗口据此判断「换场了」、按新场景的图层重画
            # （切场景的过渡动画 2026-12-03 按用户要求整套下线，这里不再下发 canvasTrans）
            "canvasScene": scene_id,
            # 场景预热（2026-12）：其它场景的图片地址，窗口先抓一遍，切过去不闪白
            "canvasWarm": snap["warm"],
            # 悬浮工具栏（2026-12 用户要求：「这个直播窗口是否可以有一个悬浮工具栏，控制这个
            # 直播窗口，并且在直播间控制这个工具栏的隐藏显示」）：
            #   wallToolbar  = 界面「直播窗口工具栏」开关（video_sync.wall_toolbar），窗口据此
            #                  决定画不画那条浮层；关掉时窗口连鼠标监听都不挂。
            #   canvasScenes = 场景表（id/name/ratio/count/active），工具栏用它显示「当前场景」
            #                  并算左右切哪一场。切场走 POST /api/video/wall/scene，内部还是
            #                  switch_scene()，和界面切场、动作切场同一条写库路径。
            "wallToolbar": bool(getattr(self.conf, "wall_toolbar", True)),
            # 消息流（2026-12 用户：「启动消息流 / 如果启动在直播窗口显示实时流和回复内容」）：
            # 界面「直播间」顶栏那个开关（video_sync.message_stream）。窗口据此决定显不显示
            # 左下角那块「实时消息 + 回复」面板；消息正文本身走 /ws 的 event / reply，不进这里。
            "messageStream": bool(getattr(self.conf, "message_stream", False)),
            "canvasScenes": snap["scenes"],
            # 布局 / 播放计划各自的版本号 + 服务端时钟锚点（2026-12 直播窗口运行时改造）：
            # 窗口据此判断自己手上的模板 / 时间线是否过期，不一致时拉 /video/wall/layout、
            # /video/wall/playback 补齐；serverNow 给本地时钟校准用。
            "layoutVersion": self.wall_layout()["version"],
            "playbackVersion": self.wall_playback()["version"],
            "serverNow": int(time.time() * 1000),
            "plays": self._plays,
            "error": self._error,
            "checkedAt": time.time(),
        }

    def notify_state(self) -> None:
        """立刻把窗口状态推一次。

        绿幕窗口除了每 3 秒轮询一次，还监听 /ws 的 {"type": "video"}。数字人那边「这一条播报
        是哪一类」一变，画面该不该出人就变——等下一次轮询会有最长 3 秒的「人还杵在画面上」，
        所以这里主动推一次（抽一条 1~2 秒的播报时尤其明显）。
        """
        self._publish()

    def _publish(self) -> None:
        """把状态推给所有界面（/ws 会把 bus 事件全量转发）。

        2026-12 用户要求：WS 推送由「每 3 秒全量状态」改成「布局变化和播放计划变化分别推送」。
        所以这里先算状态 / 布局 / 播放计划：
        · 布局变了 → {"type":"wall_layout", "layout":...}（模板 + 绑定，窗口稳槽位）
        · 播放计划变了 → {"type":"wall_playback", "plan":...}（cue 时间线 + serverNow 锚点）
        · 两样都没变（例如只有数字人在说话 / 数字人状态）→ 仍发老的 {"type":"video"} 全量状态，
          给主界面和需要数字人字段的消费者用；布局 / 播放专用的那两类事件不再夹带全量图层。
        """
        try:
            state = self.wall_state()
            layout = self.wall_layout()
            plan = self.wall_playback()
            sent = False
            if layout["version"] != self._last_layout_sent:
                self._last_layout_sent = layout["version"]
                bus.publish({"type": "wall_layout", "layout": layout})
                sent = True
            if plan["version"] != self._last_playback_sent:
                self._last_playback_sent = plan["version"]
                bus.publish({"type": "wall_playback", "plan": plan})
                sent = True
            if not sent:
                bus.publish({"type": "video", "state": state, "status": self.status()})
        except Exception as exc:  # pragma: no cover
            logger.debug("音画同步事件广播失败：{}", exc)

    # ── 状态 ──
    def light_status(self) -> dict[str, Any]:
        """心跳用的极简快照（/status/light 只要这一个布尔值）。

        以前心跳为了拿 running 调的是 status()，顺带算了整份 wall_state（图层 / 预热图
        stat / 场景表 / 规则表）和 list_folders() 的目录扫描；主界面每 3 秒一次白算。
        """
        return {"running": bool(self._playing)}

    def status(self) -> dict[str, Any]:
        # 背景几个字段直接取 wall_state 算好的那份：界面读 status 和窗口读 state 必须是
        # 同一个结论（否则一边显示纯色、窗口却是透明）。
        wall = self.wall_state()
        return {
            "enabled": self.conf.enabled,
            "running": self._playing,
            "current": self._current if self._playing else "",
            "background": wall["background"],
            "backgroundMode": wall["backgroundMode"],
            "customBackground": self.conf.custom_background,
            "backgroundColor": wall["backgroundColor"],
            "backgroundImage": wall["backgroundImage"],
            "backgroundVideo": wall["backgroundVideo"],
            "backgroundVideoUrl": wall["backgroundVideoUrl"],
            "volume": self.conf.volume,
            "playVolume": wall["playVolume"],
            "plays": self._plays,
            "loop": bool(getattr(self.conf, "loop_video", True)),
            "stopWithSpeech": bool(getattr(self.conf, "stop_with_speech", True)),
            "videoDir": str(VIDEO_DIR),
            "folders": list_folders(),
            "rules": [r.model_dump() for r in self.conf.rules],
            "wall": wall,
            "error": self._error,
            "checkedAt": time.time(),
        }
