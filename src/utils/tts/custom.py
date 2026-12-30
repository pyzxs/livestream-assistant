# -*- coding: UTF-8 -*-
"""自定义 TTS 服务：用户自己填地址和字段名，把任意 HTTP 合成接口接进来。

为什么要有它：MOSS / IndexTTS / Kokoro 这些是「一个引擎一份代码」，社区里新出的推理
服务（one-api、各家 FastAPI 封装、公司内部网关）不可能为了接一个地址就发一版客户端。
这里把协议压成几个可填的字段：

    接口地址      POST/GET 目标 URL，整条写全（不拼 /tts 之类的路径）
    私钥（api_key）Authorization: Bearer <私钥>（云端克隆服务常用；请求头里写了就不覆盖）
    模型名称      请求体里的 model（对方不认模型就不填）
    请求方法      POST / GET（GET 时文本走 query string）
    请求体格式    JSON / 表单（表单 = application/x-www-form-urlencoded）
    文本字段名    默认 text
    音色字段名    默认 voice（留空 = 一个音色字段都不发）
    额外参数      每行 k=v，值里可以用 {text} / {voice} 占位
    请求头        每行 Name: value（鉴权、租户 ID 这类）

响应统一交给 http_util.fetch_audio：二进制音频原样收，JSON 里抠 base64 或下载链接，
所以「返回 wav/mp3 字节」和「返回 {"url": ...}」两种网关风格都能用。

音色：本引擎不内置任何音色表，voice 原样发到音色字段；下拉候选来自服务配置里的
extra.voice_list（逗号分隔），由 app/tts/views.py 的 _voice_list 提供。
"""
from __future__ import annotations

from typing import Any

import httpx

from src.utils.tts.base import TTSEngine, TTSError
from src.utils.tts.http_util import LOCAL_TIMEOUT, fetch_audio

DEFAULT_TEXT_FIELD = "text"
DEFAULT_VOICE_FIELD = "voice"
# 「模型名称」那一格带的请求体字段名（云端网关几乎都要，本地推理服务多数不认，留空就不发）
DEFAULT_MODEL_FIELD = "model"
# 界面下拉里这两个值是 id，这里再兜一层中文，用户手改配置文件写成「表单」也能跑
FORM_BODY_VALUES = ("form", "表单", "urlencoded", "x-www-form-urlencoded")


def _lines(raw: Any) -> list[str]:
    """按行（或分号）切分：界面里是单行输入框，用户往往用 ; 分隔多组，别只认换行。"""
    parts: list[str] = []
    for chunk in str(raw or "").replace("；", ";").splitlines():
        parts.extend(chunk.split(";"))
    return [part.strip() for part in parts if part.strip()]


def parse_params(raw: Any, text: str = "", voice: str = "") -> dict[str, str]:
    """把「每行 k=v」解析成请求体字段，值里的 {text} / {voice} 换成实际内容。

    没有 = 的行直接跳过（注释、空行留在里面很常见）；支持占位是因为部分网关要求
    包一层再发，比如 input=说：{text}。
    """
    payload: dict[str, str] = {}
    for line in _lines(raw):
        key, sep, value = line.partition("=")
        name = key.strip()
        if not sep or not name:
            continue
        payload[name] = value.strip().replace("{text}", text).replace("{voice}", voice)
    return payload


def parse_headers(raw: Any, text: str = "", voice: str = "") -> dict[str, str]:
    """把「每行 Name: value」解析成请求头；中文全角冒号也认（复制粘贴来的一堆）。"""
    headers: dict[str, str] = {}
    for line in _lines(raw):
        name, sep, value = line.replace("：", ":").partition(":")
        name = name.strip()
        if not sep or not name:
            continue
        headers[name] = value.strip().replace("{text}", text).replace("{voice}", voice)
    return headers


