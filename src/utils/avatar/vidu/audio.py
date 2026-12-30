# -*- coding: UTF-8 -*-
"""音频格式转换：任意音频字节 → s16le / 24kHz / mono 裸 PCM（Vidu 要的精确格式）。

提取自 cyber-xiaoya-live-main（AGPL-3.0，作者天工开帧）的 src/tts/audio.py，
按本项目改写：参考实现自己 shutil.which 找 ffmpeg、用 tempfile 落地再 subprocess.run，
本项目已有统一的定位器 src/core/ffmpeg.py（包内 vendor/ffmpeg 优先）和
src/core/proc.py（子进程隐藏控制台），所以改成从 stdin 喂、stdout 收，不落临时文件。

为什么必须 ffmpeg：本项目 TTS 出来的可能是 wav，关键词/点播的可能是 mp3、m4a、ogg，
而 Vidu 只认裸 PCM（s16le / 24kHz / mono，48 字节 = 1 毫秒，官方建议 20ms=960 字节一帧）。

失败一律抛 AvatarError（中文、点明是 ffmpeg 的问题），不让 FileNotFoundError /
CalledProcessError 冲进接口层。
"""
from __future__ import annotations

import asyncio
import subprocess
from array import array

from loguru import logger

from src.core.ffmpeg import find_ffmpeg
from src.core.proc import hidden_kwargs
from src.utils.avatar.base import AvatarError

SAMPLE_RATE = 24000
SAMPLE_BYTES = 2                     # s16le
CHANNELS = 1
BYTES_PER_SECOND = SAMPLE_RATE * SAMPLE_BYTES * CHANNELS   # 48000
# 20ms 一帧：Vidu 官方建议 20ms(960B) 或 100ms(4800B)；20ms 打断响应最快
FRAME_BYTES = 960
DECODE_TIMEOUT = 120.0               # 单段音频转码上限，防止坏文件把播报队列挂住


def _error_text(raw: bytes) -> str:
    text = " ".join((raw or b"").decode("utf-8", "ignore").split())
    return text[:300] or "（ffmpeg 没给原因）"


