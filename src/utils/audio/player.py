# -*- coding: UTF-8 -*-
"""音频转码与播放：ffmpeg 转 wav + 三级播放通道（sounddevice → MCI → PowerShell）。

采样率不再写死成 24kHz：先用设备自己报的默认采样率，设备不认就按
48000/44100/32000/24000 逐个「重新用 ffmpeg 转一次再播」，并把成功的那个记住。
以前固定 24kHz 时，设备不支持就每条都抛 PortAudioError，主播听到的是一整场静音。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import sounddevice as sd
import soundfile as sf
from loguru import logger

from src.core.ffmpeg import find_ffmpeg
from src.core.proc import hidden_kwargs
from src.utils.audio.fallback import AudioSink, SinkError, build_sinks


class AudioError(RuntimeError):
    pass


# 常见输出采样率：顺序就是「设备不认首选值」时依次往下退的顺序
COMMON_SAMPLE_RATES: tuple[int, ...] = (48000, 44100, 32000, 24000)
# 与 TTS 缓存/转码默认值保持一致，别改：改了等于让所有旧缓存失效
DEFAULT_SAMPLERATE = 24000

# ── 首尾静音裁剪（TTS 合成专用，素材/本地上传的音频不裁）──
# TTS 返回的音频两端自带静音（2026-12 实测 Edge：头部 ~0.15 秒、尾部 0.5~0.9 秒，
# 而且是精确到 0.000 的数字静音），以前原样转码落进缓存，于是队列里两条播报之间
# 平白多出一秒左右的空白——主播听到的就是「播完一条停一下才接着播第二条」。
# 这里在转码那一步一起裁掉：头部留 40ms（开口别太突兀），尾部留 120ms 当句间呼吸，
# 剩下的间隔交给 audio.gap_ms。
TRIM_HEAD_SECONDS = 0.04
TRIM_TAIL_SECONDS = 0.12
TRIM_THRESHOLD = "-50dB"
TRIM_FILTERS: tuple[str, ...] = (
    # 1) 砍掉开头静音，只留 40ms
    f"silenceremove=start_periods=1:start_threshold={TRIM_THRESHOLD}"
    f":start_silence={TRIM_HEAD_SECONDS}",
    # 2) 倒放 → 砍掉（原来的）结尾静音，只留 120ms → 再倒回来
    "areverse",
    f"silenceremove=start_periods=1:start_threshold={TRIM_THRESHOLD}"
    f":start_silence={TRIM_TAIL_SECONDS}",
    "areverse",
)


# ffmpeg 的定位搬到 src/core/ffmpeg.py：包内自带 vendor\ffmpeg 优先，打包版装完即用。
# 这里保留同名符号，测试与旧调用方仍然 patch/import src.utils.audio.player.find_ffmpeg。


def _run_ffmpeg(args: list[str], stdout: bool = False) -> bytes | None:
    exe = find_ffmpeg()
    if not exe:
        raise AudioError("未找到 ffmpeg：安装包里应自带 vendor\\ffmpeg\\ffmpeg.exe，缺失说明安装不完整，请重新安装")
    # hidden_kwargs()：打包版没有控制台，不隐藏的话每次 TTS 转码都会黑闪一个 cmd 窗口
    proc = subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", *args],
        capture_output=stdout,
        check=False,
        **hidden_kwargs(),
    )
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "ignore")[:300]
        raise AudioError(f"ffmpeg 失败（{proc.returncode}）：{err}")
    return proc.stdout if stdout else None


async def convert_to_wav(
    raw: bytes | str | Path,
    target: Path,
    speed: float = 1.0,
    volume: float = 1.0,
    target_sr: int = DEFAULT_SAMPLERATE,
    trim: bool = False,
) -> Path:
    """把音频字节或音频文件转成 wav（默认 24kHz 单声道），并按需变速、调音量。

    target_sr：输出采样率。默认 24000 时行为与改造前完全一致；设备不支持 24kHz
    时由播放器传别的采样率，让 ffmpeg 直接转好，避免「转一次播不了再重转」的浪费。

    trim：顺带裁掉首尾静音（见 TRIM_FILTERS）。**只有 TTS 合成传 True**：
    主播自己上传 / 录制的素材要原样播，不能替他剪。
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        rate = int(target_sr) if target_sr else DEFAULT_SAMPLERATE
    except (TypeError, ValueError):
        rate = DEFAULT_SAMPLERATE
    if rate <= 0:
        rate = DEFAULT_SAMPLERATE
    filters: list[str] = []
    if abs(speed - 1.0) > 0.01:
        speed = max(0.5, min(2.0, speed))
        filters.append(f"atempo={speed:.3f}")
    if abs(volume - 1.0) > 0.01:
        filters.append(f"volume={max(0.0, min(4.0, volume)):.3f}")

    def _work() -> Path:
        temp_src: str | None = None
        if isinstance(raw, (str, Path)):
            given = Path(raw)
            if not given.exists():
                raise AudioError(f"音频源不存在：{given}")
            src = str(given)
        else:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".src") as fh:
                fh.write(raw)
                fh.flush()
                temp_src = fh.name
            src = temp_src

        def _args(extra: tuple[str, ...] | list[str] = ()) -> list[str]:
            chain = filters + list(extra)
            args = ["-y", "-i", src, "-ac", "1", "-ar", str(rate), "-f", "wav"]
            if chain:
                args += ["-af", ",".join(chain)]
            args.append(str(target))
            return args

        try:
            try:
                _run_ffmpeg(_args(TRIM_FILTERS if trim else ()))
                if trim and _wav_frames(target) <= 0:
                    raise AudioError("裁剪首尾静音后没有剩下音频")
            except AudioError as exc:
                if not trim:
                    raise
                # 整条都是静音，或者这版 ffmpeg 不认 silenceremove：退回不裁剪。
                # 宁可多留点静音，也不能把这条播报变成没声音。
                logger.warning("首尾静音裁剪失败，改用未裁剪的音频：{}", exc)
                _run_ffmpeg(_args())
            return target
        finally:
            if temp_src:
                try:
                    os.unlink(temp_src)
                except OSError:
                    pass

    return await asyncio.to_thread(_work)


