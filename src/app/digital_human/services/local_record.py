# -*- coding: UTF-8 -*-
"""本地录制：绿幕窗口把数字人画面录成 WebM 传回来，客户端转成缓存 mp4。

2026-12 用户：「统一本地录制存储缓存」。不再让服务商 /record 当缓存来源，原因：

- LiveTalking 的 /record 是从连续渲染帧里按「开始 / 停止」的墙钟截的：片头带待机帧
  （模型预热能有好几秒）、片尾还要多录 TAIL_PAD；窗口中途重连换了会话，还会把
  别人那一段存成这一句（用户：「缓存存的也不是这句回复的视频」）。
- 云端（Vidu）根本没有录像接口，缓存永远是空的。
- 本地录 + 原 wav 混音，切点和音轨都在我们手里：待机帧按 is_speaking 的首个
  「正在说」时刻裁掉，片长按 wav 时长锁死，一句一片。哪个服务商都一样。

链路（全在本机，不经过服务商）：

    DigitalHuman ──bus {"type":"dh-record","action":"start","token":…}
      → 绿幕窗口 MediaRecorder(#dh 的 video track)
      → POST /api/digital-human/record/upload?token=…
      → 这里用 ffmpeg：webm(裁掉开头待机) + 原 wav → data/cache/video/<wav 名>.mp4

为什么要 ACK：窗口可能没开、页面不支持 MediaRecorder、数字人还没连上。预合成
（build_preset）必须马上知道「这一段根本录不了」，而不是等 12 秒再说没录像。
实时的自动缓存不等 ACK（不能挡播报），收尾也在后台任务里做。

并发：同一时刻只有一段在「录」（_active），但**收尾可以继续在后台跑**——
上一句刚停录、下一句已经开始录，这是常态（队列不等转码）。所以按 token 记账，
不能只有一个 _pending 槽位。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from src.core.events import bus
from src.core.ffmpeg import find_ffmpeg
from src.core.proc import hidden_kwargs
from src.utils.avatar.base import AvatarError

MESSAGE_TYPE = "dh-record"
# 单段录像上限：4Mbps × 20 秒也才 10MB，给足余量但别让接口被塞爆
UPLOAD_MAX = 64 * 1024 * 1024
# 裁掉片头时额外多留一点（ACK / WS 往返、画面比音频晚到）：宁可多留 0.12 秒，
# 也别把第一个字切掉。
LEAD_PAD = 0.12
# 一段片子最短多少字节才算「录到了东西」（空的 WebM 头也有几百字节）
MIN_CLIP_BYTES = 4096


class LocalRecordError(AvatarError):
    """本地录制失败（消息直接给主播看：说清是哪一步、该怎么办）。"""


@dataclass
class _Pending:
    """一段正在录 / 刚录完、等着转码的片段。"""

    token: str
    wav: Path
    text: str
    out_dir: Path
    duration: float
    started: float
    webm: Path
    lead: float = 0.0
    marked: bool = False
    stopped: bool = False
    ack_done: asyncio.Event = field(default_factory=asyncio.Event)
    ack_ok: bool = False
    ack_error: str = ""
    upload_done: asyncio.Event = field(default_factory=asyncio.Event)


def _wav_seconds(path: Path) -> float:
    """wav 时长（秒）；读不出来返回 0（后面按 -shortest 收尾）。"""
    try:
        import soundfile as sf  # 延迟导入：只有转码这一条路需要

        info = sf.info(str(path))
        if info.samplerate:
            return float(info.frames) / float(info.samplerate)
    except Exception as exc:  # noqa: BLE001
        logger.debug("读音频时长失败 {}：{}", path, exc)
    return 0.0


def _run_ffmpeg(cmd: list[str], timeout: float) -> bool:
    """跑一次 ffmpeg（隐藏控制台窗口）；成功返回 True，失败把 stderr 记进日志。"""
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False,
                              **hidden_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("本地录制转码失败（起不来 ffmpeg）：{}", exc)
        return False
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        logger.warning("本地录制转码失败：{}", detail[-1] if detail else proc.returncode)
        return False
    return True


class LocalRecorder:
    """一条一条地录：同一时刻只有一段在录，但收尾可以叠在后台跑。

    publish 可注入（测试里换成列表收集），默认发到全局 bus → /ws → 绿幕窗口。
    """

    def __init__(self, cfg: Any, publish: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.cfg = cfg
        self._publish = publish or bus.publish
        self._pending: dict[str, _Pending] = {}
        self._active = ""
        self._tasks: set[asyncio.Task] = set()

    # ── 配置 ──
    @property
    def conf(self) -> Any:
        return getattr(self.cfg, "digital_human", None)

    @property
    def source(self) -> str:
        """缓存片从哪来：local（默认，本地录）/ provider（老路：让服务商 /record 录）。"""
        text = str(getattr(self.conf, "record_source", "local") or "local").strip().lower()
        return text if text in ("local", "provider") else "local"

    def enabled(self) -> bool:
        """这一端配的是不是本地录制。"""
        return self.source == "local"

    def available(self) -> bool:
        """本地录制真的能跑：开着 + 找得到 ffmpeg（窗口在不在要等 ACK 才知道）。"""
        return self.enabled() and find_ffmpeg() is not None

    @property
    def active_token(self) -> str:
        return self._active

    def pending_key(self, key: str) -> bool:
        """这条缓存键是不是正在录 / 正在转码（同一句别重复录一遍）。

        2026-12 用户：「语音和视频有缓存就不用重复缓存了」——同一句连续播两次时，
        第一条的录像还在后台转码（缓存 mp4 尚未落盘），第二条不能又开一段录像。
        """
        key = str(key or "").strip()
        if not key:
            return False
        for pending in list(self._pending.values()):
            try:
                if Path(pending.wav).stem == key:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    # ── 生命周期 ──
    async def begin(self, wav: Path | str, text: str = "", *, duration: float = 0.0,
                    out_dir: Path | str | None = None) -> str | None:
        """让绿幕窗口开始录这一段；返回 token，不可用返回 None（不抛异常）。

        实时播报用这条：绝不能在播报链路上等 ACK。预合成在拿到 token 后再
        wait_ready()，那样「窗口没开」能立刻报出来。
        """
        if not self.available():
            return None
        if self._active:
            await self.cancel(self._active)   # 上一段还在录（被打断 / 超时）：先让它停
        self._sweep()                          # 清掉早该收尾、却一直没上传的僵尸片段
        wav_path = Path(wav)
        target_dir = Path(out_dir) if out_dir is not None else wav_path.parent
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("本地录制目录不可写（{}）：{}", target_dir, exc)
            return None
        token = uuid.uuid4().hex
        # 临时文件跟缓存片放一起（同盘 rename 快，也不会被缓存列表当成品列出来）
        webm = target_dir / ((wav_path.stem or token) + ".rec.webm")
        pending = _Pending(
            token=token, wav=wav_path, text=str(text or ""), out_dir=target_dir,
            duration=float(duration or 0.0), started=time.monotonic(), webm=webm,
        )
        self._pending[token] = pending
        self._active = token
        self._publish({"type": MESSAGE_TYPE, "action": "start", "token": token})
        logger.debug("本地录制开始：{}（{:.2f}s）", wav_path.name, pending.duration)
        return token

    async def wait_ready(self, token: str, timeout: float = 3.0) -> None:
        """等绿幕窗口说「我开始录了」；没窗口 / 不支持就抛一句能照做的中文。"""
        pending = self._pending.get(str(token))
        if pending is None:
            raise LocalRecordError("本地录制没启动（这一段已经结束或被打断），重新试一次")
        if not pending.ack_done.is_set():
            try:
                await asyncio.wait_for(pending.ack_done.wait(), timeout)
            except asyncio.TimeoutError:
                raise LocalRecordError(
                    "数字人窗口没响应本地录制：先打开绿幕画面窗口（录制要靠它出画面）"
                ) from None
        if not pending.ack_ok:
            raise LocalRecordError(pending.ack_error or "数字人窗口不能本地录制（画面还没连上）")

    def ack(self, token: str, ok: bool, error: str = "") -> bool:
        """绿幕窗口回报「录起来了 / 录不了」。"""
        pending = self._pending.get(str(token))
        if pending is None:
            return False
        pending.ack_ok = bool(ok)
        pending.ack_error = str(error or "").strip()
        pending.ack_done.set()
        if not ok:
            logger.debug("本地录制被窗口拒绝（{}）：{}", pending.wav.name, pending.ack_error)
        return True

    async def deliver(self, token: str, data: bytes) -> bool:
        """窗口把录好的 WebM 传回来：落到临时文件，唤醒收尾。"""
        pending = self._pending.get(str(token))
        if pending is None or not data:
            return False
        try:
            await asyncio.to_thread(pending.webm.write_bytes, data)
        except OSError as exc:
            logger.warning("本地录像存不下来（{}）：{}", pending.webm, exc)
            pending.upload_done.set()
            return False
        pending.upload_done.set()
        return True

    def mark_speaking(self) -> None:
        """引擎第一次报「正在说」：记下这之前录了多少秒待机帧（裁头用）。

        不传时间戳，直接用录制自己的单调时钟——调用点（_wait_speaking_done）
        每 0.2 秒问一次，误差就是这一轮询间隔。
        """
        pending = self._pending.get(self._active) if self._active else None
        if pending is None or pending.marked:
            return
        pending.lead = max(0.0, time.monotonic() - pending.started)
        pending.marked = True
        logger.debug("本地录制：片头待机 {:.2f}s（{}）", pending.lead, pending.wav.name)

    def request_stop(self, token: str) -> bool:
        """同步叫停一段（只发 stop、不等待）：播报队列放行下一句之前必须先调它。

        否则下一句 begin() 会以为「上一段还在录」而把它 cancel 掉——刚录好的那一段
        就白录了（2026-12 的队列是念完立刻播下一句，收尾和开录必然重叠）。
        """
        pending = self._pending.get(str(token))
        if pending is None or pending.stopped:
            return False
        pending.stopped = True
        if self._active == pending.token:
            self._active = ""
        self._publish({"type": MESSAGE_TYPE, "action": "stop", "token": pending.token})
        return True

    async def finish(self, token: str, *, timeout: float | None = None) -> Path | None:
        """让窗口停录并等它上传，然后转成缓存 mp4；失败返回 None（只记日志）。"""
        pending = self._pending.get(str(token))
        if pending is None:
            return None
        self.request_stop(pending.token)
        wait = float(timeout if timeout is not None else max(8.0, pending.duration + 6.0))
        try:
            await asyncio.wait_for(pending.upload_done.wait(), wait)
        except asyncio.TimeoutError:
            logger.warning("本地录制没收到录像（{}）：窗口是不是关掉了？这段不做缓存",
                           pending.wav.name)
            self._drop(pending)
            return None
        try:
            if not pending.ack_ok and pending.ack_done.is_set():
                logger.debug("本地录制这一段没被窗口接受：{}", pending.ack_error)
                return None
            size = pending.webm.stat().st_size if pending.webm.is_file() else 0
            if size < MIN_CLIP_BYTES:
                logger.warning("本地录像只有 {} 字节，太短，不做缓存（{}）", size, pending.wav.name)
                return None
            return await asyncio.to_thread(self._convert, pending)
        finally:
            self._drop(pending)

    def finish_background(self, token: str, *, timeout: float | None = None) -> asyncio.Task | None:
        """后台收尾：实时播报用这条，wait_done 立刻放行下一句（不挡队列）。"""
        try:
            task = asyncio.create_task(self._finish_bg(token, timeout), name="dh-local-rec")
        except RuntimeError:  # 没有运行中的事件循环（单元测试直接调）
            return None
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _finish_bg(self, token: str, timeout: float | None) -> None:
        try:
            target = await self.finish(token, timeout=timeout)
            if target is not None:
                logger.info("数字人本地录制已入缓存：{}", target.name)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台收尾不能把进程带崩
            logger.warning("本地录制收尾失败：{}", exc)

    async def cancel(self, token: str = "") -> None:
        """打断 / 让位：让窗口停录，这一段不要了。"""
        pending = self._pending.get(str(token)) if token else self._pending.get(self._active)
        if pending is None:
            return
        if self._active == pending.token:
            self._active = ""
        self._pending.pop(pending.token, None)
        self._publish({"type": MESSAGE_TYPE, "action": "stop", "token": pending.token})
        self._cleanup(pending)

    async def shutdown(self) -> None:
        """退出：停掉在录的，取消后台转码。"""
        for token in list(self._pending):
            pending = self._pending.pop(token, None)
            if pending is not None:
                self._publish({"type": MESSAGE_TYPE, "action": "stop", "token": token})
                self._cleanup(pending)
        self._active = ""
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()

    # ── 内部 ──
    def _drop(self, pending: _Pending) -> None:
        self._pending.pop(pending.token, None)
        if self._active == pending.token:
            self._active = ""
        self._cleanup(pending)

    def _sweep(self) -> None:
        """丢掉「早该收尾、却一直没等到上传」的片段（窗口关了 / 上传丢了）。"""
        now = time.monotonic()
        for token, pending in list(self._pending.items()):
            if token == self._active or pending.upload_done.is_set():
                continue
            if now - pending.started > 120.0:
                self._pending.pop(token, None)
                self._cleanup(pending)

    @staticmethod
    def _cleanup(pending: _Pending) -> None:
        try:
            if pending.webm.is_file():
                pending.webm.unlink()
        except OSError:
            pass

    def _convert(self, pending: _Pending) -> Path | None:
        """webm（裁头）+ 原 wav → 缓存 mp4。整段在 to_thread 里跑。"""
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            return None
        duration = pending.duration or _wav_seconds(pending.wav)
        if duration <= 0:
            logger.warning("算不出这句音频的时长，放弃本地缓存：{}", pending.wav.name)
            return None
        key = pending.wav.stem
        if not key:
            return None
        # 片头裁到「第一次开口」之前一点点：lead 是 0.2 秒一轮询量出来的，
        # 再往回让 LEAD_PAD，保证第一个字不被切掉。
        lead = max(0.0, min(pending.lead - LEAD_PAD, 8.0)) if pending.marked else 0.0
        target = pending.out_dir / (key + ".mp4")
        try:
            if target.is_file() and target.stat().st_size >= MIN_CLIP_BYTES:
                # 同一句已经有缓存片（上一次播报 / 预合成刚写好）：不重复转码
                logger.debug("数字人缓存片已存在，跳过重复转码：{}", target.name)
                return target
        except OSError:
            pass
        temp = pending.out_dir / (key + ".part.mp4")
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(pending.webm),
            "-i", str(pending.wav),
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", "trim=start=%.3f,setpts=PTS-STARTPTS" % lead,
            "-t", "%.3f" % (duration + 0.10),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            "-movflags", "+faststart",
            str(temp),
        ]
        if not _run_ffmpeg(cmd, timeout=max(30.0, duration * 4 + 15.0)):
            try:
                if temp.is_file():
                    temp.unlink()
            except OSError:
                pass
            return None
        try:
            if not temp.is_file() or temp.stat().st_size < MIN_CLIP_BYTES:
                if temp.is_file():
                    temp.unlink()
                return None
            temp.replace(target)
        except OSError as exc:
            logger.warning("本地缓存片存不下来（{}）：{}", target, exc)
            return None
        try:
            (pending.out_dir / (key + ".json")).write_text(
                json.dumps({"text": pending.text, "wav": pending.wav.name,
                            "created": time.time(), "mode": "local",
                            "lead": round(lead, 3), "duration": round(duration, 3)},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass
        return target


__all__ = ["LocalRecorder", "LocalRecordError", "MESSAGE_TYPE", "UPLOAD_MAX"]
