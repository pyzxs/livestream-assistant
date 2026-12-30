# -*- coding: UTF-8 -*-
"""硅基流动（SiliconFlow）云端 TTS。

接口跟 OpenAI 同一套形状，一次 POST 出声：

    POST https://api.siliconflow.cn/v1/audio/speech
    Header: Authorization: Bearer <API Key>
    Body:   {"model": "FunAudioLLM/CosyVoice2-0.5B",
             "input": "要念的字",
             "voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
             "response_format": "mp3",
             "sample_rate": 32000,     （可选）
             "speed": 1.0,             （可选）
             "gain": 0}                （可选，dB）
    回包: audio/* 字节

为什么单开一个引擎而不是让用户用「OpenAI 兼容云端」：
那家的地址、模型名、音色全要手填（出厂都留空，填错就只剩一句「还没填服务地址」）；
硅基流动这三样是固定的，用户只要粘一个 Key 就能用，所以这里给它们出厂默认值，
音色也按它的「模型名:音色名」约定内置一张表（见 SILICONFLOW_VOICES）。
地址仍然是可改的（指向代理/自建网关），只是留空时回落到官方默认。

配置（都在 tts.services.siliconflow_tts 里，不新增字段）：
- server_url              服务地址，留空 = https://api.siliconflow.cn/v1
- voice                   音色 id，形如 模型名:音色名
- extra.model             模型名称，留空 = FunAudioLLM/CosyVoice2-0.5B
- extra.api_key           API Key（留空则读环境变量 SILICONFLOW_API_KEY）
- extra.sample_rate       采样率（可选，留空不传）
- extra.gain              音量增益 dB（可选，留空不传）
- extra.voice_list        额外音色候选（逗号分隔），只影响界面下拉

关于 401「Token is invalid.」（2026-12 用户截图那一类）：
上游只在 Key 不对时回这么一句，界面上完全看不出是「少复制了一位」还是「Key 被删了」。
所以这里的处理是两层：粘进来时先用 normalize_key() 洗掉引号 / Bearer 前缀 / 换行，
真被拒（401/403）时在报错里带上当前 Key 的长度，并点明「大概是复制不全」。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.tts.base import TTSError
from src.utils.tts.http_util import fetch_audio, join_url
from src.utils.tts.openai_tts import SPEECH_PATH, OpenAITTS

DEFAULT_BASE = "https://api.siliconflow.cn/v1"
DEFAULT_MODEL = "FunAudioLLM/CosyVoice2-0.5B"
DEFAULT_VOICE = DEFAULT_MODEL + ":alex"
# 官方预置音色（CosyVoice2）：id 是「模型名:音色名」，名字给界面当下拉文案
VOICE_NAMES = (
    "alex", "anna", "bella", "benjamin",
    "charles", "claire", "david", "diana",
)
SILICONFLOW_VOICES: dict[str, str] = {DEFAULT_MODEL + ":" + name: name for name in VOICE_NAMES}
# 复刻音色列表接口：拿不到就当没有（各家账号权限不同，不许因为这个报错炸合成）
VOICE_LIST_PATH = "/audio/voice/list"
# 上传参考音频（复刻音色）：POST 一段 wav + 自定义音色名 + 这段录音说的话，
# 回一个 uri（speech:名字:xxx:xxx），之后合成时把它当 voice 填。
UPLOAD_PATH = "/uploads/audio/voice"
_API_KEY_ENV = "SILICONFLOW_API_KEY"
# 硅基流动的 Key 是 sk- + 48 位，共 51 个字符。401 时拿它跟用户手里的 Key 对一下：
# 「少了最后一位」这种事，光看上游那句 Token is invalid 是看不出来的。
KEY_LEN = 51
# 粘贴 Key 时常见的脏数据：整段带引号、前面顺手带上 Authorization: Bearer、夹了换行 / 零宽字符。
# 这些上游一律回 401 Token is invalid，所以进门前先洗干净。
_KEY_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"
_AUTH_PREFIX = re.compile(r"^\s*(?:authorization\s*:\s*)?(?:bearer\s+)?", re.I)
_KEY_QUOTES = "\"'\u201c\u201d\u2018\u2019\u3000" + chr(96)


def normalize_key(raw: Any) -> str:
    """把粘来的 API Key 洗干净：去引号、Bearer 前缀、空白与零宽字符。

    只清「明显是复制带进来的那层壳」，不动 Key 本身；真不干净也照发，
    由上游 401 兜底（报错里会带上长度，见 SiliconFlowTTS._http_error）。
    """
    text = str(raw or "")
    if not text:
        return ""
    text = "".join(
        ch for ch in text if ch not in _KEY_ZERO_WIDTH and ch not in "\r\n\t"
    ).strip()
    if not text:
        return ""
    # 壳可能套了几层（"Bearer sk-…" 外面还带引号），剥到不再变为止
    for _ in range(3):
        before = text
        text = _AUTH_PREFIX.sub("", text).strip().strip(_KEY_QUOTES).strip()
        if text == before:
            break
    return text


class SiliconFlowTTS(OpenAITTS):
    """硅基流动：OpenAI 形状 + 固定的地址/模型/音色约定。"""

    name = "siliconflow_tts"
    label = "硅基流动"

    # ---- 配置读取 -------------------------------------------------------

    def _base(self, params: dict[str, Any]) -> str:
        base = str(params.get("server_url") or "").strip() or DEFAULT_BASE
        if "://" not in base:
            base = "https://" + base
        return base.rstrip("/")

    def _endpoint(self, params: dict[str, Any]) -> str:
        return join_url(self._base(params), SPEECH_PATH)

    def _model(self, params: dict[str, Any]) -> str:
        model = str((params.get("extra") or {}).get("model") or "").strip()
        return model or DEFAULT_MODEL

    def _key(self, params: dict[str, Any]) -> str:
        extra = params.get("extra") or {}
        key = normalize_key(extra.get("api_key")) or normalize_key(os.environ.get(_API_KEY_ENV, ""))
        if not key:
            raise TTSError(
                f"硅基流动还没填 API Key（留空时读环境变量 {_API_KEY_ENV}）："
                "在 SiliconFlow 控制台「API 密钥」里建一个，粘进克隆管理的硅基流动服务里"
            )
        return key

    def _http_error(self, resp: httpx.Response, key: str) -> TTSError:
        """把上游的 HTTP 错误翻成人话。

        401 / 403 一律是 Key 的问题，而硅基流动只会说一句 Token is invalid：
        用户看到的就是「我明明填了 token 怎么还说我 token 不对」。这里补上
        「当前 Key 多少位 / 正常多少位」，少复制一位这种错一眼就能对上。
        """
        text = self._error_text(resp)
        if resp.status_code in (401, 403):
            return TTSError(
                f"硅基流动 HTTP {resp.status_code}：{text}"
                f"（当前 Key 共 {len(key)} 个字符，硅基流动的 Key 一般是 sk- 开头共 {KEY_LEN} 位；"
                "多半是复制时少了一位，或者这个 Key 已经被删除 / 停用。"
                "去 SiliconFlow 控制台「API 密钥」重新完整复制一个，粘进「克隆管理 › 硅基流动」的 "
                "API Key，别带引号和空格）"
            )
        return TTSError(f"硅基流动 HTTP {resp.status_code}：{text}")

    @staticmethod
    def _number(extra: dict[str, Any], field: str) -> float | None:
        raw = extra.get(field)
        if raw in (None, ""):
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    # ---- 请求体 ---------------------------------------------------------

    def build_payload(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, Any]:
        """硅基流动的 body：OpenAI 那三样 + 可选 sample_rate / gain。"""
        extra = params.get("extra") or {}
        payload: dict[str, Any] = {
            "model": self._model(params),
            "input": text,
            "response_format": str(extra.get("response_format") or "mp3"),
        }
        chosen = str(voice or params.get("voice") or "").strip() or DEFAULT_VOICE
        # 只给音色名（alex）时补上模型前缀，硅基流动要求「模型名:音色名」
        if ":" not in chosen:
            chosen = self._model(params) + ":" + chosen
        payload["voice"] = chosen
        sample_rate = self._number(extra, "sample_rate")
        if sample_rate and sample_rate > 0:
            payload["sample_rate"] = int(sample_rate)
        gain = self._number(extra, "gain")
        if gain is not None:
            payload["gain"] = gain
        speed = self._number(extra, "speed")
        if speed and speed > 0:
            payload["speed"] = speed
        return payload

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        spoken = (text or "").strip()
        if not spoken:
            raise TTSError("合成文本为空")
        url = self._endpoint(params)
        payload = self.build_payload(spoken, voice, params)
        key = self._key(params)
        headers = {"Authorization": "Bearer " + key}
        client = self._http()
        try:
            resp = await client.post(url, json=payload, headers=headers)
        except Exception as exc:  # noqa: BLE001 - 连接错误统一成中文提示
            raise TTSError(f"硅基流动请求失败（{url}）：{exc}") from exc
        if resp.status_code >= 400:
            raise self._http_error(resp, key)
        return await fetch_audio(client, resp)

    # ---- 复刻音色 -------------------------------------------------------

    async def remote_voices(self, params: dict[str, Any]) -> dict[str, str]:
        """拉账号里的复刻音色（GET /audio/voice/list）。

        这是加分项：没权限、接口改版、网络不通都只记一条 debug 日志，
        返回空字典，让界面继续用内置音色表，绝不影响合成。

        回包形状是 {"result": [{"uri": ..., "customName": ...}]}（2026-12 实测），
        老代码只认 data / list / results，结果账号里已经复刻好的音色永远不出现在
        下拉里——所以 result 也一起认。
        """
        url = join_url(self._base(params), VOICE_LIST_PATH)
        key = self._key(params)
        headers = {"Authorization": "Bearer " + key}
        client = self._http()
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                if resp.status_code in (401, 403):
                    logger.warning("硅基流动复刻音色列表被拒（HTTP {}）：{}", resp.status_code, self._error_text(resp))
                return {}
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - 拉不到就当没有
            logger.debug("硅基流动复刻音色列表拉取失败：{}", exc)
            return {}
        rows: Any = data
        if isinstance(data, dict):
            rows = (
                data.get("data") or data.get("list") or data.get("results")
                or data.get("result") or []
            )
        out: dict[str, str] = {}
        if isinstance(rows, list):
            for item in rows:
                if isinstance(item, str):
                    out[item] = item
                elif isinstance(item, dict):
                    voice = str(
                        item.get("uri") or item.get("voice") or item.get("id") or ""
                    ).strip()
                    if not voice:
                        continue
                    label = str(item.get("customName") or item.get("name") or "").strip()
                    out[voice] = label or voice
        return out

    async def upload_voice(
        self,
        params: dict[str, Any],
        audio: bytes,
        filename: str,
        custom_name: str,
        text: str,
    ) -> dict[str, str]:
        """把一段录音传到硅基流动，换回可用的音色 uri（POST /uploads/audio/voice）。

        上游要四样东西：file（wav 字节）、model（音色风格模型，就是合成用的那个）、
        customName（自己起的音色名）、text（这段录音里说的话，复刻时照它对齐）。
        成功回包 {"uri": "speech:名字:xxx:xxx"}，这个 uri 就是之后合成时 voice 要填的值；
        名字重了上游会自己加后缀，所以同一个 wav 传两次会得到两个 uri。
        """
        blob = bytes(audio or b"")
        if not blob:
            raise TTSError("要上传的音频是空的")
        spoken = str(text or "").strip()
        if not spoken:
            raise TTSError(
                "硅基流动复刻音色要填「这段录音说的话」（接口必填项 text），照着录音打一遍"
            )
        name = str(custom_name or "").strip() or Path(str(filename or "")).stem or "voice"
        model = self._model(params)
        url = join_url(self._base(params), UPLOAD_PATH)
        key = self._key(params)
        headers = {"Authorization": "Bearer " + key}
        data = {"model": model, "customName": name, "text": spoken}
        files = {"file": (str(filename or "voice.wav"), blob, "audio/wav")}
        client = self._http()
        try:
            resp = await client.post(url, headers=headers, data=data, files=files)
        except Exception as exc:  # noqa: BLE001 - 连接错误统一成中文提示
            raise TTSError(f"硅基流动上传音色失败（{url}）：{exc}") from exc
        if resp.status_code >= 400:
            raise self._http_error(resp, key)
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001 - 不是 JSON 就当没回 uri
            body = {}
        uri = ""
        if isinstance(body, dict):
            uri = str(body.get("uri") or "").strip()
            if not uri and isinstance(body.get("data"), dict):
                uri = str((body.get("data") or {}).get("uri") or "").strip()
        if not uri:
            raise TTSError(f"硅基流动没回音色 uri：{str(body)[:200]}")
        return {"uri": uri, "name": name, "model": model}
