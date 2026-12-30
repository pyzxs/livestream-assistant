# -*- coding: UTF-8 -*-
"""Kokoro TTS（hexgrad/Kokoro-82M）HTTP 引擎。

本机默认对齐的是 **jianchang512/kokoro-uiapi**（Flask + waitress，
默认 127.0.0.1:5066），它同时提供两个接口：

    POST {base}/v1/audio/speech     # OpenAI 兼容：{input, voice, speed} -> mp3 字节
    POST {base}/synthesize          # 自家接口：{text, voice, speed, keep_spacing, auto_speed}
                                    #   -> {"status":"ok","data":"/temp/xxx.mp3"}，再 GET {base}+data

社区另一套是 **Kokoro-FastAPI**（默认 8880），只有 /v1/audio/speech，会在响应里按
response_format 给 wav/mp3。两套的 /v1/audio/speech 是同一个形状，所以这里以它为主路径，
/synthesize 作为 404/405 时的兜底，服务地址填哪个都能用。

四个容易踩的点：

1. **它现在也能"克隆"**：kokoro-uiapi 额外提供了 POST /api/voice/clone（multipart 上传
   3~60 秒 wav），服务端在 Kokoro 的 style 向量空间里造一个新的参照点，落成
   voices/<voice_id>.pt（id 形如 z_clone_laowang，首字母仍是语言码）。这类音色只
   存在于服务端，静态表 KOKORO_VOICES 里不会有，靠 remote_voice_table() 问
   GET /voices 拿回来；合成时直接把 id 当 voice 传来即可，服务端会自己解析 .pt。
2. **中文要装 misaki[zh]**：Kokoro 的 G2P 走 misaki，中文需要额外依赖（jieba / pypinyin /
   ordered-set…）。kokoro-uiapi 自己带了 cn_tn 做中文规整（z 开头的音色才会用），
   但底层 phonemizer 仍要 misaki[zh]；服务端没装好时错误原文会透到「运行日志」，这里不猜。
3. **lang_code 取音色首字母**：a=美式英语、b=英式英语、e=西班牙语、f=法语、h=印地语、
   i=意大利语、j=日语、p=葡萄牙语、z=中文。Kokoro 的 id 命名规则就是「语言+性别+名字」，
   服务端自己也这么推（kokoro-uiapi 里就是 KPipeline(lang_code=voice[0])）。
4. **端口 5066 只是本机惯例，不是硬编码**：server_url 可以填完整地址（…/v1/audio/speech），
   也可以只填到端口，或者填到 /v1 —— 下面的 _endpoint() 会把路径补齐，且绝不重复拼。

另外两个现实约束：

- kokoro-uiapi 是**同步 Flask**（waitress threads=8），一次请求里现建 KPipeline，
  第一次合成要加载模型（几秒到更久），所以超时按 CLIENT_TIMEOUT（180s）算，别用本地的 120s。
- 它按 text+voice+speed 的 md5 把结果缓存在 temp/ 下，同一句话重复合成几乎是瞬时的。

音色表是 Kokoro-82M v1.1 的预置全集。服务端除了这些内置角色，还可能有多出来的
克隆音色（z_clone_* 之类），由 remote_voice_table() 从 GET /voices 拉回来补进下拉框；
服务端没起时自动忽略，退回静态表。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import CLIENT_TIMEOUT, download_audio, fetch_audio, join_url

# kokoro-uiapi 的默认监听地址。用户没填 server_url 时用这个。
DEFAULT_SERVER = "http://127.0.0.1:5066"
DEFAULT_VOICE = "zf_xiaoxiao"
SPEECH_PATH = "/v1/audio/speech"
# 兜底用的老接口。第一个是 kokoro-uiapi 自家的 /synthesize（回 JSON 里的临时文件路径），
# 后面几个是自己用 kokoro-onnx 包一层 /tts 的脚本常见写法。
SYNTH_PATH = "/synthesize"
LEGACY_PATHS = (SYNTH_PATH, "/tts", "/api/tts", "/generate")

# 预置音色。key 就是接口里的 voice 值，**别改名** —— 服务端认这个 id，改名只会 400/422。
KOKORO_VOICES: dict[str, str] = {
    # 中文（lang_code = z）—— kokoro-uiapi 里最常用的就是这 8 个
    "zf_xiaobei": "晓北（女 · 中文）",
    "zf_xiaoni": "晓妮（女 · 中文）",
    "zf_xiaoxiao": "晓晓（女 · 中文）",
    "zf_xiaoyi": "晓伊（女 · 中文）",
    "zm_yunjian": "云健（男 · 中文）",
    "zm_yunxi": "云希（男 · 中文）",
    "zm_yunxia": "云夏（男 · 中文）",
    "zm_yunyang": "云扬（男 · 中文）",
    # 美式英语（lang_code = a）
    "af_alloy": "Alloy（女 · 美式英语）",
    "af_aoede": "Aoede（女 · 美式英语）",
    "af_bella": "Bella（女 · 美式英语）",
    "af_heart": "Heart（女 · 美式英语）",
    "af_jessica": "Jessica（女 · 美式英语）",
    "af_kore": "Kore（女 · 美式英语）",
    "af_nicole": "Nicole（女 · 美式英语）",
    "af_nova": "Nova（女 · 美式英语）",
    "af_river": "River（女 · 美式英语）",
    "af_sarah": "Sarah（女 · 美式英语）",
    "af_sky": "Sky（女 · 美式英语）",
    "am_adam": "Adam（男 · 美式英语）",
    "am_echo": "Echo（男 · 美式英语）",
    "am_eric": "Eric（男 · 美式英语）",
    "am_fenrir": "Fenrir（男 · 美式英语）",
    "am_liam": "Liam（男 · 美式英语）",
    "am_michael": "Michael（男 · 美式英语）",
    "am_onyx": "Onyx（男 · 美式英语）",
    "am_puck": "Puck（男 · 美式英语）",
    "am_santa": "Santa（男 · 美式英语）",
    # 英式英语（lang_code = b）
    "bf_alice": "Alice（女 · 英式英语）",
    "bf_emma": "Emma（女 · 英式英语）",
    "bf_isabella": "Isabella（女 · 英式英语）",
    "bf_lily": "Lily（女 · 英式英语）",
    "bm_daniel": "Daniel（男 · 英式英语）",
    "bm_fable": "Fable（男 · 英式英语）",
    "bm_george": "George（男 · 英式英语）",
    "bm_lewis": "Lewis（男 · 英式英语）",
    # 日语（lang_code = j）
    "jf_alpha": "Alpha（女 · 日语）",
    "jf_gongitsune": "Gongitsune（女 · 日语）",
    "jf_nezumi": "Nezumi（女 · 日语）",
    "jf_tebukuro": "Tebukuro（女 · 日语）",
    "jm_kumo": "Kumo（男 · 日语）",
    # 法语（lang_code = f）
    "ff_siwis": "Siwis（女 · 法语）",
    # 意大利语（lang_code = i）
    "if_sara": "Sara（女 · 意大利语）",
    "im_nicola": "Nicola（男 · 意大利语）",
    # 印地语（lang_code = h）
    "hf_alpha": "Alpha（女 · 印地语）",
    "hf_beta": "Beta（女 · 印地语）",
    "hm_omega": "Omega（男 · 印地语）",
    "hm_psi": "Psi（男 · 印地语）",
    # 西班牙语（lang_code = e）
    "ef_dora": "Dora（女 · 西班牙语）",
    "em_alex": "Alex（男 · 西班牙语）",
    "em_santa": "Santa（男 · 西班牙语）",
    # 葡萄牙语（lang_code = p）
    "pf_dora": "Dora（女 · 葡萄牙语）",
    "pm_alex": "Alex（男 · 葡萄牙语）",
    "pm_santa": "Santa（男 · 葡萄牙语）",
}

# 按语言分组的音色（给文档/界面提示用，顺序与上面一致）
KOKORO_VOICE_GROUPS: dict[str, tuple[str, ...]] = {
    "中文": ("zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi",
             "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang"),
    "美式英语": ("af_alloy", "af_aoede", "af_bella", "af_heart", "af_jessica", "af_kore",
                 "af_nicole", "af_nova", "af_river", "af_sarah", "af_sky",
                 "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam", "am_michael",
                 "am_onyx", "am_puck", "am_santa"),
    "英式英语": ("bf_alice", "bf_emma", "bf_isabella", "bf_lily",
                 "bm_daniel", "bm_fable", "bm_george", "bm_lewis"),
    "日语": ("jf_alpha", "jf_gongitsune", "jf_nezumi", "jf_tebukuro", "jm_kumo"),
    "法语": ("ff_siwis",),
    "意大利语": ("if_sara", "im_nicola"),
    "印地语": ("hf_alpha", "hf_beta", "hm_omega", "hm_psi"),
    "西班牙语": ("ef_dora", "em_alex", "em_santa"),
    "葡萄牙语": ("pf_dora", "pm_alex", "pm_santa"),
}

# 音色首字母 -> lang_code。Kokoro 的 id 命名规则就是「语言 + 性别 + 名字」。
_LANG_BY_PREFIX = {
    "a": "a",  # 美式英语
    "b": "b",  # 英式英语
    "e": "e",  # 西班牙语
    "f": "f",  # 法语
    "h": "h",  # 印地语
    "i": "i",  # 意大利语
    "j": "j",  # 日语
    "p": "p",  # 葡萄牙语
    "z": "z",  # 中文
}
# Kokoro 原生语速的合理区间，超出就夹住（1.0 之外还有全局 tts.speed 会再加速一次）
_SPEED_MIN, _SPEED_MAX = 0.5, 2.0


def _clamp_speed(value: Any) -> float:
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return 1.0
    if speed != speed or speed <= 0:  # NaN / 0 / 负数
        return 1.0
    return max(_SPEED_MIN, min(_SPEED_MAX, speed))


class KokoroTTS(TTSEngine):
    """调用 kokoro-uiapi / Kokoro-FastAPI 合成语音。"""

    name = "kokoro"
    label = "Kokoro TTS"

    def __init__(self, cfg):
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None

    # ---- 基础设施 -------------------------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    @staticmethod
    def _base(params: dict[str, Any]) -> str:
        raw = str(params.get("server_url") or "").strip().rstrip("/")
        if not raw:
            return DEFAULT_SERVER
        # 用户常直接填「127.0.0.1:5066」：没有协议头的话 httpx 会报 Invalid URL，
        # 这里补一个 http:// 比让人去猜错在哪省事（本机服务基本都是明文 http）。
        if "://" not in raw:
            raw = "http://" + raw
        return raw

    def _endpoint(self, params: dict[str, Any]) -> str:
        """把「只填端口 / 填到 /v1 / 填完整地址」三种写法统一成合成地址。"""
        base = self._base(params)
        path = urlparse(base).path.rstrip("/")
        if path in ("", "/"):
            return base + SPEECH_PATH
        if path == "/v1":
            return base + "/audio/speech"
        # 用户自己写了路径（比如 /v1/audio/speech 或自建的 /tts）就原样用，
        # 别拼成 /tts/v1/audio/speech 这种必然 404 的地址。
        return base

    @staticmethod
    def _root(params: dict[str, Any]) -> str:
        parsed = urlparse(KokoroTTS._base(params))
        if not parsed.scheme or not parsed.netloc:
            return KokoroTTS._base(params)
        return f"{parsed.scheme}://{parsed.netloc}"

    # ---- 请求体 ---------------------------------------------------------

    def _payload(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        extra = params.get("extra") or {}
        chosen = str(voice or params.get("voice") or "").strip() or DEFAULT_VOICE
        payload: dict[str, Any] = {
            "model": str(extra.get("model") or "kokoro"),
            "input": text,
            "voice": chosen,
            "response_format": str(extra.get("response_format") or "wav"),
            "speed": _clamp_speed(extra.get("speed")),
        }
        lang = str(extra.get("lang_code") or "").strip().lower()
        if not lang:
            lang = _LANG_BY_PREFIX.get(chosen[:1].lower(), "")
        if lang:
            payload["lang_code"] = lang
        return payload

    # ---- 错误信息 -------------------------------------------------------

    def _error_text(self, resp: httpx.Response) -> str:
        """尽量把服务端的真实原因抠出来。

        kokoro-uiapi 的两种错误体：
          /v1/audio/speech -> {"error": {"message": "...", "type": "...", ...}}
          /synthesize      -> {"error": "..."}
        """
        message = ""
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001 - 不是 JSON 就退回原文
            data = None
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or "")
            elif err:
                message = str(err)
            if not message:
                message = str(data.get("detail") or data.get("message") or "")
        if not message:
            message = (resp.text or "").strip()
        return f"{self.label} HTTP {resp.status_code}: {message[:200]}"

    # ---- 兜底接口 -------------------------------------------------------

    async def _audio_from_json(
        self, client: httpx.AsyncClient, resp: httpx.Response, root: str
    ) -> bytes | None:
        """解析 kokoro-uiapi /synthesize 的 {"status":"ok","data":"/temp/x.mp3"}。"""
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001 - 不是 JSON 就交给 fetch_audio
            return None
        if not isinstance(data, dict):
            return None
        rel = data.get("data") or data.get("file") or data.get("path")
        if not isinstance(rel, str) or not rel.strip():
            return None
        target = rel.strip()
        if target.startswith(("http://", "https://")):
            return await download_audio(client, target)
        # data 形如 /temp/dubbing-end-<md5>.mp3，挂在同一个服务上
        return await download_audio(client, join_url(root, target))

    async def _try_legacy(
        self, client: httpx.AsyncClient, params: dict[str, Any], payload: dict[str, Any]
    ) -> bytes | None:
        """OpenAI 兼容地址不存在时，退回 {text, voice, speed} 的老接口。"""
        body = {
            "text": payload["input"],
            "voice": payload["voice"],
            "speed": payload["speed"],
        }
        root = self._root(params)
        for path in LEGACY_PATHS:
            url = root + path
            try:
                resp = await client.post(url, json=body)
            except Exception:  # noqa: BLE001 - 兜底探测，失败就继续试下一条
                continue
            if resp.status_code in (404, 405):
                continue
            if resp.status_code >= 400:
                raise TTSError(self._error_text(resp))
            if path == SYNTH_PATH:
                audio = await self._audio_from_json(client, resp, root)
                if audio:
                    return audio
            return await fetch_audio(client, resp)
        return None

    # ---- 主流程 ---------------------------------------------------------

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        url = self._endpoint(params)
        payload = self._payload(spoken, voice, params)
        client = self._http()
        try:
            resp = await client.post(url, json=payload)
        except Exception as exc:
            raise TTSError(
                f"{self.label} 服务连不上（{url}）：{exc}。"
                f"请先启动 Kokoro 服务（kokoro-uiapi 默认 {DEFAULT_SERVER}），"
                "或在通道里把服务地址改成实际地址"
            ) from exc
        if resp.status_code in (404, 405):
            legacy = await self._try_legacy(client, params, payload)
            if legacy is not None:
                return legacy
            raise TTSError(
                f"{self.label} 合成接口不存在（{url} 返回 HTTP {resp.status_code}）。"
                f"服务地址填成 http://主机:端口 即可，程序会自己补 {SPEECH_PATH}"
                f"（老版本兜底 {SYNTH_PATH}）"
            )
        if resp.status_code >= 400:
            raise TTSError(self._error_text(resp))
        return await fetch_audio(client, resp)

# 服务端音色表接口：kokoro-uiapi 把内置角色 + 克隆音色(z_clone_*) 一起列出来
VOICES_PATH = "/voices"


def _voices_url(params: dict[str, Any]) -> str:
    """从 server_url 推出 GET /voices 的地址（用户可能已经填到 /v1/audio/speech 或 /synthesize）。"""
    base = KokoroTTS._base(params)
    parsed = urlparse(base)
    path = parsed.path.rstrip("/")
    for suffix in ("/v1/audio/speech", "/audio/speech", "/synthesize", "/v1"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    if not parsed.netloc:
        return join_url(base, VOICES_PATH)
    return f"{parsed.scheme}://{parsed.netloc}{path}{VOICES_PATH}"


async def remote_voice_table(params: dict[str, Any]) -> dict[str, str]:
    """问本地 kokoro-uiapi 要音色表（含克隆音色），服务不在线就返回空字典。

    只用于「音色下拉框」，绝不能因为服务没起就卡住界面，所以连接超时放得很短，
    任何异常都吞掉退化成静态表。返回 {voice_id: 显示名}。
    """
    url = _voices_url(params)
    timeout = httpx.Timeout(6.0, connect=3.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url)
        if resp.status_code >= 400:
            return {}
        data = resp.json()
    except Exception:  # noqa: BLE001 - 服务没起 / 返回非 JSON 都不该影响界面
        return {}
    table: dict[str, str] = {}
    if isinstance(data, dict):
        raw = data.get("map")
        if isinstance(raw, dict):
            for key, val in raw.items():
                name = str(key or "").strip()
                if name:
                    table[name] = str(val or name)
        items = data.get("voices") or []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("id") or "").strip()
        if name and name not in table:
            table[name] = str(item.get("name") or name)
    return table