class CustomTTS(TTSEngine):
    """把配置里的地址/字段名翻译成一次 HTTP 请求的自定义引擎。"""

    name = "custom"
    label = "自定义服务"

    def __init__(self, cfg) -> None:
        super().__init__(cfg)
        self._client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=LOCAL_TIMEOUT)
        return self._client

    # ── 请求拼装（纯函数部分，单测直接调，不用起服务）──
    def endpoint(self, params: dict[str, Any]) -> str:
        url = str(params.get("server_url") or "").strip()
        if not url:
            raise TTSError("自定义服务：先在「接口地址」里填完整的 URL（例如 http://127.0.0.1:9000/tts）")
        if not url.lower().startswith(("http://", "https://")):
            raise TTSError("自定义服务：接口地址要以 http:// 或 https:// 开头：" + url)
        return url

    def build_payload(self, text: str, voice: str, params: dict[str, Any]) -> dict[str, str]:
        extra = params.get("extra") or {}
        text_field = str(extra.get("text_field") or DEFAULT_TEXT_FIELD).strip()
        # 音色字段名要区分「没配」和「配成空」：老配置里没有这个键时用默认 voice，
        # 用户手动清空 = 明确表示这个接口不吃音色，那就一个字段都不发。
        voice_field = DEFAULT_VOICE_FIELD if extra.get("voice_field") is None \
            else str(extra.get("voice_field")).strip()
        payload: dict[str, str] = {}
        if text_field:
            payload[text_field] = text
        # 音色留空（或通道没选音色）时一个字段都不发，别把空字符串塞给服务端
        if voice_field and str(voice or "").strip():
            payload[voice_field] = str(voice).strip()
        payload.update(parse_params(extra.get("params"), text, voice or ""))
        # 「模型名称」：界面上那一格（用户 2026-12 要求自定义云端服务有这个输入框）。
        # 额外参数里自己写了 model 的以自己写的为准，不覆盖。
        model = str(extra.get("model") or "").strip()
        if model and DEFAULT_MODEL_FIELD not in payload:
            payload[DEFAULT_MODEL_FIELD] = model
        return payload

    def request_options(self, params: dict[str, Any], text: str = "", voice: str = "") -> tuple[str, bool]:
        """(method, form)：method 只会是 GET/POST，form=True 走表单编码。"""
        extra = params.get("extra") or {}
        method = str(extra.get("method") or "POST").strip().upper()
        if method not in ("GET", "POST"):
            method = "POST"
        body = str(extra.get("body_type") or "json").strip().lower()
        return method, body in FORM_BODY_VALUES

    def auth_headers(self, params: dict[str, Any], text: str = "", voice: str = "") -> dict[str, str]:
        """请求头 = 配置里写的那几行 + 界面上「私钥」那一格。

        用户 2026-12 要求自定义云端服务商有「私钥」输入框：云端网关基本都是
        Authorization: Bearer <key>，所以这里自动拼一条；请求头里已经手写了
        Authorization（老配置、或对方要 Bearer 之外的形状）就以手写的为准。
        """
        extra = params.get("extra") or {}
        headers = parse_headers(extra.get("headers"), text, voice or "")
        key = str(extra.get("api_key") or "").strip()
        if key and not any(name.lower() == "authorization" for name in headers):
            headers["Authorization"] = f"Bearer {key}"
        return headers

    @staticmethod
    def http_error(status: int, body: str, url: str, method: str) -> str:
        """把 405 / 404 这类「地址配错」翻成能直接照做的提示。

        405 的典型来源：地址只填到域名/端口，POST 打到了只接受 GET 的 `/`（FastAPI 的
        {"detail":"Method Not Allowed"} 就是这种）。日志里只写 HTTP 405 没人看得懂该改哪。
        """
        msg = f"自定义服务 HTTP {status}: {(body or '')[:200]}"
        if status == 405:
            msg += (
                f"。{method} 不被 {url} 接受（405 = 路径存在，但不支持这个方法）："
                "先看「接口地址」是不是只填到域名/端口、漏了具体路径"
                "（常见是 /tts、/api/generate、/v1/audio/speech）；也可能这个服务只收另一种请求方法。"
                "对端如果是 MOSS-TTS，直接用内置「MOSS-TTS」引擎填 http://127.0.0.1:端口 即可，"
                "它自己会拼 /api/generate。"
            )
        elif status == 404:
            msg += "。路径不存在：自定义服务不会自动补 /tts 之类的后缀，地址要整条写全。"
        return msg

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        url = self.endpoint(params)
        payload = self.build_payload(text, voice, params)
        method, form = self.request_options(params, text, voice)
        headers = self.auth_headers(params, text, voice)
        client = self._http()
        try:
            if method == "GET":
                resp = await client.get(url, params=payload, headers=headers or None)
            elif form:
                resp = await client.post(url, data=payload, headers=headers or None)
            else:
                resp = await client.post(url, json=payload, headers=headers or None)
        except TTSError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"自定义服务连接失败（{url}）：{exc}") from exc
        if resp.status_code >= 400:
            raise TTSError(self.http_error(resp.status_code, resp.text or "", url, method))
        return await fetch_audio(client, resp)
