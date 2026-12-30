# -*- coding: UTF-8 -*-
"""音色文件目录：上传、列表、试听、删除、打开文件夹都走同一套解析。

规则：**只有 IndexTTS 系列默认把克隆音频传进它自己的音色目录**——它按文件名去服务端
prompts/ 取文件，传在 data/tts/index_tts 下会回 "Voice file not found"。
其它引擎（ChatTTS / MOSS / GPT-SoVITS / 阿里 / Edge）的默认上传落点仍是 data/tts/<service>
（2026-11 主播反馈：别顺手把别人的目录也改了）。

- 白名单（2026-12 主播反馈）：克隆管理页每个服务商都有「音色目录」那一格，选好目录后要能
  直接「刷新列出可选音色」+「上传 wav」，所以 list_dirs 对所有服务都包含配置里的那几个目录
  （voice_directory / reference_audio_dir / model_directory），data/tts/<service> 始终垫底。
  上传时前端把这一格原样传回来，就按它落盘。
- IndexTTS 的默认上传落点优先级：voice_directory → reference_audio_dir → model_directory →
  data/tts/<service>（都没配才退回）。
  这样前端传来的绝对路径不会变成「往任意位置写文件」。
- 目录常量按模块属性在调用时读取（DATA_DIR / VOICE_DIR），测试可以直接 monkeypatch，
  不要在这里写死 Path 常量。
"""
from __future__ import annotations

from pathlib import Path

from src.config import settings
from src.config import TTS_SERVICES, asset_path, is_custom_service
from src.core.runtime import runtime
from src.utils.tts.manager import EXTRA_SERVICES

# 服务的「音色文件目录」字段（界面上叫「音色目录 / 参考音频目录 / 模型目录」）。
# 三个都算：GPT-SoVITS 的参考音频就放在 model_directory（出厂 tts/GPT-SoVITS）。
VOICE_DIR_FIELDS = ("voice_directory", "reference_audio_dir", "model_directory")

# 只有 IndexTTS 系列「默认」把音色文件传进它自己的音色目录：
# 它按文件名去服务端 prompts/ 取文件，传在 data/tts 下会报 Voice file not found。
# 其它引擎（ChatTTS / MOSS / GPT-SoVITS / 阿里 / Edge）的默认落点仍是 data/tts/<service>
# （按用户 2026-11 的明确要求）；但界面显式传 dir（面板里的「音色目录」）时以它为准。
VOICE_DIR_SERVICES = ("index_tts", "index_tts_cloud")

# 允许的服务名：TTS_SERVICES 的 id、额外服务、以及 TTSManager 认识的别名
SERVICE_ALIASES = ("edge", "indextts", "moss", "gpt_sovits_v2", "voxcpm", "kokoro_tts")


def _data_dir() -> Path:
    """每次现读 settings.DATA_DIR：单测会把它指到临时目录，写死常量就测不了。"""
    return Path(settings.DATA_DIR).resolve()


def _voice_root() -> Path:
    return Path(settings.VOICE_DIR).resolve()


def service_name(service: str = "") -> str:
    """校验收敛服务名；非法名字直接抛 ValueError（接口层转 400）。

    界面上的服务 id 是固定的那几个；这里再挡一道，是因为历史上 service 来自输入框，
    `../config` 这种名字会被拼进目录路径。
    """
    raw = str(service or "").strip() or runtime.tts.service()
    allowed = {str(k).lower() for k in TTS_SERVICES} | {s.lower() for s in EXTRA_SERVICES} | set(SERVICE_ALIASES)
    # 界面加的自定义服务商（custom_ab12cd）不在静态表里，但确实是配置里的一条：
    # 只放行「配置里真实存在」的那些键，别让 custom/../x 这种名字拼进目录路径。
    confs = getattr(getattr(getattr(runtime, "cfg", None), "tts", None), "services", None) or {}
    allowed |= {str(k).lower() for k in confs if is_custom_service(k)}
    if raw.lower() not in allowed:
        raise ValueError("非法的音色服务名：%s" % raw)
    normalize = getattr(runtime.tts, "normalize", None)
    return normalize(raw) if callable(normalize) else raw


def fallback_dir(name: str) -> Path:
    """没配音色目录时的落点：data/tts/<service>。"""
    return (_voice_root() / name).resolve()


def configured_dirs(name: str) -> list[Path]:
    """服务配置里写了的音色目录（绝对路径，按优先级、去重）。"""
    conf = runtime.tts.service_conf(name)
    out: list[Path] = []
    for field in VOICE_DIR_FIELDS:
        value = str(getattr(conf, field, "") or "").strip()
        if not value:
            continue
        path = asset_path(value).resolve()
        if path not in out:
            out.append(path)
    return out


def upload_dir(name: str) -> Path:
    """新上传的 wav 默认落点（前端没传 dir 时用）。

    - IndexTTS 系列：传进服务参数里的「音色目录」（没配才退回 data/tts/<service>）；
    - 其它引擎：一律 data/tts/<service>（默认目录，用户 2026-12 要求叫 tts/<服务商英文名>）。
    克隆管理页的「上传」按钮会把「音色目录」那一格当 dir 传回来，那种情况走 resolve()，
    按用户选的目录落盘（见 list_dirs 的白名单）。
    """
    if name in VOICE_DIR_SERVICES:
        dirs = configured_dirs(name)
        if dirs:
            return dirs[0]
    return fallback_dir(name)


def list_dirs(name: str) -> list[Path]:
    """列表要看的目录，同时也是上传 / 删除的白名单。

    2026-12 主播要求：克隆管理页的「音色目录」选好之后，点刷新就能列出目录里的音色、
    组头的上传按钮也能把 wav 传进去。所以对所有服务都认配置里的那几个目录，
    data/tts/<service> 始终垫底（老版本 data/音色 已在启动时搬进来，历史文件仍看得到）。
    """
    out: list[Path] = []
    for path in configured_dirs(name) + [fallback_dir(name)]:
        if path not in out:
            out.append(path)
    return out


def display(path: Path) -> str:
    """给界面看的目录写法：data 之内用相对 data 的路径，data 之外用完整路径。"""
    try:
        return Path(path).resolve().relative_to(_data_dir()).as_posix()
    except (ValueError, OSError):
        return str(path)


def resolve(raw: str, name: str) -> Path:
    """前端传来的 dir → 绝对目录，并做白名单校验。

    空串 = 用 upload_dir；相对写法按 data 展开；绝对写法必须落在
    「data」或「该服务配置的音色目录」里，否则抛 ValueError（接口转成 400）。
    """
    text = str(raw or "").strip()
    if not text:
        return upload_dir(name)
    path = Path(text).expanduser()
    target = path.resolve() if path.is_absolute() else (_data_dir() / path).resolve()
    data_root = _data_dir()
    if target == data_root or data_root in target.parents:
        return target
    for allowed in list_dirs(name):
        if target == allowed or allowed in target.parents:
            return target
    raise ValueError("非法的音色目录：%s（只允许 data 目录或该服务配置的音色目录）" % text)
