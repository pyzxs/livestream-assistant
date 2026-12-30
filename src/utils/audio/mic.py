# -*- coding: UTF-8 -*-
"""麦克风电平监视 —— 「音频回避」用。

播报的时候如果主播自己在说话（或者别的程序在出声），把播报音量压下去，
说完再抬起来。sounddevice 的采集在独立线程里跑，事件循环不受影响。

三条现实约束（线上踩过）：
- 有些机器上 sd.default.device 的输入项是 -1（系统没设默认输入设备），
  直接 InputStream(device=None) 会抛 "Error querying device -1"；
  所以这里自己挑设备：配置的 → 系统默认的 → 第一个有输入通道的。
- 装了但没有可用麦克风是常态（无麦克风的虚拟机、远程桌面、系统隐私设置没放开）。
  这时只报一次、30 秒内不重试，并把 available=False 写进状态，
  让「音频回避」安静地降级，而不是每次保存配置都刷一条 WARNING。
- Windows 上 PortAudio 把同一块声卡按主机 API 各枚举一份，WDM-KS 只实现了回调接口，
  用阻塞式 InputStream.read() 打开必然失败：
  "Unanticipated host error [PaErrorCode -9999]: 'Blocking API not supported yet'
  [Windows WDM-KS error -9999]"。所以候选设备按主机 API 排（WASAPI/MME/DirectSound
  在前，WDM-KS 在后），阻塞打不开再退到回调采集 —— 只暴露 WDM-KS 输入的机器
  也能用上音频回避。
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any

from loguru import logger

RETRY_SECONDS = 30.0  # 麦克风打不开后多久才值得再试一次
SAMPLE_RATE = 16000
FIRST_DATA_SECONDS = 1.5  # 回调式打开后这么久还没有一帧数据，就当这个参数不可用

# 主机 API 可靠性排序（越小越先试）：WASAPI 延迟低，MME 兼容性最好，
# WDM-KS 只能走回调，放到最后。
HOST_API_ORDER = ("Windows WASAPI", "MME", "Windows DirectSound", "ASIO")
HOST_API_CALLBACK_ONLY = "WDM-KS"


def host_api_rank(host_api_name: str) -> int:
    """越小越先试；WDM-KS（不能用阻塞采集）排最后。"""
    text = str(host_api_name or "").upper()
    if HOST_API_CALLBACK_ONLY in text:
        return 100
    for rank, known in enumerate(HOST_API_ORDER):
        if known.upper() in text:
            return rank
    return 50


def order_input_candidates(
    candidates: list[int], devices: list[dict[str, Any]], host_names: list[str]
) -> list[int]:
    """按主机 API 重排候选设备（同档保持原顺序）。

    Windows 上同一块麦克风会在 MME / DirectSound / WASAPI / WDM-KS 下各出现一次，
    先试能阻塞采集的那几份，就不会一上来就撞 WDM-KS 的 "Blocking API not supported yet"。
    """

    def api_name(index: int) -> str:
        try:
            api = int(devices[index].get("hostapi") or 0)
        except (TypeError, ValueError, IndexError):
            return ""
        return host_names[api] if 0 <= api < len(host_names) else ""

    return sorted(candidates, key=lambda idx: host_api_rank(api_name(idx)))


def candidate_rates(device: dict[str, Any]) -> list[int]:
    """先 16k（够用又省 CPU），不行再退到设备默认/常见采样率。

    WASAPI 共享模式和 WDM-KS 经常拒绝 16k，直接报 Invalid sample rate / Invalid device。
    """
    rates: list[int] = []
    for rate in (SAMPLE_RATE, device.get("default_samplerate"), 48000, 44100):
        try:
            value = int(float(rate))
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in rates:
            rates.append(value)
    return rates


def candidate_channels(device: dict[str, Any]) -> list[int]:
    """单声道最省事；有些 WDM-KS 驱动只认原生声道数（给 1 声道能开但永远没有数据）。"""
    channels: list[int] = [1]
    try:
        most = int(device.get("max_input_channels") or 1)
    except (TypeError, ValueError):
        most = 1
    if 1 < most <= 2:
        channels.append(most)
    return channels


def level_of(np: Any, frames: Any) -> float:
    samples = np.asarray(frames, dtype="float32").reshape(-1)
    if samples.size == 0:
        return -100.0
    rms = float(np.sqrt(np.mean(np.square(samples))))
    return 20.0 * math.log10(max(rms, 1e-6))


def pick_input_device(
    devices: list[dict[str, Any]], default_input: int, preferred: int | None = None
) -> int | None:
    """挑一个真实存在的输入设备：配置的优先，其次系统默认，最后第一个能录音的。

    返回 None 表示这台机器上没有任何输入设备（音频回避只能停用）。
    """

    def usable(index: Any) -> bool:
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return False
        return 0 <= idx < len(devices) and int(devices[idx].get("max_input_channels") or 0) > 0

    for index in (preferred, default_input):
        if usable(index):
            return int(index)  # type: ignore[arg-type]
    for idx, dev in enumerate(devices):
        if int(dev.get("max_input_channels") or 0) > 0:
            return idx
    return None


def resolve_input_device(setting: str | None) -> int | None:
    """把配置里的设备序号 / 名称解析成 sounddevice 索引；None 表示交给监视器自己挑。"""
    text = str(setting or "").strip()
    if not text or text in ("default", "默认"):
        return None
    if text.isdigit():
        return int(text)
    try:
        import sounddevice as sd

        devices = list(sd.query_devices())
    except Exception:  # noqa: BLE001 - 枚举失败就当没配
        return None
    for idx, dev in enumerate(devices):
        if int(dev.get("max_input_channels") or 0) > 0 and text.lower() in str(dev.get("name", "")).lower():
            return idx
    return None


class MicMonitor:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._level = -100.0
        self._peak = -100.0
        self._device: int | None = None
        self._device_name = ""
        self._error = ""
        self._available = False
        self._retry_after = 0.0
        self._speaking_until = 0.0

    # ── 生命周期 ──
    def start(self, device: int | None = None, chunk: float = 0.05) -> None:
        if self._thread is not None and not self._thread.is_alive():
            self._thread = None  # 上一轮已经结束（多半是没设备），别把它当成"正在运行"
        if self._thread is not None:
            return
        if device != self._device:
            self._retry_after = 0.0  # 换了设备就立刻重试
        if time.monotonic() < self._retry_after:
            return  # 刚失败过：别在每次保存配置时反复重试、反复刷日志
        self._device = device
        self._error = ""
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, args=(chunk,), name="mic-monitor", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._level = -100.0
        self._available = False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def available(self) -> bool:
        return self._available

    def can_retry(self) -> bool:
        """刚失败过（30 秒内）时为 False：配置保存很频繁，别每次都去枚举设备。

        runtime._refresh_mic 在 start 之前会先调 resolve_input_device()（同步的
        sd.query_devices()，设备多、驱动异常时要几百毫秒到几秒），没有这道闸门时
        每次保存配置都会在事件循环里扫一遍麦克风。
        """
        return time.monotonic() >= self._retry_after

    # ── 采集 ──
    def _run(self, chunk: float) -> None:
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as exc:  # pragma: no cover - 环境缺依赖
            self._fail(f"麦克风监视不可用：{exc}")
            return
        try:
            devices = [dict(dev) for dev in sd.query_devices()]
        except Exception as exc:  # noqa: BLE001
            self._fail(f"枚举麦克风失败：{type(exc).__name__}: {exc}")
            return
        try:
            host_names = [str(dict(api).get("name") or "") for api in sd.query_hostapis()]
        except Exception:  # noqa: BLE001 - 老版本或测试桩没有 query_hostapis：按原顺序试
            host_names = []
        try:
            default = tuple(sd.default.device or ())
            default_in = int(default[0]) if default else -1
        except Exception:  # noqa: BLE001
            default_in = -1

        picked = pick_input_device(devices, default_in, self._device)
        inputs = [
            idx for idx, dev in enumerate(devices) if int(dev.get("max_input_channels") or 0) > 0
        ]
        candidates: list[int] = [picked] if picked is not None else []
        candidates += [idx for idx in inputs if idx not in candidates]
        candidates = order_input_candidates(candidates, devices, host_names)
        if not candidates:
            self._fail("没有可用的麦克风（系统里没有输入设备）；音频回避已停用，播报不受影响")
            return

        last_error = ""
        try:
            for index in candidates:
                if self._stop.is_set():
                    return
                name = str(devices[index].get("name") or f"设备 #{index}")
                ok, error = self._capture_blocking(sd, np, devices[index], index, name, chunk)
                if ok:
                    return
                last_error = error or last_error
                if self._stop.is_set():
                    return
                ok, error = self._capture_callback(sd, np, devices[index], index, name, chunk)
                if ok:
                    return
                last_error = error or last_error
            self._fail(f"没有可用的麦克风（{last_error}）；音频回避已停用，播报不受影响")
        finally:
            self._level = -100.0
            self._available = False

    def _capture_blocking(
        self, sd: Any, np: Any, device: dict[str, Any], index: int, name: str, chunk: float
    ) -> tuple[bool, str]:
        """阻塞式采集，MME / DirectSound / WASAPI 都支持。返回（是否采到数据, 最后一次错误）。"""
        last_error = ""
        for rate in candidate_rates(device):
            if self._stop.is_set():
                return False, last_error
            try:
                stream = sd.InputStream(
                    device=index, channels=1, samplerate=rate,
                    blocksize=max(256, int(rate * chunk)),
                )
                with stream:
                    self._mark_open(index, name, rate)
                    while not self._stop.is_set():
                        data, _ = stream.read(stream.blocksize)
                        if data is None or len(data) == 0:
                            self._stop.wait(0.02)
                            continue
                        self._level = level_of(np, data)
                        self._peak = max(self._peak * 0.92, self._level)
                return True, ""
            except Exception as exc:  # noqa: BLE001 - 设备被占用/打不开，换参数或换设备
                last_error = f"{type(exc).__name__}: {exc}"
                logger.debug(f"麦克风 #{index} {name} @{rate}Hz 阻塞采集失败：{last_error}")
                if "Blocking API not supported" in last_error:
                    return False, last_error  # WDM-KS：换采样率也一样，直接走回调
        return False, last_error

    def _capture_callback(
        self, sd: Any, np: Any, device: dict[str, Any], index: int, name: str, chunk: float
    ) -> tuple[bool, str]:
        """回调式采集：WDM-KS 只支持这一种（阻塞式必然报 Blocking API not supported yet）。"""
        last_error = ""
        first_data = [0.0]
        for rate in candidate_rates(device):
            for channels in candidate_channels(device):
                if self._stop.is_set():
                    return False, last_error
                first_data[0] = 0.0

                def callback(indata, frames, time_info, status, _np=np):
                    first_data[0] = time.monotonic()
                    self._level = level_of(_np, indata)
                    self._peak = max(self._peak * 0.92, self._level)

                try:
                    with sd.InputStream(
                        device=index, channels=channels, samplerate=rate,
                        blocksize=max(256, int(rate * chunk)), callback=callback,
                    ):
                        deadline = time.monotonic() + FIRST_DATA_SECONDS
                        while (
                            not self._stop.is_set()
                            and not first_data[0]
                            and time.monotonic() < deadline
                        ):
                            self._stop.wait(0.02)
                        if not first_data[0]:
                            last_error = (
                                f"#{index} {name} 打开后 {FIRST_DATA_SECONDS:g} 秒没有音频数据"
                            )
                            logger.debug(f"{last_error}（{channels} 声道 @{rate}Hz），换参数再试")
                            continue
                        self._mark_open(index, name, rate)
                        while not self._stop.is_set():
                            self._stop.wait(0.05)
                    return True, ""
                except Exception as exc:  # noqa: BLE001
                    last_error = f"{type(exc).__name__}: {exc}"
                    logger.debug(
                        f"麦克风 #{index} {name} @{rate}Hz/{channels}ch 回调采集失败：{last_error}"
                    )
        return False, last_error

    def _mark_open(self, index: int, name: str, rate: int) -> None:
        self._device = index
        self._device_name = name
        self._available = True
        self._error = ""
        logger.info(f"麦克风已打开：#{index} {name} @{rate}Hz")

    def _fail(self, message: str) -> None:
        """记录失败原因，并且 30 秒内不再重试（避免配置保存时反复刷同一条日志）。"""
        self._available = False
        self._error = message
        self._retry_after = time.monotonic() + RETRY_SECONDS
        logger.warning(message)

    # ── 判定 ──
    @property
    def level(self) -> float:
        return round(self._level, 1)

    @property
    def peak(self) -> float:
        return round(self._peak, 1)

    def speaking(self, threshold: float = -30.0, hold: float = 0.35) -> bool:
        """当前是否有人声：超过阈值就把说话状态延长 hold 秒，避免字间停顿抖动。"""
        if not self.running:
            return False
        now = time.monotonic()
        if self._level >= threshold:
            self._speaking_until = now + hold
            return True
        return now < self._speaking_until

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "available": self._available,
            "level": self.level,
            "peak": self.peak,
            "device": self._device,
            "deviceName": self._device_name,
            "error": self._error,
        }


mic = MicMonitor()
