# -*- coding: UTF-8 -*-
"""TTS 总调度：选服务 → 选音色 → 合成 → 转 wav → 缓存。

上层只要说「把这句话念出来」，剩下的交给这里。引擎按需实例化并复用，
连续失败会熔断一段时间，避免一个坏服务把播报队列拖死。

两条口径：
- 直播中合成（synthesize_wav）失败必须降级 Edge，宁可音色不对也不能没声音；
- 界面试听（preview）默认严格模式，指定引擎没跑就明说，不偷偷换成 Edge 还谎报服务名。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
import uuid
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import (
    ASSET_PATH_FIELDS,
    AUDIO_CACHE_DIR,
    TTS_SERVICES,
    VIDEO_CACHE_DIR,
    asset_path,
    is_custom_service,
)
from src.utils.audio.player import convert_to_wav
from src.utils.tts.base import TTSError

# 合成缓存统一落在 data/cache/audio（2026-12 用户：缓存都收进 data/cache）
CACHE_DIR = AUDIO_CACHE_DIR

# 缓存版本号：转码后处理一变（2026-12 起裁首尾静音）就 +1。
# 旧 wav 里的静音在播放端裁不掉，只能换 key 让它们自然失效、用到时重合成一遍；
# 老文件仍留在磁盘上（界面的「合成缓存」可以整体清掉）。
CACHE_VERSION = "v3"
# 合成缓存统一成 48k 单声道 16bit wav（音画/直播/数字人链路统一格式）；
# 旧 24k 缓存由 CACHE_VERSION 升级自然失效，用到时重合成一遍。
TTS_WAV_SAMPLE_RATE = 48000


def _trim_flag(trimmed: bool) -> str:
    """缓存 key 里的「这条音频裁没裁过静音」：两种设置各存一份 wav。"""
    return "t1" if trimmed else "t0"

# 缓存统计（大小 / 条数）是给界面看的，不必每 2.5 秒真扫一遍目录：
# 每句 AI 回复都落一个 wav，长期主播机能有几万个文件，两次 glob 就是实打实的磁盘 IO。
CACHE_STATS_TTL = 15.0
# 合成缓存体积上限（MB）：以前只增不减，主播机跑几个月就是几万个 wav。
# 启动时 / 每合成若干条后按「最久没播放（mtime）」淘汰到上限以内。
CACHE_MAX_MB = 2048.0
# 每合成这么多条顺手淘汰一次（一次 glob + stat，几千个文件就几毫秒）
CACHE_PRUNE_EVERY = 200
FAIL_COOLDOWN = 30.0     # 熔断秒数
FAIL_THRESHOLD = 3       # 连续失败几次熔断
EDGE_DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"  # 兜底音色
EDGE_SERVICE = "edge_tts"
# 抖动后的语速/音量夹在这个区间：再慢跟卡带一样，再快就听不清字
JITTER_MIN = 0.25
JITTER_MAX = 4.0
# 语速最终能落到的区间：ffmpeg 的 atempo 单滤镜只认 0.5~2.0（convert_to_wav 里也这么夹）。
# 算 key 之前先夹好，否则 key 写着 2.4、实际转出来是 2.0，同一句话会白合成两份。
SPEED_MIN = 0.5
SPEED_MAX = 2.0
# 不在 TTS_SERVICES 里、但确实有引擎实现的额外服务名（云端 / 火山）
EXTRA_SERVICES = ("index_tts_cloud", "volcengine")
_EDGE_VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2,4}-[A-Za-z0-9]+Neural$")
# 合成缓存的文件名形状：sha1(句子 + 音色 + 参数) 的 40 位十六进制。
# 清缓存时按这个形状过滤：同一个目录里还可能有别的东西（导出/试听留下的 wav），别一起删。
_CACHE_NAME_RE = re.compile(r"^[0-9a-f]{40}\.wav$")


def jitter_value(base: float, ratio: float, rng: random.Random | None = None) -> float:
    """给 base 叠一层 ±ratio 比例的随机浮动，并夹到 [0.25, 4.0]。

    纯函数：不读配置、不碰全局随机源，单测传一个定种 rng 就能复现。
    ratio <= 0 时原样返回 base（夹紧），保证「关掉随机」与改造前逐位一致。
    """
    try:
        value = float(base)
    except (TypeError, ValueError):
        value = 1.0
    try:
        span = float(ratio)
    except (TypeError, ValueError):
        span = 0.0
    if not span > 0:
        return max(JITTER_MIN, min(JITTER_MAX, value))
    picker = rng if rng is not None else random
    factor = picker.uniform(1.0 - span, 1.0 + span)
    return round(max(JITTER_MIN, min(JITTER_MAX, value * factor)), 4)


def _speed_scale(audio_cfg: Any) -> float:
    """中控台「音频效果控制 › 整体语速」的倍率（`audio.effects.speed`，0.5~2.0）。

    脏配置（缺字段 / 非数字 / 0 / 负数 / NaN）一律按 1.0 —— 语速 0 会让 atempo 直接报错，
    宁可念成正常语速也不能把整条播报弄哑。只读不写，单测传个假 cfg 就能验。
    """
    effects = getattr(audio_cfg, "effects", None)
    try:
        value = float((effects or {}).get("speed", 1.0) or 1.0)
    except (AttributeError, TypeError, ValueError):
        return 1.0
    if value != value or value <= 0:      # NaN / 0 / 负数
        return 1.0
    return max(SPEED_MIN, min(SPEED_MAX, value))


class TTSManager:
    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self._engines: dict[str, Any] = {}
        self._fail: dict[str, tuple[int, float]] = {}
        self._switch_start: dict[str, float] = {}
        # 已经提醒过「这个引擎被停用了」的服务名（每个进程每种只吵一次）
        self._off_warned: set[str] = set()
        self._uses = 0
        # 可观测：缓存查询命中 / 未命中（第四步 /api/scheduler 与 status 会用到）
        self._cache_hits = 0
        self._cache_misses = 0
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _cache_probe(self, target: Path | None) -> bool:
        """缓存里是否已有可用的 wav；顺带记命中/未命中。"""
        hit = bool(target is not None and target.exists() and target.stat().st_size > 0)
        if target is not None:
            if hit:
                self._cache_hits += 1
            else:
                self._cache_misses += 1
        return hit

    def cache_hit_stats(self) -> dict[str, Any]:
        total = self._cache_hits + self._cache_misses
        return {
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "total": total,
            "hitRate": round(self._cache_hits / total, 4) if total else 0.0,
        }

    # ── 引擎 ──
    def engine(self, name: str | None = None):
        name = self._normalize(name or self.service())
        if name in self._engines:
            return self._engines[name]
        eng = self._build(name)
        self._engines[name] = eng
        return eng

    def _normalize(self, name: str) -> str:
        aliases = {
            "edge": "edge_tts",
            "indextts": "index_tts",
            "moss": "moss_tts",
            "gpt_sovits_v2": "gpt_sovits",
            "voxcpm": "voxcpm2",
            "kokoro_tts": "kokoro",
            "openai": "openai_tts",
            "siliconflow": "siliconflow_tts",
            "siliconflow_tts": "siliconflow_tts",
        }
        name = aliases.get(name, name)
        # 用户自己加的服务商（custom_ab12cd）：没有别名，也不在 TTS_SERVICES 静态表里，
        # 但配置里确实有这一条——别把它收敛成 edge_tts（否则播报会悄悄换音色）。
        if is_custom_service(name):
            return name
        if name not in TTS_SERVICES and name not in EXTRA_SERVICES:
            return "edge_tts"
        return name

    def normalize(self, name: str | None = None) -> str:
        """公开版 _normalize：接口层（音色目录解析）也要先把服务名收敛成规范 id。"""
        return self._normalize(str(name or "").strip() or self.service())

    def known(self, name: str | None = None) -> bool:
        """名字是不是一个真实存在的引擎（用于区分「未部署」与「名字写错」）。"""
        key = (name or "").strip()
        if is_custom_service(key):
            return True
        return key in TTS_SERVICES or key in EXTRA_SERVICES

    def _build(self, name: str):
        from src.utils.tts.edge import EdgeTTS
        if name == "edge_tts":
            return EdgeTTS(self.cfg)
        try:
            if name == "aliyun":
                from src.utils.tts.aliyun import AliyunTTS
                return AliyunTTS(self.cfg)
            if name == "moss_tts":
                from src.utils.tts.moss_tts import MossttsTTS
                return MossttsTTS(self.cfg)
            if name == "index_tts":
                from src.utils.tts.index_tts import IndexTTS
                return IndexTTS(self.cfg)
            if name == "index_tts_cloud":
                from src.utils.tts.index_tts_cloud import IndexTTSCloud
                return IndexTTSCloud(self.cfg)
            if name == "volcengine":
                from src.utils.tts.volcengine import VolcEngineTTS
                return VolcEngineTTS(self.cfg)
            if name == "voxcpm2":
                from src.utils.tts.voxcpm2 import VoxCPM2TTS
                return VoxCPM2TTS(self.cfg)
            if name == "gpt_sovits":
                from src.utils.tts.gpt_sovits import GPTSoVITTS
                return GPTSoVITTS(self.cfg)
            if name == "kokoro":
                from src.utils.tts.kokoro import KokoroTTS
                return KokoroTTS(self.cfg)
            if name == "openai_tts":
                # 第三方 / 自建的 OpenAI 兼容网关：POST {服务地址}/audio/speech
                # （服务地址 + Key + 模型名称 + 参考音色，见 utils/tts/openai_tts.py）
                from src.utils.tts.openai_tts import OpenAITTS
                return OpenAITTS(self.cfg)
            if name == "siliconflow_tts":
                # 硅基流动：同一套 OpenAI 形状，地址/模型/音色有官方默认值
                # （见 utils/tts/siliconflow_tts.py）
                from src.utils.tts.siliconflow_tts import SiliconFlowTTS
                return SiliconFlowTTS(self.cfg)
            if is_custom_service(name):
                # 用户自己的 HTTP 接口：地址/字段名/请求头全在服务参数里（见 utils/tts/custom.py）。
                # 界面可以加多条（custom_ab12cd…），引擎实例按名字各建一个，互不影响。
                from src.utils.tts.custom import CustomTTS
                return CustomTTS(self.cfg)
        except ImportError as exc:
            logger.warning("引擎 {} 不可用（{}），回退到 Edge TTS", name, exc)
            return EdgeTTS(self.cfg)
        if name == "chattts":
            from src.utils.tts.local_http import LocalHTTPTTS
            return LocalHTTPTTS(self.cfg)
        from src.utils.tts.local_http import LocalHTTPTTS
        return LocalHTTPTTS(self.cfg)

    # ── 服务 / 音色 ──
    def default_channel(self):
        """播报队列真正会用的第一条通道（按界面顺序，不看 primary 标记）。

        不走队列的调用（数字人配音、话术预合成、兜底音色、状态显示）跟它走。
        否则通道池明明配的是 Edge / 云端克隆音，这些路径还去打死活连不上的本地引擎
        （典型：老配置里 current_service 停在 moss_tts）——既白等几秒连不上，
        又在日志里刷「TTS 合成失败」（2026-11 用户：没配过的服务为什么一直报警）。

        排序口径与 BroadcastService._enabled_channels() 一致：界面顺序第一条启用的。
        播报队列已明确不让 primary 抢位（见 test_primary_flag_does_not_steal_channels），
        这里跟着走，两条路才不会各用各的引擎。
        """
        channels = [
            channel for channel in (getattr(self.cfg.tts, "channels", None) or [])
            if bool(getattr(channel, "enabled", True))
            and str(getattr(channel, "service", "") or "").strip()
        ]
        return channels[0] if channels else None

    def _channels_of(self, service: str) -> list[Any]:
        """通道池里登记了这个引擎的所有通道 —— 启用的、停用的都算。"""
        wanted = self._normalize(service or "")
        if not wanted:
            return []
        return [
            channel for channel in (getattr(self.cfg.tts, "channels", None) or [])
            if self._normalize(str(getattr(channel, "service", "") or "")) == wanted
        ]

    def channel_off(self, service: str) -> bool:
        """这个引擎在通道池里是不是被主播全停用了。

        界面上的「启用 / 停用」只写 channels[].enabled（settings.py 的 TTSServiceConfig
        压根没有 enabled 字段），而 current_service 是老配置里的另一个字段 —— 停用引擎
        不会改它。所以「池子里一条都没启用」时不能拿 current_service 顶上，否则就是
        2026-12 用户说的那句：moss_tts 已经停用了，播报里还在调它，每句白等几秒再降级。

        池子里根本没有这个引擎的记录时返回 False（老配置没有通道，无从判断停用）。
        """
        channels = self._channels_of(service)
        if not channels:
            return False
        return not any(bool(getattr(channel, "enabled", True)) for channel in channels)

    def legacy_service(self) -> str:
        """没有启用通道时该用谁：current_service（cloud 模式用 cloud_service）。

        唯一例外是这个引擎的通道已经被全部停用 —— 那就退回 Edge，别再去打它。
        """
        name = ""
        if getattr(self.cfg.tts, "mode", "local") == "cloud":
            name = str(getattr(self.cfg.tts, "cloud_service", "") or "")
        if not name:
            name = str(getattr(self.cfg.tts, "current_service", "") or "")
        if not name:
            return ""
        if self.channel_off(name):
            if name not in self._off_warned:
                self._off_warned.add(name)
                logger.info("TTS 服务 {} 的通道已全部停用，改走 Edge TTS", name)
            return "edge_tts"
        return name

    def _channel_override(self, service: str | None) -> dict[str, str] | None:
        """没显式点别的服务时，把主通道的地址覆盖带下去（和播报队列一个口径）。"""
        channel = self.default_channel()
        if channel is None:
            return None
        asked = str(service or "").strip()
        if asked and self._normalize(asked) != self._normalize(channel.service):
            return None
        url = str(getattr(channel, "url", "") or "").strip()
        if not url:
            return None
        # 两个键都给：不同引擎读的字段名不一样（MOSS 读 server_url，Index 读 api_url）
        return {"server_url": url, "api_url": url}

    def service(self) -> str:
        channel = self.default_channel()
        if channel is not None:
            # 有通道池就以它为口径：current_service 只是「没有通道时」的老字段
            return str(getattr(channel, "service", "") or "") or "edge_tts"
        # 池子里一条启用通道都没有：老字段 current_service 还算数，除非它那个引擎
        # 已经被主播停用了（见 legacy_service / channel_off）。
        return self.legacy_service() or "edge_tts"

    def service_conf(self, name: str | None = None):
        name = self._normalize(name or self.service())
        conf = self.cfg.tts.services.get(name)
        if conf is None:
            from src.config import TTSServiceConfig
            conf = TTSServiceConfig()
        return conf

    def service_params(self, name: str | None = None) -> dict[str, Any]:
        """引擎侧参数。

        全局语速/音量统一在 convert_to_wav 里用 ffmpeg 处理（一套逻辑覆盖所有引擎），
        这里不再往引擎塞 speed_ratio/volume_scale，避免同一句话被缩放两遍。

        存放目录（参考音频目录/音色目录/模型目录）在配置里是相对 data 的写法，
        这里补成绝对路径再交给引擎，引擎只认绝对路径。
        """
        params = self.service_conf(name).model_dump()
        for field in ASSET_PATH_FIELDS:
            value = str(params.get(field) or "").strip()
            if value:
                params[field] = str(asset_path(value))
        return params

    def current_voice(self, name: str | None = None) -> str:
        """音色切换开启时，按「每 N 分钟」在候选音色里轮播。

        与同类直播助手一致：间隔单位是分钟（不是「每 N 条」），所以主播挂着播一小时，
        音色会按时段自然变化，跟这一小时里合成多少条无关。
        """
        switch = self.cfg.tts.voice_switch
        voices = [v for v in (switch.voices or []) if str(v).strip()]
        if not (switch.enabled and voices):
            if self._switch_start:
                # 关掉开关等于清零，重新打开时从第一个音色开始
                self._switch_start.clear()
            conf = self.service_conf(name)
            voice = conf.voice or getattr(self.cfg.tts, "voice", "")
            channel = self.default_channel()
            if channel is not None:
                # 显式点了别的服务就按那个服务自己的音色；没指定 / 就是主通道那个引擎时，
                # 用通道自己配的音色（同一个引擎在通道池里可以有好几条不同音色）
                asked = str(name or "").strip()
                if not asked or self._normalize(asked) == self._normalize(channel.service):
                    voice = str(getattr(channel, "voice", "") or "") or voice
            return voice
        key = self._normalize(name or self.service())
        minutes = max(1, int(switch.interval or 1))
        started = self._switch_start.setdefault(key, time.time())
        idx = int((time.time() - started) // (minutes * 60)) % len(voices)
        return voices[idx]

    # ── 熔断 ──
    def _breaker_key(self, name: str, params_override: dict[str, Any] | None = None) -> str:
        """熔断键：服务名 + 端点摘要。同一服务多个平台地址时，坏一个只摘那一个。"""
        base = self._normalize(name)
        endpoint = self._endpoint_tag(params_override)
        return f"{base}@{endpoint}" if endpoint else base

    def _endpoint_override(self, url: str = "") -> dict[str, str] | None:
        target = str(url or "").strip()
        if not target:
            return None
        return {"server_url": target, "api_url": target}

    def endpoint_broken(self, service: str, url: str = "") -> bool:
        """这个服务 + 该地址的端点现在是否被熔断（选通道时跳过）。"""
        return self._broken(self._breaker_key(service, self._endpoint_override(url)))

    def endpoint_fail_count(self, service: str, url: str = "") -> int:
        """这个服务 + 该地址的端点最近连续失败次数（选通道时按健康度排序）。"""
        return int(self._fail.get(
            self._breaker_key(service, self._endpoint_override(url)), (0, 0.0))[0])

    def _broken(self, key: str) -> bool:
        count, until = self._fail.get(key, (0, 0.0))
        return count >= FAIL_THRESHOLD and time.time() < until

    def clear_fail(self) -> None:
        """配置改了（地址 / 通道 / 服务商）：熔断计数作废，重新给一次机会。

        否则主播把地址改对、或者换回被熔断的那个引擎，还得再等满 30 秒才肯试。
        """
        self._fail.clear()

    def _mark_ok(self, name: str) -> None:
        self._fail.pop(name, None)

    def _mark_fail(self, name: str, exc: Exception) -> None:
        count, _ = self._fail.get(name, (0, 0.0))
        count += 1
        self._fail[name] = (count, time.time() + FAIL_COOLDOWN)
        # 只在第一次和真正熔断那一下记 WARNING：本地引擎没部署时每句都失败，
        # 熔断到期再来一轮，日志里就只剩「TTS 合成失败」刷屏（2026-11 用户反馈）
        loud = count in (1, FAIL_THRESHOLD)
        if count == FAIL_THRESHOLD:
            logger.warning("TTS 服务 {} 连续失败 {} 次，熔断 {:.0f} 秒", name, count, FAIL_COOLDOWN)
        (logger.warning if loud else logger.debug)("TTS 合成失败（{}）：{}", name, exc)

    # ── 合成 ──
    async def _synth(self, name: str, voice: str, text: str,
                     params_override: dict[str, Any] | None = None) -> bytes:
        eng = self.engine(name)
        params = self.service_params(name)
        if params_override:
            # 通道池的 URL 覆盖（MOSS 端口 / Index 实例）：只覆盖非空值，其它仍读服务配置
            for key, value in params_override.items():
                if value not in (None, ""):
                    params[key] = value
        return await eng.synthesize(text, voice, params)

    def _trim_enabled(self) -> bool:
        """合成时要不要裁首尾静音（audio.trim_silence，界面在「系统设置 › 音频设备」）。

        默认 True：老配置没有这个字段时按开处理（它正是 2026-12「播完一条停顿一下」的修法）。
        """
        audio = getattr(self.cfg, "audio", None)
        if audio is None:
            return True
        return bool(getattr(audio, "trim_silence", True))

    @staticmethod
    def _endpoint_tag(params_override: dict[str, Any] | None) -> str:
        """把「通道池里的地址覆盖」压成缓存 key 的一小段。

        不带地址的方案有个真问题：MOSS 两个端口是同一个服务和音色、不同实例，
        key 里没有端口 → 在 A 端口合成的音频，给 B 端口的通道直接放（音色可能不同，
        更糟的是 A 停了 B 还在用着 A 的缓存）。Index 多实例同理。
        没有覆盖时返回空串，key 与老版本逐位一致（不白丢已有缓存）。
        """
        if not params_override:
            return ""
        items = sorted((str(k), str(v).strip()) for k, v in params_override.items()
                       if str(v or "").strip())
        if not items:
            return ""
        blob = "&".join(f"{k}={v}" for k, v in items).encode("utf-8")
        return hashlib.sha1(blob).hexdigest()[:10]

    def _engine_tag(self, name: str | None,
                    params_override: dict[str, Any] | None = None) -> str:
        """把该引擎这次合成用到的完整参数压成一小段摘要，进缓存 key。

        端点摘要只覆盖通道地址；引擎自己的非端点参数（Kokoro 的 extra.speed /
        response_format、克隆服务的 extra 等）变了也必须换 key，否则同一句话
        会命中旧参数合出来的音频。
        """
        try:
            params = self.service_params(name or self.service())
        except Exception:  # noqa: BLE001 - 服务没配好也要能算键，不能挡住播报
            params = {}
        if params_override:
            for key, value in params_override.items():
                if value not in (None, ""):
                    params[key] = value
        blob = json.dumps(params, sort_keys=True, ensure_ascii=False,
                          default=str, separators=(",", ":"))
        return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]

    def _cache_path(self, service: str, voice: str, text: str, speed: float, volume: float,
                    trimmed: bool = True, endpoint: str = "", engine: str = "") -> Path:
        key = (f"{CACHE_VERSION}|{_trim_flag(trimmed)}|{service}|{voice}"
               f"|{speed:.2f}|{volume:.2f}|{endpoint}|{engine}|{text}").encode("utf-8")
        digest = hashlib.sha1(key).hexdigest()
        return CACHE_DIR / f"{digest}.wav"

    def play_voice(self) -> dict[str, str]:
        """播报队列合成这一句时会用的 (服务, 音色)。

        播报入队时会把通道（服务 + 音色 + 地址）写进 meta，队列真正用的是那套；
        预合成和「这句有没有音频」都必须用同一组参数，否则缓存 key 对不上 ——
        界面显示「已合成」，播报时还是会再合成一次。

        边界（2026-11）：播报队列有通道池时用的是通道自己的「服务 + 音色」，
        这里的口径就必须跟过去；否则数字人 / 预合成会按陈旧的 current_service
        算缓存，永远命中不了，还会去请求没部署的本地引擎。
        """
        channel = self.default_channel()
        if channel is not None:
            service = str(getattr(channel, "service", "") or "").strip()
            if service:
                voice = (str(getattr(channel, "voice", "") or "").strip()
                         or str(getattr(self.service_conf(service), "voice", "") or ""))
                return {"service": service, "voice": voice}
        legacy = str(getattr(self.cfg.tts, "current_service", "") or "")
        service = self.legacy_service()
        if not service:
            return {"service": legacy, "voice": str(getattr(self.cfg.tts, "voice", "") or "")}
        if self._normalize(service) == self._normalize(legacy):
            return {"service": service, "voice": str(getattr(self.cfg.tts, "voice", "") or "")}
        # 换过引擎了（原来那个被停用）：音色也得跟着换，不能拿 moss 的 Trump 去请求 edge
        return {"service": service, "voice": self._fallback_voice()[1]}

    def cache_target(self, text: str, service: str | None = None, voice: str | None = None,
                     params_override: dict[str, Any] | None = None,
                     speed: float | None = None, volume: float | None = None) -> Path | None:
        """这一句合成后会落在哪个 wav（不管文件在不在）。

        语音缓存和数字人视频缓存共用同一个键：数字人缓存片就叫 `<wav 名>.mp4`。
        所以播报队列要在「还没合成音频」之前判断有没有视频缓存，就必须能先算出
        这个路径 —— 见 DigitalHuman.cached_video_for_text()。

        参数口径与 cached_file() 完全一致（也是播报真正会用的那一套音色）。
        """
        raw = (text or "").strip()
        if not raw:
            return None
        conf = self.play_voice()
        name = self._normalize((service or "").strip() or conf.get("service") or self.service())
        # 指定了服务但没指定音色（通道池 / reply_service）时，必须用该服务自己的音色；
        # 否则会拿全局音色去查这个服务的缓存，key 永远对不上，播报时又合成一遍。
        if (voice or "").strip():
            line = str(voice).strip()
        elif (service or "").strip():
            line = self.current_voice(name)
        else:
            line = conf.get("voice") or self.current_voice(name)
        if not line:
            return None
        resolved_override = params_override if params_override is not None else self._channel_override(name)
        speed = self._effect("speed", speed, raw)
        volume = self._effect("volume", volume, raw)
        endpoint = self._endpoint_tag(resolved_override)
        engine = self._engine_tag(name, resolved_override)
        return self._cache_path(name, line, raw, speed, volume, self._trim_enabled(), endpoint, engine)

    def cached_file(self, text: str, service: str | None = None, voice: str | None = None,
                    params_override: dict[str, Any] | None = None,
                    speed: float | None = None, volume: float | None = None) -> Path | None:
        """这一句在「播报会用到的参数」下是否已经有音频缓存；有就返回 wav 路径。

        命中 = 播报时直接放这段音频（synthesize_detail 里 target.exists() 直接返回），
        不会再去请求云端 TTS。

        不带参数时 = **播报队列真正会用的那套参数**（play_voice()：有通道池就是
        主通道的服务 + 音色，没有才是 cfg 里的 current_service / voice）。这一点很关键：预合成也是按 play_voice() 写缓存
        （见 /script/pool/synthesize），这里若改成「服务自己的音色」，两个 key 就
        永远对不上 —— 界面显示已合成、开播又卡着合成一遍。

        **只认这一个 key**：不再去试别的音色的缓存。那些文件听起来不是当前音色，
        宁可当「没音频」让播报正常合成一次，也不要放错声音。
        """
        target = self.cache_target(text, service=service, voice=voice,
                                  params_override=params_override,
                                  speed=speed, volume=volume)
        if self._cache_probe(target):
            return target
        return None

    @staticmethod
    def _ok_info(info: dict[str, Any], target: Path, service: str, voice: str) -> dict[str, Any]:
        info.update(ok=True, wav=str(target), file=target.name, service=service,
                    voice=voice, error="")
        return info

    def _readable_error(self, name: str, exc: Exception) -> str:
        """把引擎异常翻成一句界面能直接显示的话。"""
        text = str(exc).strip() or exc.__class__.__name__
        base = text if isinstance(exc, TTSError) else f"{name} 合成失败：{text}"
        if name != EDGE_SERVICE and "Edge" not in base:
            base = f"{base}（可切换服务为 Edge TTS 再试听）"
        return base

    async def _finish(self, info: dict[str, Any], raw: bytes, target: Path, service: str,
                      voice: str, speed: float, volume: float,
                      trim: bool = True, breaker: str = "") -> dict[str, Any]:
        """把引擎吐出的原始音频转成 48k 单声道 wav（顺带套上语速/音量，并按需裁首尾静音）。

        trim 来自 audio.trim_silence（界面「系统设置 › 音频设备」，默认开）：
        Edge 这类引擎每条都自带 0.1~0.9 秒数字静音，不裁就会在两条播报之间堆出一秒空白。
        """
        breaker = breaker or self._normalize(service)
        if not raw:
            self._mark_fail(breaker, TTSError("返回空音频"))
            info.update(error=f"{service} 返回空音频")
            return info
        # 临时文件名必须唯一：同一个 cache key 可能被两条路同时合成（播报预取 + 界面试听），
        # 以前固定写 <key>.raw，两个协程互相覆盖、先完成的那条还会把另一个的源文件删掉，
        # 结果是好端端一句被转成杂音 / 报「音频源不存在」。
        # 现在直接交给 convert_to_wav（字节 → 它自己建唯一 .src），输出也先落唯一 .part，
        # 转完再原子替换到缓存名：读到一半的播放不会拿到半截文件。
        stem = target.with_suffix("")
        tmp = Path(f"{stem}.{uuid.uuid4().hex[:8]}.part")
        try:
            await convert_to_wav(raw, tmp, speed=speed, volume=volume,
                                 target_sr=TTS_WAV_SAMPLE_RATE, trim=bool(trim))
            tmp.replace(target)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._mark_fail(breaker, TTSError(f"音频转码失败：{exc}"))
            info.update(error=f"音频转码失败（{exc}）：检查 ffmpeg 是否可用")
            return info
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:  # pragma: no cover - 文件被播放器短暂占用
                pass

        if not target.exists() or target.stat().st_size <= 0:
            info.update(error=f"{service} 转码后是空文件")
            return info
        self._mark_ok(breaker)
        self._uses += 1
        if self._uses % CACHE_PRUNE_EVERY == 0:
            try:
                self.prune_cache()
            except Exception as exc:  # noqa: BLE001 - 清理失败不能影响这条播报
                logger.debug("自动清理合成缓存失败（忽略）：{}", exc)
        return self._ok_info(info, target, service, voice)

    async def _fallback(self, info: dict[str, Any], text: str, speed: float, volume: float,
                        reason: str, service: str = "", trimmed: bool = True) -> dict[str, Any]:
        """兜底：固定 Edge TTS + edge_tts 自己的音色（绝不把别家音色名塞给 Edge）。"""
        name, voice = self._fallback_voice()
        info.update(degraded=True, note=f"原引擎没成（{reason}），已自动降级到 Edge TTS")
        fails = self._fail.get(self._normalize(service), (0, 0.0))[0] if service else 0
        if service and not fails:
            fails = max((v[0] for k, v in self._fail.items()
                         if k == service or k.startswith(f"{self._normalize(service)}@")),
                        default=0)
        # 一直连不上的引擎降级一次就够了，再刷只是噪音
        (logger.warning if fails <= 1 else logger.debug)("TTS 降级到 Edge（{}）", reason)
        engine = self._engine_tag(name)
        target = self._cache_path(name, voice, text, speed, volume, trimmed, "", engine)
        if self._cache_probe(target):
            return self._ok_info(info, target, name, voice)
        edge_breaker = self._breaker_key(name)
        try:
            raw = await self._synth(name, voice, text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._mark_fail(edge_breaker, exc)
            info.update(degraded=False, error=f"{reason}；Edge TTS 兜底也失败：{exc}")
            return info
        return await self._finish(info, raw, target, name, voice, speed, volume, trimmed,
                                  breaker=edge_breaker)

    async def synthesize_detail(self, text: str, service: str | None = None, voice: str | None = None,
                                allow_fallback: bool = True, speed: float | None = None,
                                volume: float | None = None,
                                params_override: dict[str, Any] | None = None) -> dict[str, Any]:
        """合成并如实报告：谁念的、有没有降级、失败原因是什么。

        返回 ok/wav/file/service/voice/requested_service/requested_voice/degraded/note/error，
        error 是给界面直接显示的中文句子，不是给日志看的堆栈。
        """
        info: dict[str, Any] = {
            "ok": False, "wav": None, "file": "", "service": "", "voice": "",
            "requested_service": "", "requested_voice": "", "degraded": False,
            "note": "", "error": "", "silent": False,
        }
        text = (text or "").strip()
        requested = self._normalize(service or self.service())
        req_voice = (voice or "").strip() or self.current_voice(requested)
        info.update(requested_service=requested, requested_voice=req_voice,
                    service=requested, voice=req_voice)
        if not text:
            info.update(silent=True, error="试听文本为空")
            return info
        if not self.cfg.tts.enabled:
            info.update(silent=True, error="AI 语音未启用：先打开「启用 AI 语音」开关再试听")
            return info
        # speed/volume 传 None 就照旧读配置（现有调用方与缓存 key 语义不变）；
        # 开了「随机变化」才在这里叠抖动 —— 抖动按「这一句」定种子，见 _effect。
        speed = self._effect("speed", speed, text)
        volume = self._effect("volume", volume, text)
        trimmed = self._trim_enabled()
        # 地址覆盖要在算 key 之前定下来：MOSS 多端口 / Index 多实例的同一句话
        # 必须按各自端点分开缓存（以前 key 里没有地址，端口一换会放到别的实例的音频）。
        if params_override is None:
            params_override = self._channel_override(requested)
        endpoint = self._endpoint_tag(params_override)
        engine = self._engine_tag(requested, params_override)
        breaker = self._breaker_key(requested, params_override)
        target = self._cache_path(requested, req_voice, text, speed, volume, trimmed,
                                  endpoint, engine)
        if self._cache_probe(target):
            return self._ok_info(info, target, requested, req_voice)
        if self._broken(breaker):
            reason = f"{requested} 连续失败已熔断，{int(FAIL_COOLDOWN)} 秒后自动恢复"
            if requested == EDGE_SERVICE or not allow_fallback:
                info.update(error=reason)
                return info
            return await self._fallback(info, text, speed, volume, reason, requested, trimmed)
        try:
            raw = await self._synth(requested, req_voice, text, params_override)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._mark_fail(breaker, exc)
            reason = self._readable_error(requested, exc)
            if requested == EDGE_SERVICE or not allow_fallback:
                info.update(error=reason)
                return info
            return await self._fallback(info, text, speed, volume, reason, requested, trimmed)
        return await self._finish(info, raw, target, requested, req_voice, speed, volume, trimmed,
                                  breaker=breaker)

    async def synthesize_wav(self, text: str, service: str | None = None,
                             voice: str | None = None, speed: float | None = None,
                             volume: float | None = None,
                             params_override: dict[str, Any] | None = None) -> Path | None:
        """播报队列用：一定要出声，所以允许降级到 Edge。"""
        info = await self.synthesize_detail(text, service=service, voice=voice, allow_fallback=True,
                                            speed=speed, volume=volume,
                                            params_override=params_override)
        if info.get("ok"):
            wav = info.get("wav")
            return Path(str(wav)) if wav else None
        if info.get("silent"):
            return None
        raise TTSError(str(info.get("error") or "TTS 合成失败"))

    def _effect(self, name: str, override: float | None, text: str = "") -> float:
        """算这一条真正用的语速/音量：显式传入优先，None 才读配置，开了随机再叠抖动。

        语速还要再乘中控台「音频效果控制 › 整体语速」那一格（`audio.effects.speed`）：
        主播调它就是想「所有播报都快一点/慢一点」，只作用于素材文件时等于没生效
        （2026-12 用户报「这个播报语速设置好像没起作用」）。最终语速 =
        `tts.speed`（设置 › AI 语音，合成时加速）× 这里的倍率 —— 和音量的两层
        口径一致（合成音量 × 播放音量）。缓存 key 里本来就有 speed，所以改倍率
        会自然换 key 重合成，不会放到老音频。
        """
        if override is None:
            value = getattr(self.cfg.tts, name, 1.0)
        else:
            value = override
        try:
            value = float(value if value is not None else 1.0)
        except (TypeError, ValueError):
            value = 1.0
        base = value
        audio_cfg = getattr(self.cfg, "audio", None)
        if name == "speed":
            value *= _speed_scale(audio_cfg)
        if audio_cfg is not None and getattr(audio_cfg, "random_enabled", False):
            span = float(getattr(audio_cfg, f"{name}_jitter", 0.0) or 0.0)
            if span > 0 and text:
                # 抖动按「这一句」定种子，而不是每次掷骰子：
                # 真随机会让预取算出的 key 和真正播放时的 key 永远对不上
                # （预取白合成一遍、数字人缓存片也命中不了），同一句话重播还要再合成。
                # 按句定种子 = 不同的话语气不同（用户要的效果），同一句话稳定命中缓存。
                seed = int(hashlib.sha1(
                    f"{name}|{base:.4f}|{text}".encode("utf-8")).hexdigest()[:12], 16)
                value = jitter_value(value, span, random.Random(seed))
            else:
                value = jitter_value(value, span)
        if name == "speed":
            value = max(SPEED_MIN, min(SPEED_MAX, value))
        return value

    def fallback_voice(self) -> dict[str, str]:
        """兜底引擎的 (服务, 音色)：引擎被停用、或者连不上时的落点。"""
        service, voice = self._fallback_voice()
        return {"service": service, "voice": voice}

    def _fallback_voice(self) -> tuple[str, str]:
        """兜底引擎：固定 Edge TTS，音色用 edge_tts 自己的配置，没有再用默认小晓。"""
        conf = self.service_conf("edge_tts")
        voice = (conf.voice or "").strip()
        if not _EDGE_VOICE_RE.match(voice):
            voice = EDGE_DEFAULT_VOICE
        return "edge_tts", voice

    # ── 缓存维护 ──
    def _cache_stats(self) -> tuple[float, int]:
        """一次遍历同时算大小和条数，结果缓存 CACHE_STATS_TTL 秒。"""
        now = time.time()
        cached = getattr(self, "_cache_stats_at", None)
        if cached and now - cached[0] < CACHE_STATS_TTL and cached[3]:
            return cached[1], cached[2]
        total = 0
        count = 0
        for path in CACHE_DIR.glob("*.wav"):
            try:
                total += path.stat().st_size
            except OSError:
                continue
            count += 1
        mb = round(total / 1024 / 1024, 2)
        self._cache_stats_at = (now, mb, count, True)
        return mb, count

    def cache_size(self) -> float:
        return self._cache_stats()[0]

    def cache_count(self) -> int:
        return self._cache_stats()[1]

    def prune_cache(self, max_mb: float | None = None) -> int:
        """把合成缓存按「最久没用到」淘汰到上限以内，返回删掉的文件数。

        以前缓存只增不减：每句 AI 回复、每条播报都落一个 wav，主播机跑几个月
        就是几万个文件、几个 GB（界面显示「合成缓存 2.3 GB」，用户也没有别的办法管）。
        启动时清一次，之后每合成 CACHE_PRUNE_EVERY 条顺手清一次。

        数字人缓存片（与本文件同名的 .mp4，在 data/cache/video）跟着删，
        否则音频淘汰光了、视频缓存变成永远命中不了也删不掉的孤儿。
        """
        limit = float(CACHE_MAX_MB if max_mb is None else max_mb)
        if limit <= 0:
            return 0
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for path in CACHE_DIR.glob("*.wav"):
            try:
                st = path.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, path))
            total += st.st_size
        keep = int(limit * 1024 * 1024)
        if total <= keep:
            return 0
        entries.sort(key=lambda item: item[0])     # 最久没被合成/播放的先删
        removed = 0
        for _mtime, size, path in entries:
            if total <= keep:
                break
            try:
                path.unlink()
            except OSError:
                continue                     # 正在被播放器占用：下一轮再说
            total -= size
            removed += 1
            try:
                clip = VIDEO_CACHE_DIR / (path.stem + ".mp4")
                if clip.is_file():
                    clip.unlink()
            except OSError:
                pass
        if removed:
            self._cache_stats_at = None
            logger.info("TTS 缓存超过 {:.0f} MB，已淘汰最久没用的 {} 个文件", limit, removed)
        return removed

    def clear_cache(self) -> int:
        count = 0
        for path in CACHE_DIR.glob("*.wav"):
            if not _CACHE_NAME_RE.match(path.name):
                continue                     # 不是合成缓存（导出 / 别处留下的 wav），别顺手删
            try:
                path.unlink()
                count += 1
            except OSError:
                pass
        if count:
            self._cache_stats_at = None   # 清完立刻反映真实值，别等 TTL
        logger.info("已清理 TTS 缓存 {} 个文件", count)
        return count

    async def preview(self, text: str, service: str | None = None, voice: str | None = None,
                      allow_fallback: bool = False, url: str = "") -> dict[str, Any]:
        """试听：默认严格模式 —— 指定引擎不可用就返回可读错误，不静默换成 Edge。"""
        target = str(url or "").strip()
        override = {"server_url": target, "api_url": target} if target else None
        return await self.synthesize_detail(text, service=service, voice=voice,
                                            allow_fallback=allow_fallback,
                                            params_override=override)

    def status(self) -> dict[str, Any]:
        name = self._normalize(self.service())
        label = TTS_SERVICES.get(name) or getattr(self.engine(name), "label", "") or name
        return {
            "enabled": bool(self.cfg.tts.enabled),
            "service": name,
            "serviceLabel": label,
            "voice": self.current_voice(),
            "mode": getattr(self.cfg.tts, "mode", "local"),
            "speed": self.cfg.tts.speed,
            "volume": self.cfg.tts.volume,
            "cacheMb": self.cache_size(),
            "cacheCount": self.cache_count(),
            "uses": self._uses,
            "fails": {k: v[0] for k, v in self._fail.items() if v[0]},
            "cacheHits": self._cache_hits,
            "cacheMisses": self._cache_misses,
            "cacheHitRate": self.cache_hit_stats()["hitRate"],
            "cache": self.cache_hit_stats(),
        }

    async def close(self) -> None:
        for eng in list(self._engines.values()):
            try:
                await eng.close()
            except Exception:
                pass
        self._engines.clear()