def list_devices() -> list[dict[str, Any]]:
    devices = []
    try:
        raw = sd.query_devices()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"枚举音频设备失败：{exc}")
        return devices
    for idx, dev in enumerate(raw):
        devices.append(
            {
                "index": idx,
                "name": dev.get("name", ""),
                "hostapi": sd.query_hostapis(dev["hostapi"])["name"] if dev.get("hostapi") is not None else "",
                "max_output_channels": dev.get("max_output_channels", 0),
                "max_input_channels": dev.get("max_input_channels", 0),
                "default_samplerate": dev.get("default_samplerate", 0),
            }
        )
    return devices


def resolve_output_device(setting: str | None) -> int | None:
    """把配置里的设备名/序号解析成 sounddevice 设备索引；None 表示系统默认。"""
    if not setting or setting in ("default", "默认"):
        return None
    setting = str(setting).strip()
    if setting.isdigit():
        return int(setting)
    for dev in list_devices():
        if dev["max_output_channels"] > 0 and setting.lower() in dev["name"].lower():
            return dev["index"]
    return None


def samplerate_fallbacks(preferred: int | None) -> list[int]:
    """生成候选采样率：首选在前，其余按 48000/44100/32000/24000 去重补齐。

    去重是为了「首选本身就是 44100」时不重复试一遍同样的值（同样的值失败一次就够了）。
    """
    rates: list[int] = []
    try:
        first = int(preferred) if preferred else 0
    except (TypeError, ValueError):
        first = 0
    if first > 0:
        rates.append(first)
    for rate in COMMON_SAMPLE_RATES:
        if rate not in rates:
            rates.append(rate)
    return rates


def pick_samplerate(device: str | None = None) -> int:
    """挑首选采样率：能问到设备的 default_samplerate 就用它，问不到退到 48000。

    绝大多数声卡默认是 48000 或 44100；以前固定用 24000，很多板载声卡/独占模式的
    驱动直接拒绝，于是整场静音。
    """
    try:
        index = resolve_output_device(device)
        if index is None:
            # 没指定设备时看系统默认输出设备
            try:
                default_out = sd.default.device[1]
                index = int(default_out) if default_out is not None and int(default_out) >= 0 else None
            except Exception:  # noqa: BLE001
                index = None
        for dev in list_devices():
            if index is not None and dev["index"] != index:
                continue
            rate = int(round(float(dev.get("default_samplerate") or 0)))
            if rate > 0:
                return rate
    except Exception as exc:  # noqa: BLE001 - 问不到就用通用值，不许把播放直接搞死
        logger.debug(f"读取设备默认采样率失败，改用 {COMMON_SAMPLE_RATES[0]} Hz：{exc}")
    return COMMON_SAMPLE_RATES[0]


