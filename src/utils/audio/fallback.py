# -*- coding: UTF-8 -*-
"""播放输出的三级兜底：sounddevice → Windows MCI → PowerShell SoundPlayer。

为什么需要：唯一通道是 sounddevice 时，声卡被别的软件独占、驱动异常、或者设备根本
不支持常见采样率，主播听到的就是一整场静音。这里把三种系统能力包成同一套 sink
接口，AudioPlayer 按顺序试，谁成了就记住谁，失败记一条 warning 再降级。

约定：
- sink 只负责「把一个已经转好的 wav 播完」，采样率由 AudioPlayer 决定；
- 失败一律抛 SinkError；sounddevice 通道保留原始 PortAudioError 不包装，
  好让上层识别「设备不认这个采样率」并换一个重试；
- 非 Windows 上 MCI / SoundPlayer 直接 available=False，模块 import 不会炸。
"""
from __future__ import annotations

import ctypes
import itertools
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from loguru import logger

from src.core.proc import hidden_kwargs

IS_WIN = os.name == "nt"

try:                      # Windows 上一定有；没有 PortAudio 运行库时整条 sounddevice 通道不可用
    import sounddevice as sd
except Exception:         # noqa: BLE001 - 缺库不许让整个模块 import 失败
    sd = None

try:
    import numpy as np
except Exception:         # noqa: BLE001
    np = None

try:
    import soundfile as sf
except Exception:         # noqa: BLE001
    sf = None


class SinkError(RuntimeError):
    """某个播放通道失败（AudioPlayer 据此降级到下一个通道）。"""


class AudioSink:
    """播放通道接口：把一个 wav 播完再返回，失败抛异常。"""

    name = "sink"
    label = "未知通道"
    available = False
    # True：文件采样率必须和要开的输出流一致（sounddevice 直接开流，不做重采样）
    needs_exact_rate = False

    def play(self, wav_path: Path, device: str | None = None,
             volume: float = 1.0, samplerate: int | None = None) -> None:
        raise SinkError(f"{self.label} 没有实现播放")

    def stop(self) -> None:
        """打断正在播的这一条；没在播时调用必须无害。"""


class SoundDeviceSink(AudioSink):
    """主通道：sounddevice 直接开输出流，能被 OBS 按设备采集。"""

    name = "sounddevice"
    label = "sounddevice"
    available = sd is not None and sf is not None and np is not None
    needs_exact_rate = True

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._stream: Any = None

    def play(self, wav_path: Path, device: str | None = None,
             volume: float = 1.0, samplerate: int | None = None) -> None:
        if sd is None or sf is None or np is None:
            raise SinkError("sounddevice / soundfile / numpy 不可用")
        # 懒导入：player 模块先 import 本模块，模块级反向 import 会成环
        from src.utils.audio.player import resolve_output_device

        self._stop.clear()
        data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        if samplerate and int(samplerate) != int(sr):
            raise SinkError(f"文件采样率 {int(sr)} Hz 与要开的输出流 {int(samplerate)} Hz 不一致")
        if volume and abs(volume - 1.0) > 0.01:
            data = np.clip(data * volume, -1.0, 1.0)
        dev_index = resolve_output_device(device)
        # 按 0.1 秒切片写入，便于随时打断
        block = max(1, int(sr * 0.1))
        try:
            with sd.OutputStream(
                samplerate=sr,
                channels=data.shape[1],
                dtype="float32",
                device=dev_index,
            ) as stream:
                self._stream = stream
                for start in range(0, len(data), block):
                    if self._stop.is_set():
                        break
                    stream.write(data[start : start + block])
        finally:
            self._stream = None

    def stop(self) -> None:
        self._stop.set()
        if sd is None:
            return
        try:
            sd.stop()          # 把当前活动的流掐掉，阻塞在 write 上的线程立刻返回
        except Exception:      # noqa: BLE001 - 停播失败不能往上抛
            pass


# ── Windows MCI（winmm.dll） ──
_mci_alias_seq = itertools.count(1)
_winmm: Any = None


def _load_winmm():
    """winmm.dll 懒加载：只在 Windows 上、真要用 MCI 时才碰 ctypes。"""
    global _winmm
    if _winmm is not None:
        return _winmm
    if not IS_WIN:
        raise SinkError("MCI 只在 Windows 上可用")
    try:
        _winmm = ctypes.WinDLL("winmm")
    except Exception as exc:  # noqa: BLE001
        raise SinkError(f"加载 winmm.dll 失败：{exc}") from exc
    return _winmm


def _mci_send(mci, command: str) -> tuple[int, str]:
    """发一条 MCI 命令；返回 (错误码, 错误文案)，0 表示成功。"""
    buf = ctypes.create_unicode_buffer(512)
    code = int(mci.mciSendStringW(command, buf, len(buf), None))
    if not code:
        return 0, ""
    err = ctypes.create_unicode_buffer(512)
    try:
        mci.mciGetErrorStringW(code, err, len(err))
    except Exception:         # noqa: BLE001
        pass
    return code, err.value or f"错误码 {code}"


