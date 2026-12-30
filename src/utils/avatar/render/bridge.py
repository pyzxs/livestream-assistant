# -*- coding: UTF-8 -*-
"""统一渲染外壳的客户端：Hallo3 / AniPortrait。

这两个引擎官方只有命令行 / 各自 Gradio，没有稳定的 HTTP 任务接口。所以这里对接的
不是引擎本身，而是一层兼容的渲染外壳（模型常驻、按 job 排队）：

    POST /v1/jobs              {engine, audio(绝对路径), image(绝对路径),
                                video?, prompt?}  → {"job_id": "..."}
    GET  /v1/jobs/{id}         {"status": "queued|running|done|failed",
                                "progress": 0-100, "error": "...", "path": "<mp4 绝对路径>"}
    GET  /v1/jobs/{id}/result  mp4 二进制
    GET  /v1/health            {"ok": true, "engine": ...}

外壳和客户端可能不在同一台机器（Hallo3 要 48G 显存，基本跑在 Linux 服务器上），
所以成片优先走 /result 下载；下载失败再退回 path（同机部署时它就是本机文件）。
"""
from __future__ import annotations

import asyncio
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.avatar.render.base import BaseRenderer, RenderError

# 临时目录名和 gradio.py 保持一致（都是给本机服务读的绝对路径）。
TEMP_DIR_NAME = "livestream_dh"
# 轮询间隔 1s；上限 30 分钟（扩散类引擎一条几分钟很正常）。
POLL_INTERVAL = 1.0
POLL_TIMEOUT = 1800.0
RESULT_TIMEOUT = 600.0
_LABELS = {"hallo3": "Hallo3", "aniportrait": "AniPortrait"}


def _text_of(service: Any, name: str, default: str = "") -> str:
    """service 可能是 pydantic 模型，也可能是手工构造的 dict。"""
    if isinstance(service, dict):
        value = service.get(name, default)
    else:
        value = getattr(service, name, default)
    return str(value or "").strip()


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:160] if text else exc.__class__.__name__


def _snippet(text: str, limit: int = 120) -> str:
    flat = " ".join((text or "").split())
    return flat[:limit]


def _write_temp(wav: bytes, filename: str) -> Path:
    folder = Path(tempfile.gettempdir()) / TEMP_DIR_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RenderError("建不了临时目录（%s）：%s" % (folder, _short(exc))) from exc
    suffix = Path(filename or "voice.wav").suffix or ".wav"
    target = folder / (uuid.uuid4().hex + suffix)
    try:
        target.write_bytes(wav)
    except OSError as exc:
        raise RenderError("写不了临时音频（%s）：%s" % (target, _short(exc))) from exc
    return target


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


