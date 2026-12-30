# -*- coding: UTF-8 -*-
"""火山引擎（豆包）语音合成：HTTP 一次性接口，返回 base64 音频。"""
from __future__ import annotations

import base64
import uuid
from typing import Any

import httpx

from src.utils.tts.base import TTSEngine, TTSError

API_URL = "https://openspeech.bytedance.com/api/v1/tts"

# 豆包 2.0（uranus）常用音色
DOUBAO_VOICES: dict[str, str] = {
    "zh_female_vv_uranus_bigtts": "Vivi 2.0（女 · 通用）",
    "zh_female_xiaohe_uranus_bigtts": "小何 2.0（女 · 亲和）",
    "zh_male_m191_uranus_bigtts": "云舟 2.0（男 · 沉稳）",
    "zh_male_taocheng_uranus_bigtts": "小天 2.0（男 · 阳光）",
    "zh_female_shuangkuaisisi_uranus_bigtts": "爽快思思 2.0（女 · 爽利）",
    "zh_female_tianmeixiaoyuan_uranus_bigtts": "甜美小源 2.0（女 · 甜）",
    "zh_female_linjianvhai_uranus_bigtts": "邻家女孩 2.0（女 · 自然）",
    "zh_male_liufei_uranus_bigtts": "刘飞 2.0（男 · 带货）",
    "ICL_zh_female_lingdongxinxin_cs_tob": "灵动欣欣（客服）",
    "ICL_zh_female_tianmeixiaoyu_cs_tob": "甜美小雨（客服）",
}


class VolcEngineTTS(TTSEngine):
    name = "volcengine"
    label = "火山引擎（豆包）"

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        appid = params.get("appid") or ""
        token = params.get("access_token") or ""
        cluster = params.get("cluster") or "volcano_tts"
        if not appid or not token:
            raise TTSError("火山引擎 TTS 需要在配置里填写 appid 与 access_token")
        payload = {
            "app": {"appid": appid, "token": token, "cluster": cluster},
            "user": {"uid": "livestream-assistant"},
            "audio": {
                "voice_type": voice or "zh_female_vv_uranus_bigtts",
                "encoding": "mp3",
                "speed_ratio": float(params.get("speed_ratio") or 1.0),
                "volume_ratio": 1.0,
                "pitch_ratio": 1.0,
            },
            "request": {
                "reqid": str(uuid.uuid4()),
                "text": text,
                "text_type": "plain",
                "operation": "query",
            },
        }
        headers = {
            "Authorization": f"Bearer;{token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(API_URL, json=payload, headers=headers)
        if resp.status_code >= 400:
            raise TTSError(f"火山 TTS HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise TTSError(f"火山 TTS 返回非 JSON：{resp.text[:200]}") from exc
        if data.get("code") not in (3000, 0, None):
            raise TTSError(f"火山 TTS 错误 {data.get('code')}: {data.get('message')}")
        b64 = (data.get("data") or "")
        if not b64:
            raise TTSError("火山 TTS 未返回音频数据")
        return base64.b64decode(b64)