def _probe_samplerate(path: Path) -> int | None:
    """读文件的采样率；读不出来（不是 libsndfile 认识的音频）返回 None，交给 ffmpeg 重转。"""
    try:
        info = sf.info(str(path))
        rate = int(info.samplerate)
    except Exception:  # noqa: BLE001
        return None
    return rate if rate > 0 else None


def _wav_frames(path: Path) -> int:
    """这个 wav 有多少帧；读不出来（文件不存在 / 不是音频）返回 0。"""
    try:
        return int(sf.info(str(path)).frames)
    except Exception:  # noqa: BLE001
        return 0


def _is_port_audio_error(exc: BaseException) -> bool:
    """只有「设备不认这个采样率」才值得换个采样率重试；设备被独占之类的换也没用。"""
    try:
        if isinstance(exc, sd.PortAudioError):
            return True
    except Exception:  # noqa: BLE001
        pass
    return isinstance(exc, SinkError) and "采样率" in str(exc)


# ── 重采样缓存：同一条 TTS 反复播，每次都重跑 ffmpeg 会白等几十毫秒 ──
_PLAY_CACHE: Path | None = None
_PLAY_CACHE_FAILED = False
_PLAY_CACHE_LIMIT = 64


def play_cache_dir() -> Path | None:
    """重采样缓存目录（放系统临时目录，打包版也有写权限）；不可用时返回 None。"""
    global _PLAY_CACHE, _PLAY_CACHE_FAILED
    if _PLAY_CACHE is not None and _PLAY_CACHE.is_dir():
        return _PLAY_CACHE
    if _PLAY_CACHE_FAILED:
        return None
    try:
        base = Path(tempfile.gettempdir()) / "livestream-play-cache"
        base.mkdir(parents=True, exist_ok=True)
        _PLAY_CACHE = base
        return base
    except OSError as exc:
        logger.warning(f"播放缓存目录不可用，改用一次性临时文件：{exc}")
        _PLAY_CACHE_FAILED = True
        return None


def _prune_cache(cache: Path) -> None:
    """缓存文件太多会占盘：超出上限先删最旧的。"""
    try:
        files = [p for p in cache.glob("*.wav") if p.is_file()]
        if len(files) <= _PLAY_CACHE_LIMIT:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    for old in files[: len(files) - _PLAY_CACHE_LIMIT]:
        try:
            old.unlink()
        except OSError:
            pass