class BridgeRenderer(BaseRenderer):
    """Hallo3 / AniPortrait 共用：提交 job、轮询、取成片。"""

    key = "hallo3"

    def __init__(self, cfg: Any, service: Any, key: str = "") -> None:
        super().__init__(cfg, service)
        name = str(key or "").strip().lower()
        self.key = name or "hallo3"
        self.engine = self.key
        self.label = _LABELS.get(self.engine, self.engine or "渲染外壳")

    # ── 配置（兼容 dict / pydantic） ──
    @property
    def base(self) -> str:
        return _text_of(self.service, "server_url").rstrip("/")

    def _field(self, name: str, default: str = "") -> str:
        return _text_of(self.service, name, default)

    @property
    def _dh(self) -> Any:
        return getattr(self.cfg, "digital_human", None)

    def _timeout(self, read: float | None = None) -> httpx.Timeout:
        total = float(read if read is not None else getattr(self._dh, "timeout", 5.0) or 5.0)
        return httpx.Timeout(max(1.0, total), connect=3.0)

    def _poll_timeout(self) -> float:
        """上限默认 30 分钟；record_timeout*10 更大时以它为准。

        record_timeout 出厂 90 秒（*10=900s），比 1800 还小，所以默认仍给 30 分钟，
        免得「预合成等待时间」这个给 LiveTalking 用的开关反而把扩散引擎掐短。
        """
        try:
            configured = float(getattr(self._dh, "record_timeout", 0) or 0) * 10.0
        except (TypeError, ValueError):
            configured = 0.0
        return max(POLL_TIMEOUT, configured)

    # ── 探测 ──
    async def probe(self) -> dict[str, Any]:
        if not self.base:
            return {"online": False,
                    "error": "还没填渲染外壳的地址（Hallo3 默认 8188、AniPortrait 默认 8189）"}
        try:
            async with httpx.AsyncClient(timeout=self._timeout(3.0)) as client:
                resp = await client.get(self.base + "/v1/health")
        except httpx.HTTPError as exc:
            return {"online": False,
                    "error": "连不上渲染外壳（%s）：%s。外壳没起或端口不对，"
                             "先确认渲染服务已启动" % (self.base, _short(exc))}
        if resp.status_code >= 400:
            return {"online": False,
                    "error": "渲染外壳有回应但状态码 %s %s"
                             % (resp.status_code, _snippet(resp.text))}
        try:
            body = resp.json()
        except ValueError:
            return {"online": False,
                    "error": "渲染外壳有回应但不是 JSON：确认地址填的是渲染外壳服务，"
                             "不是引擎自己的 Gradio 页面"}
        if not isinstance(body, dict) or not body.get("ok"):
            engine = body.get("engine") if isinstance(body, dict) else ""
            return {"online": False,
                    "error": "渲染外壳在跑，但引擎没就绪（%s）：等它把权重加载完再点检测"
                             % (engine or "没报引擎名")}
        return {"online": True, "error": ""}

    # ── 渲染 ──
    async def render(self, wav: bytes, filename: str = "voice.wav") -> bytes:
        if not self.base:
            raise RenderError("还没填渲染外壳的地址（Hallo3 默认 8188、AniPortrait 默认 8189）")
        image = self._require_image()
        if not wav:
            raise RenderError("要渲染的音频是空的：先确认这段播报真的生成了 wav")
        audio = _write_temp(wav, filename)
        try:
            payload: dict[str, Any] = {
                "engine": self.engine,
                "audio": str(audio.resolve()),
                "image": str(image.resolve()),
            }
            ref_video = self._field("ref_video")
            if ref_video:
                payload["video"] = str(Path(ref_video).resolve())
            prompt = self._field("prompt")
            if prompt:
                payload["prompt"] = prompt

            job = await self._post_job(payload)
            job_id = str(job.get("job_id") or "").strip() if isinstance(job, dict) else ""
            if not job_id:
                raise RenderError("提交 %s 渲染任务失败：外壳没回 job_id（%s）"
                                  % (self.label, _snippet(str(job))))
            logger.info("{} 已接单：job={}（{}）", self.label, job_id,
                        filename or "voice.wav")
            info = await self._wait(job_id)
            data = await self._result(job_id, info)
            logger.info("{} 出片完成：job={}（{} 字节）", self.label, job_id, len(data))
            return data
        finally:
            _unlink(audio)

    def _require_image(self) -> Path:
        message = ("还没填参考图：先在数字人管理里填一张正脸图（%s 需要一张图来定形象）"
                   % self.label)
        raw = self._field("ref_image")
        if not raw:
            raise RenderError(message)
        path = Path(raw)
        if not path.is_file():
            raise RenderError("%s（现在填的路径不存在：%s）" % (message, raw))
        return path

    async def _post_job(self, payload: dict[str, Any]) -> Any:
        try:
            async with httpx.AsyncClient(timeout=self._timeout(60.0)) as client:
                resp = await client.post(self.base + "/v1/jobs", json=payload)
        except httpx.HTTPError as exc:
            raise RenderError("提交 %s 渲染任务失败：%s（外壳没起或端口不对）"
                              % (self.label, _short(exc))) from exc
        if resp.status_code >= 400:
            raise RenderError("提交 %s 渲染任务失败：HTTP %s %s"
                              % (self.label, resp.status_code, _snippet(resp.text)))
        try:
            body = resp.json()
        except ValueError:
            raise RenderError("提交 %s 渲染任务失败：返回的不是 JSON（%s）"
                              % (self.label, _snippet(resp.text))) from None
        if not isinstance(body, dict):
            raise RenderError("提交 %s 渲染任务失败：返回格式不对" % self.label)
        return body

    async def _wait(self, job_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self._poll_timeout()
        while True:
            try:
                async with httpx.AsyncClient(timeout=self._timeout(30.0)) as client:
                    resp = await client.get(self.base + "/v1/jobs/" + job_id)
            except httpx.HTTPError as exc:
                raise RenderError("查询 %s 渲染进度失败：%s（外壳没起或端口不对）"
                                  % (self.label, _short(exc))) from exc
            if resp.status_code >= 400:
                raise RenderError("查询 %s 渲染进度失败：HTTP %s %s"
                                  % (self.label, resp.status_code, _snippet(resp.text)))
            try:
                info = resp.json()
            except ValueError:
                raise RenderError("查询 %s 渲染进度失败：返回的不是 JSON（%s）"
                                  % (self.label, _snippet(resp.text))) from None
            if not isinstance(info, dict):
                raise RenderError("查询 %s 渲染进度失败：返回格式不对" % self.label)
            status = str(info.get("status") or "").strip().lower()
            if status == "done":
                return info
            if status == "failed":
                reason = str(info.get("error") or "").strip() or "外壳没给原因，看它的控制台"
                raise RenderError("%s 渲染失败：%s" % (self.label, reason))
            if status not in ("queued", "running"):
                raise RenderError("%s 渲染失败：外壳回了看不懂的状态「%s」"
                                  % (self.label, status or "空"))
            logger.debug("{} 渲染中：{}%（job={}）", self.label, info.get("progress"), job_id)
            if time.monotonic() >= deadline:
                raise RenderError(
                    "%s 渲染超时：等了 %.0f 秒还没出片（job=%s）。"
                    "稍后再试；确认外壳还在跑、显存没爆"
                    % (self.label, self._poll_timeout(), job_id))
            await asyncio.sleep(POLL_INTERVAL)

    async def _result(self, job_id: str, info: dict[str, Any]) -> bytes:
        why = ""
        try:
            async with httpx.AsyncClient(timeout=self._timeout(RESULT_TIMEOUT)) as client:
                resp = await client.get(self.base + "/v1/jobs/%s/result" % job_id)
            if resp.status_code < 400 and resp.content:
                return resp.content
            why = "HTTP %s %s" % (resp.status_code, _snippet(resp.text))
        except httpx.HTTPError as exc:
            why = _short(exc)
        # 外壳和我们在同一台机器时，done 给的 path 就是本机文件，直接读更省事。
        local = Path(str(info.get("path") or "").strip())
        try:
            if local.is_file():
                data = local.read_bytes()
                if data:
                    return data
        except OSError:
            pass
        raise RenderError(
            "%s 渲染完了，但成片下载失败（%s）；外壳在另一台机器上时检查 "
            "/v1/jobs/{id}/result 是否可访问" % (self.label, why or "空响应"))


__all__ = ["BridgeRenderer"]