def _downsample_half(pcm: bytes) -> bytes:
    """48k s16le mono → 24k：每两个相邻采样取平均（简单抗混叠降采样）。"""
    if len(pcm) % 2:
        pcm = pcm[:len(pcm) - (len(pcm) % 2)]
    samples = array("h")
    samples.frombytes(pcm)
    out = array("h")
    for i in range(0, len(samples) - 1, 2):
        out.append((int(samples[i]) + int(samples[i + 1])) // 2)
    if len(samples) % 2:
        out.append(samples[-1])
    return out.tobytes()


def _pcm_from_wav(data: bytes) -> bytes | None:
    """已经是 s16le / mono 的 24k（或 48k，降采样）wav 就直接拆出 data 块。

    返回 None = 格式不认识，交给 ffmpeg 兜底。TTS 缓存出来的 wav 现在是 48k，
    而 wav_to_pcm 是每句播报都要走一遍的热路径：起一次 ffmpeg 进程在
    Windows 上要 100~300ms，这一句的开口延迟基本都耗在这里，所以 48k 在这里
    直接拆块并降采样到 Vidu 要的 24k。
    """
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    fmt_ok = False
    sample_rate = 0
    pcm: bytes | None = None
    pos = 12
    size = len(data)
    while pos + 8 <= size:
        chunk_id = data[pos:pos + 4]
        chunk_size = int.from_bytes(data[pos + 4:pos + 8], "little")
        body = pos + 8
        end = body + chunk_size
        if end > size:
            # 头部长度超出文件：数据块可能没写满（流式 wav 的 0xFFFFFFFF），别猜
            if chunk_id == b"data" and fmt_ok:
                pcm = data[body:size]
            break
        if chunk_id == b"fmt ":
            if chunk_size < 16:
                return None
            audio_format = int.from_bytes(data[body:body + 2], "little")
            channels = int.from_bytes(data[body + 2:body + 4], "little")
            sample_rate = int.from_bytes(data[body + 4:body + 8], "little")
            bits = int.from_bytes(data[body + 14:body + 16], "little")
            fmt_ok = (audio_format == 1 and channels == CHANNELS
                      and sample_rate in (SAMPLE_RATE, SAMPLE_RATE * 2)
                      and bits == SAMPLE_BYTES * 8)
        elif chunk_id == b"data":
            if fmt_ok:
                pcm = data[body:end]
            break
        pos = end + (chunk_size & 1)      # RIFF 块按 2 字节对齐
    if not fmt_ok or pcm is None or not pcm:
        return None
    if len(pcm) % SAMPLE_BYTES:
        pcm = pcm[:len(pcm) - (len(pcm) % SAMPLE_BYTES)]
    if not pcm:
        return None
    if sample_rate == SAMPLE_RATE * 2:
        pcm = _downsample_half(pcm)
    return pcm or None


async def wav_to_pcm(data: bytes) -> bytes:
    """任意音频字节（wav/mp3/m4a/ogg…）→ 裸 PCM。

    用管道而不是临时文件：播报是热路径，一晚上几百段，落盘既慢又会留垃圾；
    ffmpeg 对 wav/mp3 都能顺序读 stdin，不需要 seek。
    已经是我们自己缓存出来的 24k/48k 单声道 wav 就不起 ffmpeg，直接拆 data 块
    （48k 顺手降采样到 24k，见 _pcm_from_wav）。
    """
    if not data:
        raise AvatarError("要转给 Vidu 的音频是空的")
    pcm = _pcm_from_wav(data)
    if pcm is not None:
        logger.debug("音频已是可直拆的单声道 wav，直接拆 PCM：{} 字节 / {:.2f}s",
                     len(data), pcm_seconds(pcm))
        return pcm
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise AvatarError(
            "找不到 ffmpeg，没法把播报音频转成 Vidu 要的 PCM；"
            "打包版应自带（vendor/ffmpeg），源码运行请确认 vendor/ffmpeg/ffmpeg.exe 在")
    args = [ffmpeg, "-hide_banner", "-loglevel", "error",
            "-i", "pipe:0",
            "-f", "s16le", "-acodec", "pcm_s16le",
            "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE),
            "pipe:1"]
    # 2026-12：整个转码（含起 ffmpeg 的 CreateProcess）都放到 worker 线程里跑，
    # 不再用 asyncio.create_subprocess_* —— 它在 Windows 上同步走 CreateProcess，
    # 会堵住事件循环；subprocess.run 用匿名管道，受限环境也能跑。
    out, err, code = await asyncio.to_thread(_run_sync, args, data)
    if code != 0:
        raise AvatarError("ffmpeg 转换音频失败（退出码 %s）：%s" % (code, _error_text(err)))
    if not out:
        raise AvatarError("ffmpeg 没解出任何音频：文件可能是空的，或是它不认识的格式")
    logger.debug("音频转 PCM：{} 字节输入 → {} 字节 / {:.2f}s",
                 len(data), len(out), pcm_seconds(out))
    return out


def _run_sync(args: list[str], data: bytes) -> tuple[bytes, bytes, int]:
    """兜底路径：线程里的 subprocess.run（匿名管道，受限环境也能用）。"""
    try:
        result = subprocess.run(args, input=data, capture_output=True,
                                timeout=DECODE_TIMEOUT, check=False, **hidden_kwargs())
    except subprocess.TimeoutExpired as exc:
        raise AvatarError("ffmpeg 转换音频超时（%ss）：这段音频可能太长或已损坏"
                          % int(DECODE_TIMEOUT)) from exc
    except OSError as exc:
        raise AvatarError("启动 ffmpeg 失败（%s）：%s" % (args[0], exc)) from exc
    return result.stdout or b"", result.stderr or b"", int(result.returncode or 0)


def chunk_frames(pcm: bytes, size: int = FRAME_BYTES) -> list[bytes]:
    """按帧切裸 PCM（默认 20ms=960B），最后一帧可以不足。"""
    step = max(SAMPLE_BYTES, int(size))   # 至少一个样本，避免 size=0 死循环
    return [pcm[i:i + step] for i in range(0, len(pcm), step)]


def pcm_seconds(pcm_or_bytes: bytes) -> float:
    """这段 PCM 有多长（秒）——推流节奏和「这句念完没」都靠它算。"""
    return len(pcm_or_bytes or b"") / float(BYTES_PER_SECOND)