class AudioPlayer:
    """串行播放器：同一时刻只播一条，支持立即打断，并自带三条播放通道的降级链。"""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._playing = False
        self._current: str = ""
        self._samplerate: int | None = None      # 上次成功的采样率，成功过就直接用
        self._sink_name: str = ""                # 上次成功的播放通道
        self._sinks: list[AudioSink] = build_sinks()

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def current(self) -> str:
        return self._current

    def current_sink_name(self) -> str:
        """当前生效的播放通道名（前端状态展示用）。"""
        if self._sink_name:
            return self._sink_name
        return self._sinks[0].name if self._sinks else ""

    def stop(self) -> None:
        self._stop.set()
        for sink in self._sinks:
            try:
                sink.stop()
            except Exception:  # noqa: BLE001 - 停播失败不能往上抛
                pass

    async def play(self, wav_path: Path | str, device: str | None = None, volume: float = 1.0) -> None:
        # 调用方可能传 str（路由、TTS 结果字典里都是字符串），统一成 Path
        wav_path = Path(wav_path)
        self._stop.clear()
        self._playing = True
        self._current = wav_path.name
        try:
            await asyncio.to_thread(self._play_blocking, wav_path, device, volume)
        finally:
            self._playing = False
            self._current = ""

    def _ordered_sinks(self) -> list[AudioSink]:
        """上次成功的通道排最前：正常情况下一条都不用多试。"""
        return sorted(self._sinks, key=lambda s: 0 if s.name == self._sink_name else 1)

    def _resampled(self, source: Path, rate: int, temp_files: list[Path]) -> Path | None:
        """按目标采样率重转一份 wav。

        源文件可能是任意格式（mp3/m4a/wav 什么都可能），所以一律让 ffmpeg 重转，
        不假设它已经是目标采样率的 wav。
        """
        rate = int(rate)
        cache = play_cache_dir()
        target: Path | None = None
        if cache is not None:
            try:
                stamp = f"{source.resolve()}|{source.stat().st_mtime_ns}|{rate}"
            except OSError:
                stamp = f"{source}|{rate}"
            key = hashlib.sha1(stamp.encode("utf-8")).hexdigest()[:16]
            target = cache / f"{key}-{rate}.wav"
            if target.exists() and target.stat().st_size > 0:
                return target
            _prune_cache(cache)
        else:
            try:
                with tempfile.NamedTemporaryFile(prefix="livestream-play-", suffix=".wav", delete=False) as fh:
                    target = Path(fh.name)
            except OSError as exc:
                logger.warning(f"创建重采样临时文件失败：{exc}")
                return None
            temp_files.append(target)
        try:
            _run_ffmpeg(["-y", "-i", str(source), "-ac", "1", "-ar", str(rate), "-f", "wav", str(target)])
        except Exception as exc:  # noqa: BLE001 - 这一档采样率不通而已，还有别的通道
            logger.warning(f"重采样到 {rate} Hz 失败：{exc}")
            try:
                target.unlink()
            except OSError:
                pass
            return None
        try:
            return target if target.exists() and target.stat().st_size > 0 else None
        except OSError:
            return None

    def _try_sink(
        self,
        sink: AudioSink,
        wav_path: Path,
        device: str | None,
        volume: float,
        temp_files: list[Path],
        errors: list[str],
    ) -> tuple[bool, list[int]]:
        """试一个播放通道；返回（是否播成功，试过的采样率列表）。"""
        tried: list[int] = []
        if not sink.needs_exact_rate:
            # 系统自己会重采样的通道（MCI / SoundPlayer）：直接播源文件，不折腾采样率
            try:
                sink.play(wav_path, device=device, volume=volume, samplerate=None)
                self._sink_name = sink.name
                return True, tried
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sink.label}：{exc}")
                logger.warning(f"播放通道 {sink.label} 失败，降级下一个通道：{exc}")
                return False, tried

        preferred = self._samplerate or pick_samplerate(device)
        for rate in samplerate_fallbacks(preferred):
            if self._stop.is_set():
                return True, tried        # 用户主动停播，不算失败
            tried.append(rate)
            prepared = wav_path
            if _probe_samplerate(wav_path) != rate:
                prepared = self._resampled(wav_path, rate, temp_files)
                if prepared is None:
                    continue
            try:
                sink.play(prepared, device=device, volume=volume, samplerate=rate)
                self._samplerate = rate   # 记住：后面的播报直接用这个，不再逐条试错
                self._sink_name = sink.name
                return True, tried
            except Exception as exc:  # noqa: BLE001
                if not _is_port_audio_error(exc):
                    # 不是采样率的锅（设备被独占、通道数不对…），换采样率没意义，直接降级
                    errors.append(f"{sink.label}：{exc}")
                    logger.warning(f"播放通道 {sink.label} 失败，降级下一个通道：{exc}")
                    return False, tried
                logger.warning(f"播放通道 {sink.label} 不接受 {rate} Hz，换下一个采样率重试：{exc}")
        errors.append(
            f"{sink.label}：设备不支持常见采样率（试过 " + "/".join(str(r) for r in tried) + " Hz）"
        )
        logger.warning(f"播放通道 {sink.label} 试遍常见采样率都不行，降级下一个通道")
        return False, tried

    def _play_blocking(self, wav_path: Path, device: str | None, volume: float) -> None:
        if not self._sinks:
            raise AudioError("播放失败：没有可用的播放通道（sounddevice、MCI、SoundPlayer 都不可用）")
        temp_files: list[Path] = []
        errors: list[str] = []
        tried_rates: list[int] = []
        try:
            for sink in self._ordered_sinks():
                if self._stop.is_set():
                    return
                ok, rates = self._try_sink(sink, wav_path, device, volume, temp_files, errors)
                tried_rates += [r for r in rates if r not in tried_rates]
                if ok:
                    return
            # 三条通道全跪了才抛错，文案要能直接看出是采样率不匹配
            detail = "；".join(errors[-3:]) or "未知原因"
            if tried_rates:
                raise AudioError(
                    "播放失败：设备不支持常见采样率（试过 "
                    + "/".join(str(r) for r in tried_rates)
                    + f" Hz）；各通道错误：{detail}"
                )
            raise AudioError(f"播放失败：所有播放通道都不可用（{detail}）")
        finally:
            for path in temp_files:
                try:
                    path.unlink()
                except OSError:
                    pass