class MciSink(AudioSink):
    """Windows 自带的 MCI 播放器：绕开 sounddevice/PortAudio，系统混音器自己重采样。"""

    name = "mci"
    label = "Windows MCI"
    available = IS_WIN
    needs_exact_rate = False

    def __init__(self) -> None:
        self._alias = ""

    def play(self, wav_path: Path, device: str | None = None,
             volume: float = 1.0, samplerate: int | None = None) -> None:
        if not IS_WIN:
            raise SinkError("MCI 只在 Windows 上可用")
        mci = _load_winmm()
        # 别名全局唯一：同时播放两路时不会互相顶掉
        alias = f"livestream{os.getpid()}_{next(_mci_alias_seq)}"
        path = str(Path(wav_path).resolve())
        code, msg = _mci_send(mci, f'open "{path}" type mpegvideo alias {alias}')
        if code:
            raise SinkError(f"MCI 打不开音频（{msg}）：{path}")
        self._alias = alias
        try:
            if volume is not None and abs(float(volume) - 1.0) > 0.01:
                vol = int(max(0.0, min(1.0, float(volume))) * 1000)
                _mci_send(mci, f"setaudio {alias} volume to {vol}")
            code, msg = _mci_send(mci, f"play {alias} wait")
            if code:
                raise SinkError(f"MCI 播放失败（{msg}）")
        finally:
            # 无论成功失败都要 close，否则句柄/设备资源会一直挂着
            _mci_send(mci, f"close {alias}")
            self._alias = ""

    def stop(self) -> None:
        alias = self._alias
        if not alias or not IS_WIN:
            return
        try:
            _mci_send(_load_winmm(), f"stop {alias}")
        except Exception:     # noqa: BLE001
            pass


class SoundPlayerSink(AudioSink):
    """最后兜底：让 PowerShell 的 System.Media.SoundPlayer 同步播完一个 wav。

    这条路径音质最差（没有设备选择、没有音量 API），但它是纯 .NET 播放，
    几乎不会因为驱动/独占失败——主播「完全没声音」时靠它救场。
    """

    name = "soundplayer"
    label = "PowerShell SoundPlayer"
    available = IS_WIN
    needs_exact_rate = False

    def __init__(self) -> None:
        self._proc: Any = None

    def play(self, wav_path: Path, device: str | None = None,
             volume: float = 1.0, samplerate: int | None = None) -> None:
        if not IS_WIN:
            raise SinkError("SoundPlayer 只在 Windows 上可用")
        target = Path(wav_path)
        temp: Path | None = None
        try:
            if volume is not None and abs(float(volume) - 1.0) > 0.01:
                scaled = self._scaled_copy(target, float(volume))
                if scaled is not None:
                    target, temp = scaled, scaled
            script = "(New-Object Media.SoundPlayer '{}').PlaySync()".format(
                str(target.resolve()).replace("'", "''")
            )
            # 打包版是 --windowed：hidden_kwargs() 不给子进程建控制台窗口（否则黑闪一下）；
            # stdout/stderr 直接丢弃，不接管道（受限环境下管道会被拒）。
            try:
                self._proc = self._spawn(script, "powershell")
            except FileNotFoundError:
                # 打包版/精简 PATH 里可能找不到 powershell：退回绝对路径再试一次
                self._proc = self._spawn(script, str(self._powershell_path()))
            code = self._proc.wait()
            if code != 0:
                raise SinkError(f"SoundPlayer 退出码 {code}")
        finally:
            self._proc = None
            if temp is not None:
                try:
                    temp.unlink()
                except OSError:
                    pass

    @staticmethod
    def _powershell_path() -> Path:
        root = os.environ.get("SystemRoot") or r"C:\Windows"
        return Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

    @staticmethod
    def _spawn(script: str, exe: str):
        """起 PowerShell 子进程：不建控制台窗口、不接管道（受限环境下管道会被拒）。"""
        return subprocess.Popen(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **hidden_kwargs(),
        )

    @staticmethod
    def _scaled_copy(source: Path, volume: float) -> Path | None:
        """SoundPlayer 没有音量参数：先按音量缩放出临时 wav 再播。"""
        if sf is None or np is None:
            return None
        try:
            data, sr = sf.read(str(source), dtype="float32", always_2d=True)
            data = np.clip(data * volume, -1.0, 1.0)
            with tempfile.NamedTemporaryFile(prefix="livestream-sp-", suffix=".wav", delete=False) as fh:
                target = Path(fh.name)
            sf.write(str(target), data, int(sr), subtype="PCM_16")
            return target
        except Exception as exc:  # noqa: BLE001 - 缩放失败就原样播，别因此没声
            logger.debug("SoundPlayer 音量缩放失败，改播原始文件：{}", exc)
            return None

    def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:     # noqa: BLE001
            pass


def build_sinks() -> list[AudioSink]:
    """按优先级造出本机可用的通道链：sounddevice → MCI → PowerShell。"""
    sinks: list[AudioSink] = []
    for cls in (SoundDeviceSink, MciSink, SoundPlayerSink):
        try:
            sink = cls()
        except Exception as exc:  # noqa: BLE001 - 某个通道初始化失败不影响别的通道
            logger.debug("播放通道 {} 初始化失败：{}", cls.__name__, exc)
            continue
        if sink.available:
            sinks.append(sink)
        else:
            logger.debug("播放通道 {} 在本机不可用，跳过", sink.label)
    return sinks
