# -*- coding: UTF-8 -*-
"""把多条音频 / 视频按顺序合成一个文件（礼物「动作 + 后续动作」用）。

为什么要真的合成一个文件，而不是排队一段一段播：

- 绿幕窗口的模型是「一次 play 一段视频 + wait_done」（video_sync.play），两段先后
  播中间会露出队列切换的缝，主播看到的就是「动作播完黑一下再播后续动作」；
- 音频每条之间还有 audio.gap_ms 的间隔，两段素材听起来是两条播报，不像一句话。

做法：

- 视频：先把每个不同的素材规范化成同一套编码（h264 + aac / 同一分辨率 / 30fps /
  44.1kHz 立体声，没有音轨的补静音），规范化结果按 (路径, 大小, mtime) 缓存；
  再按顺序用 concat demuxer + stream copy 拼起来（这一步不重新编码，很快）。
  同一素材重复 N 次只规范化一次。
- 音频：一次 ffmpeg 把所有输入解码后 concat 成一个 wav（PCM 解码很便宜）。
- 成品按「输入清单」的哈希命名，素材没变就整份复用，不用每次重合成。

成品落点（必须守，不然绿幕窗口取不到流）：

- 视频放 data/cache/video/gift/ —— video_sync._relative() 只认 data/视频
  与 data/cache/video 两个根，相对路径是 cache/gift/<名字>.mp4；
- 音频放 data/cache/gift/，播报时由 _file_wav 再转一道统一 wav。

合成失败（素材损坏 / 不是视频 / ffmpeg 缺失）一律返回 None，调用方退回
「先播动作、再播后续动作」两段，绝不静默什么都不播。
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
from pathlib import Path

from loguru import logger

from src.config import CACHE_DIR, VIDEO_CACHE_DIR
from src.core.ffmpeg import find_ffmpeg
from src.core.proc import hidden_kwargs

# 规范化用的目标参数：所有片段统一成这一套，concat 时才能 stream copy
FPS = 30
SAMPLE_RATE = 44100
# 探不到分辨率时的兜底（竖屏直播常见尺寸；真探不到也就走不到合成这一步）
DEFAULT_SIZE = (720, 1280)

# 成品目录（见模块注释：视频必须在 data/cache/video 下）
VIDEO_DIR = VIDEO_CACHE_DIR / "gift"
AUDIO_DIR = CACHE_DIR / "gift"
NORM_DIR = CACHE_DIR / "gift" / "norm"

# 成品最多留多少个 / 总共多大（按修改时间淘汰最旧的），免得反复改映射把缓存目录堆满
KEEP_FILES = 60
KEEP_BYTES = 2 * 1024 ** 3

# 规范化参数版本号：改了编码 / 尺寸 / 帧率就把它 +1，老缓存自动失效
# （缓存键里带它，否则改完参数还在用旧文件，表现为「改了代码时长还是错的」）。
FORMAT_TAG = "a3"

# 规范化时最长边的上限：4K 素材重编码一次要十几秒，而绿幕窗口最大也就 1080p，
# 留着原分辨率只是白烧 CPU、白占磁盘。超过这个值的按比例缩到这边。
MAX_LONG_SIDE = 1280

_VIDEO_RE = re.compile(r"Stream #\d+:\d+.*?: Video: ([a-z0-9_]+).*?(\d{2,5})x(\d{2,5})")
_AUDIO_RE = re.compile(r"Stream #\d+:\d+.*?: Audio: ([a-z0-9_]+)")
_PIX_FMT_RE = re.compile(r"\b(yuv\w+|nv12|nv21|rgb\w*|gray|p010le)\b")
_FPS_RE = re.compile(r"([\d.]+) fps")
_PROFILE_RE = re.compile(r"Video: [a-z0-9_]+ \(([^)]+)\)")
_SAMPLE_RATE_RE = re.compile(r"(\d+) Hz")
_CHANNELS_RE = re.compile(r"\d+ Hz, ([^,]+)")
_DURATION_RE = re.compile(r"Duration: (\d+):(\d+):(\d+\.?\d*)")

# 「参数完全一致」才敢直拼：这些字段不同的话，concat -c copy 出来的文件
# 后半段会花屏 / 拉伸 / 没声音，而 ffmpeg 不会报错。
SPEC_KEYS = ("vcodec", "width", "height", "fps", "pix_fmt",
             "acodec", "sample_rate", "channels")


def _exe() -> str | None:
    return find_ffmpeg()


def _run(args: list[str], timeout: float = 600.0) -> bool:
    """跑一条 ffmpeg；成功返回 True（失败只记日志，由调用方决定怎么退）。"""
    exe = _exe()
    if not exe:
        logger.warning("没找到 ffmpeg（安装包应自带 vendor/ffmpeg），没法合成礼物后续动作")
        return False
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", *args],
            capture_output=True, check=False, timeout=timeout, **hidden_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("ffmpeg 跑不起来：{}", exc)
        return False
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "ignore").strip()[:400]
        logger.warning("ffmpeg 退出码 {}：{}", proc.returncode, err)
        return False
    return True


def _probe(path: Path) -> dict:
    """读一段素材的分辨率 / 有没有音轨（ffmpeg -i 的输出里现成有，不用另带 ffprobe）。

    打包版只带 ffmpeg.exe、没有 ffprobe.exe，所以这里解析 stderr，不额外依赖。
    """
    info = {"width": 0, "height": 0, "audio": False, "duration": 0.0,
            "vcodec": "", "fps": "", "pix_fmt": "", "acodec": "", "sample_rate": "", "channels": ""}
    exe = _exe()
    if not exe:
        return info
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-i", str(path)],
            capture_output=True, check=False, timeout=60, **hidden_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return info
    text = (proc.stderr or b"").decode("utf-8", "ignore")
    lines = text.splitlines()
    # fps / 声道这些在分辨率后面，得按「整行」找，不能只看正则匹配到的那一段
    video_line = next((ln for ln in lines if "Video:" in ln), "")
    audio_line = next((ln for ln in lines if "Audio:" in ln), "")
    found = _VIDEO_RE.search(video_line)
    if found:
        # 编码器 + profile/level 一起记：直拼时 profile 不同（High vs Main）也会花屏
        profile = _PROFILE_RE.search(video_line)
        info["vcodec"] = (found.group(1) + " " + (profile.group(1) if profile else "")).strip()
        info["width"] = int(found.group(2))
        info["height"] = int(found.group(3))
        pix = _PIX_FMT_RE.search(video_line)
        fps = _FPS_RE.search(video_line)
        info["pix_fmt"] = pix.group(1) if pix else ""
        info["fps"] = fps.group(1) if fps else ""
    audio = _AUDIO_RE.search(audio_line)
    info["audio"] = bool(audio)
    if audio:
        info["acodec"] = audio.group(1)
        rate = _SAMPLE_RATE_RE.search(audio_line)
        channels = _CHANNELS_RE.search(audio_line)
        info["sample_rate"] = rate.group(1) if rate else ""
        info["channels"] = channels.group(1).strip() if channels else ""
    found = _DURATION_RE.search(text)
    if found:
        info["duration"] = (int(found.group(1)) * 3600 + int(found.group(2)) * 60
                            + float(found.group(3)))
    return info


def _even(value: int, low: int = 16, high: int = 4096) -> int:
    value = max(low, min(high, int(value or 0)))
    return value - (value % 2)


def _digest(parts: list[Path]) -> str:
    """按「路径 + 大小 + mtime」算清单哈希：素材一改，哈希就变，缓存自然失效。"""
    h = hashlib.sha1(FORMAT_TAG.encode("utf-8"))
    for part in parts:
        try:
            stat = part.stat()
            h.update(str(part).encode("utf-8", "ignore"))
            h.update(("|%d|%d" % (stat.st_size, int(stat.st_mtime))).encode("utf-8"))
        except OSError:
            h.update(str(part).encode("utf-8", "ignore"))
    return h.hexdigest()[:16]


def _file_key(path: Path, size: tuple[int, int]) -> str:
    try:
        stat = path.stat()
        raw = "%s|%d|%d|%dx%d|%s" % (path, stat.st_size, int(stat.st_mtime),
                                       size[0], size[1], FORMAT_TAG)
    except OSError:
        raw = "%s|%dx%d|%s" % (path, size[0], size[1], FORMAT_TAG)
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def _prune(folder: Path, keep: int = KEEP_FILES, max_bytes: int = KEEP_BYTES) -> None:
    """成品只留最近 keep 个、总量不超过 max_bytes（合成缓存可以随时重建，别把磁盘堆满）。"""
    try:
        files = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return
    sized = []
    for path in files:
        try:
            sized.append((path.stat().st_mtime, path.stat().st_size, path))
        except OSError:
            continue
    sized.sort(key=lambda item: item[0])
    total = sum(item[1] for item in sized)
    while sized and (len(sized) > keep or (total > max_bytes and len(sized) > 1)):
        _mtime, size, old = sized.pop(0)
        try:
            old.unlink()
        except OSError:
            continue
        total -= size


def _replace(tmp: Path, target: Path) -> Path | None:
    """临时文件换成正式名字（同一目录内 rename 是原子的，别的线程不会读到半个文件）。"""
    try:
        if target.exists() and target.stat().st_size > 0:
            tmp.unlink(missing_ok=True)
            return target
        os.replace(tmp, target)
    except OSError as exc:
        logger.warning("礼物合成文件落盘失败（{}）：{}", target, exc)
        return None
    try:
        if not target.is_file() or target.stat().st_size <= 0:
            return None
    except OSError:
        return None
    return target


def _normalize_video(src: Path, size: tuple[int, int], has_audio: bool,
                     duration: float = 0.0) -> Path | None:
    """把一个视频规范化成统一编码 / 尺寸 / 帧率；按素材缓存，重复用只转一次。"""
    NORM_DIR.mkdir(parents=True, exist_ok=True)
    target = NORM_DIR / ("n-%s.mp4" % _file_key(src, size))
    if target.is_file() and target.stat().st_size > 0:
        return target
    width, height = size
    tmp = target.with_suffix(".tmp.mp4")
    # 铺满目标画幅再居中裁切（和绿幕窗口的 cover 观感一致），不拉伸：比例不对只裁边。
    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,"
          "crop=%d:%d,setsar=1,fps=%d" % (width, height, width, height, FPS))
    args = ["-y", "-i", str(src)]
    if not has_audio:
        # 没音轨的片段补一段等长静音，否则 concat 出来的文件音画不同步 / 拼接失败。
        # 不能用 -shortest：anullsrc 是无限长的，实测会多喂出一截（0.4 秒的片子变成 1.0 秒），
        # 拼出来整段时长就错了。按探到的时长用 -t 截，最稳。
        args += ["-f", "lavfi", "-i",
                 "anullsrc=channel_layout=stereo:sample_rate=%d" % SAMPLE_RATE]
        maps = ["-map", "0:v:0", "-map", "1:a:0"]
        if duration > 0:
            maps += ["-t", "%.3f" % duration]
        else:
            maps += ["-shortest"]
    else:
        maps = ["-map", "0:v:0", "-map", "0:a:0"]
    args += [*maps, "-vf", vf,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-ar", str(SAMPLE_RATE), "-ac", "2", "-b:a", "128k",
             "-movflags", "+faststart", str(tmp)]
    if not _run(args):
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return _replace(tmp, target)


def _same_spec(probes: list[dict]) -> bool:
    """所有片段的编码参数是否完全一致（一致才能不做规范化、直接 stream copy）。"""
    if not probes or len(probes) < 2:
        return False
    first = probes[0]
    if not first.get("vcodec") or int(first.get("width") or 0) < 16:
        return False
    # 有没有音轨混在一起时流结构不同，不能直拼
    if len({bool(p.get("audio")) for p in probes}) != 1:
        return False
    if first.get("audio") and not first.get("acodec"):
        return False
    head = {key: first.get(key) for key in SPEC_KEYS}
    return all({key: p.get(key) for key in SPEC_KEYS} == head for p in probes[1:])


def _target_size(width: int, height: int) -> tuple[int, int]:
    """规范化目标尺寸：跟着第一段素材，但最长边不超过 MAX_LONG_SIDE。"""
    width, height = _even(width), _even(height)
    longest = max(width, height)
    if longest > MAX_LONG_SIDE:
        scale = MAX_LONG_SIDE / float(longest)
        width, height = _even(int(width * scale)), _even(int(height * scale))
    return width, height


def _concat_copy(items: list[Path], target: Path) -> Path | None:
    """按顺序 stream copy 拼接（不重编码）；失败/清单写不出来返回 None。"""
    NORM_DIR.mkdir(parents=True, exist_ok=True)
    list_file = NORM_DIR / ("list-%s.txt" % _digest(items))
    try:
        # concat demuxer 的 file 指令：Windows 路径写成正斜杠，单引号要转义
        lines = ["file '" + str(p.resolve()).replace("\\", "/").replace("'", "'\\''") + "'"
                 for p in items]
        list_file.write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:
        logger.warning("礼物后续动作合成：写拼接清单失败（%s）：%s", list_file, exc)
        return None
    tmp = target.with_suffix(".tmp.mp4")
    ok = _run(["-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
               "-c", "copy", "-movflags", "+faststart", str(tmp)])
    try:
        list_file.unlink(missing_ok=True)
    except OSError:
        pass
    if not ok:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return _replace(tmp, target)


def _duration_ok(result: Path, probes: list[dict]) -> bool:
    """直拼后核对时长：concat copy 遇到参数不一致不会报错，只会拼出一段坏文件。"""
    expected = sum(float(p.get("duration") or 0.0) for p in probes)
    if expected <= 0:
        return True
    got = float(_probe(result).get("duration") or 0.0)
    if got <= 0:
        return True
    return abs(got - expected) <= max(1.2, expected * 0.08)


def compose_video(parts: list[Path]) -> Path | None:
    """按顺序把多段视频拼成一个 mp4；失败返回 None。

    两条路：
    - **直拼**（快）：所有片段编码参数完全一致时，直接 concat stream copy，不重编码
      （实测 6 段 720p 约 0.2 秒），拼完核对时长；
    - **规范化后拼**：参数不一致（分辨率 / 帧率 / 音频格式不同）时，先把每段转成同一套
      编码再拼（每段只转一次，结果按素材缓存），这样后半段才不会花屏 / 拉伸 / 没声音。
    """
    parts = [Path(p) for p in parts if Path(p).is_file()]
    if not parts:
        return None
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    target = VIDEO_DIR / ("gift-%s.mp4" % _digest(parts))
    if target.is_file() and target.stat().st_size > 0:
        return target

    probes = [_probe(p) for p in parts]
    if _same_spec(probes):
        quick = _concat_copy(parts, target)
        if quick is not None and _duration_ok(quick, probes):
            _prune(VIDEO_DIR)
            return quick
        if quick is not None:
            logger.warning("礼物后续动作：参数看着一致但直拼时长不对，改走规范化重拼")
            try:
                quick.unlink()
            except OSError:
                pass

    first = probes[0] if probes else {}
    size = (int(first.get("width") or 0), int(first.get("height") or 0))
    if size[0] < 16 or size[1] < 16:
        logger.warning("礼物后续动作合成：探不到第一段视频的分辨率，按 %s 处理", DEFAULT_SIZE)
        size = DEFAULT_SIZE
    width, height = _target_size(size[0], size[1])

    normalized: list[Path] = []
    cache: dict[str, Path] = {}
    for part, probe in zip(parts, probes):
        key = _file_key(part, (width, height))
        if key in cache:
            normalized.append(cache[key])
            continue
        norm = _normalize_video(part, (width, height), bool(probe.get("audio")),
                                float(probe.get("duration") or 0.0))
        if norm is None:
            logger.warning("礼物后续动作合成：规范化失败，放弃合成：%s", part.name)
            return None
        cache[key] = norm
        normalized.append(norm)

    result = _concat_copy(normalized, target)
    _prune(VIDEO_DIR)
    return result


def compose_audio(parts: list[Path]) -> Path | None:
    """按顺序把多段音频拼成一个 wav；失败返回 None。"""
    parts = [Path(p) for p in parts if Path(p).is_file()]
    if not parts:
        return None
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    target = AUDIO_DIR / ("gift-%s.wav" % _digest(parts))
    if target.is_file() and target.stat().st_size > 0:
        return target
    count = len(parts)
    chains = []
    for i in range(count):
        # 每段先统一成 44.1kHz / 立体声 / s16，再 concat，谁是什么格式都不影响
        chains.append("[%d:a]aresample=%d,aformat=sample_fmts=s16:channel_layouts=stereo[a%d]"
                      % (i, SAMPLE_RATE, i))
    chains.append("".join("[a%d]" % i for i in range(count)) + "concat=n=%d:v=0:a=1[out]" % count)
    tmp = target.with_suffix(".tmp.wav")
    args = ["-y"]
    for part in parts:
        args += ["-i", str(part)]
    args += ["-filter_complex", ";".join(chains), "-map", "[out]",
             "-ac", "2", "-ar", str(SAMPLE_RATE), "-f", "wav", str(tmp)]
    if not _run(args):
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    result = _replace(tmp, target)
    _prune(AUDIO_DIR)
    return result


# 合成是写文件的重活：礼物事件可能并发进来，两条用同一份素材时会同时写同一个缓存文件 /
# 同名临时文件（读到的就是半截文件）。串行一下最省心——合成只发生在新组合的第一遍。
_LOCK = threading.Lock()


def compose_media(kind: str, parts: list[Path]) -> Path | None:
    """统一入口：kind = video | audio，按顺序合成一个文件（失败返回 None）。"""
    kind = str(kind or "").strip().lower()
    parts = [Path(p) for p in (parts or [])]
    if not parts:
        return None
    if len(parts) < 2:
        # 只有一段就没什么可拼的，调用方直接播它
        return parts[0]
    if kind not in ("video", "audio"):
        return None
    with _LOCK:
        if kind == "video":
            return compose_video(parts)
        return compose_audio(parts)
