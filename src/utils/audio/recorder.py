# -*- coding: UTF-8 -*-
"""麦克风录音（声音克隆里的「录制声音」）。

克隆管理页每个 TTS 服务商都能用麦克风录一段参考音频（用户 2026-12 要求）：
录完直接落进这个服务商的「音色目录」，和上传 / 手放的 wav 一样出现在音色列表里。

为什么录在后端、不用页面里的 getUserMedia：
- 本机已经有 sounddevice / numpy（音频回避在用），录出来直接是单声道 wav，
  不用把 webm/opus 再转一道，也不用给 Electron 加麦克风权限；
- 用的设备跟「系统设置 › 音频设备」里的输入设备、音频回避是同一块麦，
  主播在设置里换了设备这里就跟着换。

三条现实约束（口径与 utils/audio/mic.py 完全一致，别再写第二份）：
- 有些机器 sd.default.device 的输入项是 -1（系统没设默认输入），
  直接 InputStream(device=None) 会抛 "Error querying device -1"，所以设备要自己挑；
- 只支持回调式采集的设备（WDM-KS 报 "Blocking API not supported yet"）不能阻塞读，
  候选设备按主机 API 排个序，逐个试到能打开为止；
- 录音是给人做克隆参考的，最长 MAX_SECONDS 秒就自己停，别让内存无上限涨。
"""
from __future__ import annotations

import io
import threading
import time
import wave
from typing import Any, BinaryIO, Union

from loguru import logger

from src.utils.audio.mic import (
    SAMPLE_RATE,
    candidate_channels,
    candidate_rates,
    level_of,
    order_input_candidates,
    pick_input_device,
)

# 参考音频不需要很长：10~15 秒就足够克隆，60 秒是上限（16k 单声道也就 1.9MB）
MAX_SECONDS = 60.0
# 太短的片段克隆引擎也用不上（有些干脆报错），不到这个长度就如实让主播重录
MIN_SECONDS = 0.5
# 一小块 50ms：电平条 / 计时都按这个粒度刷新
BLOCK_SECONDS = 0.05
# 峰值低于这个就说「几乎没声音」，存还是照存，只给个提醒
QUIET_PEAK = -45.0


class RecorderError(RuntimeError):
    """打不开麦克风 / 没在录音：接口层转成 400，让主播看到原因。"""


def _sounddevice() -> Any:
    """延迟导入：只有点「录制」时才需要它（和 mic.py 一个口径）。"""
    import sounddevice as sd

    return sd


def _numpy() -> Any:
    import numpy as np

    return np


def write_wav(target: Union[str, Path, BinaryIO], samples: Any, rate: int) -> None:
    """单声道 float32 → 16bit PCM wav。

    用标准库 wave 写，不依赖 soundfile（那一个只在数字人转码时用）：录音这条路上
    少一个依赖就少一个打包后才发现缺件的风险。target 可以是路径，也可以是内存文件
    （「试听」直接把缓冲区的 PCM 写成字节流，不落盘）。
    """
    np = _numpy()
    data = np.asarray(samples, dtype="float32").reshape(-1)
    pcm = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2")
    handle_path = target if hasattr(target, "write") else str(target)
    with wave.open(handle_path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(rate) or SAMPLE_RATE)
        handle.writeframes(pcm.tobytes())


def _close_stream(stream: Any) -> None:
    """关流：stop / close 各自可能抛（设备被拔掉），一律吞掉，别挡住后续步骤。"""
    for name in ("stop", "close"):
        try:
            getattr(stream, name)()
        except Exception:  # noqa: BLE001 - 设备已经没了
            pass


class VoiceRecorder:
    """一次只录一条：start 打开麦克风并起采集线程，stop 停下但保留 PCM。

    stop 之后缓冲还在内存里，界面才能先「试听」、不满意「重录」、满意再「保存」；
    save 写盘并清空，cancel 直接丢弃。audio 域只做「校验落点 + 调这里」。
    """

    def __init__(self, max_seconds: float = MAX_SECONDS) -> None:
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stream: Any = None
        self._stop = threading.Event()
        self._frames: list[Any] = []
        self._rate = SAMPLE_RATE
        self._channels = 1
        self._device: int | None = None
        self._device_name = ""
        self._level = -100.0
        self._peak = -100.0
        self._seconds = 0.0
        self._error = ""
        self.max_seconds = float(max_seconds)

    # ── 状态 ──
    @property
    def recording(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "recording": self.recording,
                "seconds": round(self._seconds, 1),
                "level": round(self._level, 1),
                "peak": round(self._peak, 1),
                "device": self._device,
                "deviceName": self._device_name,
                "maxSeconds": int(self.max_seconds),
                "error": self._error,
                # 有一段录好但还没保存的音频（且已经停止）：界面据此亮出「试听 / 重录 / 保存」
                "pending": bool(self._frames) and not self.recording,
            }

    # ── 生命周期 ──
    def start(self, device: int | None = None) -> dict[str, Any]:
        """打开麦克风并开始采集；打不开就抛 RecorderError（带可读原因）。"""
        with self._lock:
            if self.recording:
                raise RecorderError("已经在录音了，先点「停止」再重录")

        sd = _sounddevice()
        np = _numpy()
        try:
            devices = [dict(dev) for dev in sd.query_devices()]
        except Exception as exc:  # noqa: BLE001 - 驱动异常 / 没有音频设备
            raise RecorderError(f"枚举麦克风失败：{type(exc).__name__}: {exc}") from exc
        try:
            host_names = [str(dict(api).get("name") or "") for api in sd.query_hostapis()]
        except Exception:  # noqa: BLE001 - 老版本或测试桩没有 query_hostapis：按原顺序试
            host_names = []
        try:
            default = tuple(sd.default.device or ())
            default_in = int(default[0]) if default else -1
        except Exception:  # noqa: BLE001
            default_in = -1

        picked = pick_input_device(devices, default_in, device)
        inputs = [
            idx for idx, dev in enumerate(devices) if int(dev.get("max_input_channels") or 0) > 0
        ]
        candidates: list[int] = [picked] if picked is not None else []
        candidates += [idx for idx in inputs if idx not in candidates]
        candidates = order_input_candidates(candidates, devices, host_names)
        if not candidates:
            raise RecorderError("没有可用的麦克风（系统里没有输入设备），先接一块麦克风再来录音")

        last_error = ""
        for index in candidates:
            dev = devices[index]
            name = str(dev.get("name") or f"设备 #{index}")
            for rate in candidate_rates(dev):
                for channels in candidate_channels(dev):
                    stream = None
                    try:
                        stream = sd.InputStream(
                            device=index,
                            channels=channels,
                            samplerate=rate,
                            blocksize=max(256, int(rate * BLOCK_SECONDS)),
                            dtype="float32",
                        )
                        stream.start()
                    except Exception as exc:  # noqa: BLE001 - 设备被占用 / 采样率不支持
                        last_error = f"{type(exc).__name__}: {exc}"
                        _close_stream(stream)
                        stream = None
                        continue
                    with self._lock:
                        self._stream = stream
                        self._frames = []
                        self._rate = int(rate)
                        self._channels = int(channels)
                        self._device = int(index)
                        self._device_name = name
                        self._level = -100.0
                        self._peak = -100.0
                        self._seconds = 0.0
                        self._error = ""
                        self._stop.clear()
                        self._thread = threading.Thread(
                            target=self._run, args=(np,), name="voice-recorder", daemon=True
                        )
                        self._thread.start()
                    logger.info(f"开始录音：#{index} {name} @{rate}Hz/{channels}ch")
                    return self.status()

        raise RecorderError(
            f"打不开麦克风（{last_error or '没有可用设备'}）："
            "先看系统设置 › 音频设备里的「输入设备」，或确认没有被别的程序独占"
        )

    def _run(self, np: Any) -> None:
        """采集线程：阻塞读 50ms 一块，攒进 frames；到上限就自己停（帧保留，等 stop / save）。"""
        stream = self._stream
        blocksize = max(256, int(self._rate * BLOCK_SECONDS))
        try:
            while not self._stop.is_set():
                try:
                    data, _overflowed = stream.read(blocksize)
                except Exception as exc:  # noqa: BLE001 - 设备被拔 / 驱动重置
                    with self._lock:
                        self._error = f"{type(exc).__name__}: {exc}"
                    logger.warning(f"录音中断：{self._error}")
                    break
                if data is None or len(data) == 0:
                    self._stop.wait(0.02)
                    continue
                block = np.asarray(data, dtype="float32")
                mono = block.mean(axis=1) if block.ndim > 1 and block.shape[1] > 1 else block.reshape(-1)
                with self._lock:
                    self._frames.append(mono.copy())
                    self._level = level_of(np, mono)
                    self._peak = max(self._peak, self._level)
                    self._seconds += mono.size / float(self._rate or SAMPLE_RATE)
                    reached = self._seconds >= self.max_seconds
                if reached:
                    logger.info(f"录音到达上限 {self.max_seconds:g} 秒，自动停止采集")
                    break
        finally:
            with self._lock:
                self._level = -100.0

    def stop(self) -> dict[str, Any]:
        """停止采集，音频留在内存里等 save() / preview_bytes()；没在录就报错。

        与 save() 分开：界面要能先「停止」，再依次「试听 / 重录 / 保存」。
        """
        with self._lock:
            started = self._thread is not None or bool(self._frames)
        if not started:
            raise RecorderError("当前没有在录音")
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        stream = self._stream
        self._stream = None
        if stream is not None:
            _close_stream(stream)
        with self._lock:
            self._thread = None
            self._level = -100.0
        return self.status()

    # ── 缓冲区（停止之后、保存之前） ──
    def samples(self) -> tuple[Any, int]:
        """把缓冲的帧拼成一段 float32 单声道 PCM（试听 / 保存共用）；没有就抛错。"""
        with self._lock:
            frames = list(self._frames)
            rate = self._rate
        if not frames:
            raise RecorderError("还没有录到音频，先录一段")
        return _numpy().concatenate(frames), rate

    def preview_bytes(self) -> bytes:
        """未保存的这一段转成 wav 字节（界面「试听」直接拿它播，不落盘）。"""
        samples, rate = self.samples()
        buffer = io.BytesIO()
        write_wav(buffer, samples, rate)
        return buffer.getvalue()

    def save(self, path: Path) -> float:
        """把缓冲的这段写成 wav 落盘，返回时长（秒）；写完清空缓冲。"""
        samples, rate = self.samples()
        write_wav(path, samples, rate)
        seconds = round(float(samples.size) / float(rate or SAMPLE_RATE), 1)
        self.cancel()
        return seconds

    def cancel(self) -> None:
        """丢弃这一段（重录 / 关窗 / 退出）：停采集、关流、清空缓冲，不抛异常。"""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        stream = self._stream
        self._stream = None
        _close_stream(stream)
        with self._lock:
            self._thread = None
            self._frames = []
            self._seconds = 0.0
            self._peak = -100.0
            self._level = -100.0
