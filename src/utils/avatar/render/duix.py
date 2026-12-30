# -*- coding: UTF-8 -*-
"""Duix.Avatar（本机 docker，8383）的离线渲染适配器。

Duix 的 gen-video 是 docker 容器，它只能看见自己挂载的 /code/data（compose 里
d:/duix_avatar_data/face2face → /code/data）。所以这里不能像 Gradio 那样把文件
POST 上去，只能「宿主写文件、容器内路径提交」：

    wav  →  <data_dir>/temp/<uuid>.wav     容器里是 /code/data/temp/<uuid>.wav
    mp4  ←  容器把结果写回 <data_dir>，我们直接读文件，不用下载

接口照 Duix 自己客户端（Duix-Avatar-main/src/main/api/f2f.js）抄：
    POST /easy/submit       {audio_url, video_url, code(uuid), chaofen:0,
                             watermark_switch:0, pn:1}
    GET  /easy/query?code=  data.status 1 合成中 / 2 成功 / 3 失败
                            code 9999 / 10002 / 10003 也表示失败（任务过期等）

轮询用 1 秒一次、最多 5 分钟；渲染本身可能要几十秒到几分钟，不能沿用
cfg.digital_human.timeout（那是给「探测」用的 5 秒）。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.avatar.render.base import BaseRenderer, RenderError

# compose 固定把宿主 data_dir 挂到这里；submit 只认容器内的路径。
CONTAINER_DATA = "/code/data"
# 轮询间隔 / 轮询上限（秒）。上限是默认值，record_timeout 配得更大时以它为准。
POLL_INTERVAL = 1.0
POLL_TIMEOUT = 300.0
# 和 config/settings.py 里 duix_avatar 的出厂默认保持一致。
DEFAULT_DATA_DIR = r"D:\duix_avatar_data\face2face"
# 这些提示说明容器没找到我们给的路径：先传了容器绝对路径，被拒后要退回裸文件名。
_MISSING_HINTS = (
    "不存在", "找不到", "未找到", "无法找到",
    "not found", "no such", "not exist", "does not exist", "cannot find", "no file",
)


def _text_of(service: Any, name: str, default: str = "") -> str:
    """service 可能是 pydantic 模型，也可能是手工构造的 dict（测试里就这么干）。"""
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


def _code_of(body: Any) -> int | None:
    try:
        return int(body.get("code"))  # type: ignore[union-attr]
    except (TypeError, ValueError, AttributeError):
        return None


class DuixRenderer(BaseRenderer):
    """Duix.Avatar 的渲染器：提交、轮询、从宿主共享目录读成片。"""

    key = "duix_avatar"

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
        """轮询上限：默认 300 秒；record_timeout（预合成最长等多久）配得更大时以它为准。

        不直接用 record_timeout 的原因：它出厂是 90 秒，比 Duix 长句实际耗时还短，
        直接套会把本来能出片的任务掐掉。配得比 300 大说明主播愿意等，这时才放宽。
        """
        try:
            configured = float(getattr(self._dh, "record_timeout", 0) or 0)
        except (TypeError, ValueError):
            configured = 0.0
        return max(POLL_TIMEOUT, configured)

    def _data_dir(self) -> Path:
        return Path(self._field("data_dir") or DEFAULT_DATA_DIR).expanduser()

    # ── 探测 ──
    async def probe(self) -> dict[str, Any]:
        """能拿到任何 JSON 响应就算在线（Duix 对未知 code 也会回 JSON）。"""
        if not self.base:
            return {"online": False,
                    "error": "还没填 Duix.Avatar 的服务地址（默认 http://127.0.0.1:8383）"}
        try:
            async with httpx.AsyncClient(timeout=self._timeout(2.0)) as client:
                resp = await client.get(self.base + "/easy/query", params={"code": "probe"})
        except httpx.HTTPError as exc:
            return {"online": False,
                    "error": "连不上 Duix（%s）：8383 没起或端口不对（%s）。"
                             "在 Duix-Avatar-main/deploy 里 docker compose up -d 起一下"
                             "（只起 gen-video 也够）。" % (self.base, _short(exc))}
        try:
            resp.json()
        except ValueError:
            return {"online": False,
                    "error": "Duix 的 8383 有回应，但返回的不是 JSON（%s）：确认地址没填成别的服务"
                             % _snippet(resp.text)}
        return {"online": True, "error": ""}

    # ── 渲染 ──
    async def render(self, wav: bytes, filename: str = "voice.wav") -> bytes:
        if not self.base:
            raise RenderError("还没填 Duix.Avatar 的服务地址（默认 http://127.0.0.1:8383）")
        if not wav:
            raise RenderError("要渲染的音频是空的：先确认这段播报真的生成了 wav")
        data_dir = self._data_dir()
        # 先校验模特视频：没填的话直接在配置上就得说清楚，别等建目录/提交才报「拒绝访问」
        video_rel = self._model_video_rel(data_dir)
        temp_dir = data_dir / "temp"
        try:
            temp_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RenderError(
                "建不了 Duix 的数据目录（%s）：%s。把配置里的「数据目录」改成 compose "
                "挂载的那个目录（默认 D:\\duix_avatar_data\\face2face）"
                % (temp_dir, _short(exc))) from exc

        code = str(uuid.uuid4())
        host_audio = temp_dir / (code + ".wav")
        try:
            host_audio.write_bytes(wav)
        except OSError as exc:
            raise RenderError("写不进 Duix 的 temp 目录（%s）：%s" % (temp_dir, _short(exc))) from exc
        # 故意不删这个 wav：容器可能还在读它，留着也方便主播自己排查（Duix 客户端同样不删）。

        await self._submit(
            code,
            audio_url=CONTAINER_DATA + "/temp/" + code + ".wav",
            video_url=CONTAINER_DATA + "/" + video_rel,
            fallback_audio="temp/" + code + ".wav",
            fallback_video=video_rel,
        )
        logger.info("Duix 已接单：{}（{}）", code, filename or "voice.wav")

        result = await self._wait(code)
        data = self._read_result(data_dir, result)
        logger.info("Duix 出片完成：{}（{} 字节）", result, len(data))
        return data

    def _model_video_rel(self, data_dir: Path) -> str:
        """把用户填的 ref_video 换算成「相对 data_dir 的路径」（提交用容器前缀拼）。

        用户两种填法都要认：绝对路径（在 data_dir 下）和文件名（默认放在 data_dir\\temp）。
        """
        raw = self._field("ref_video")
        if not raw:
            raise RenderError(
                "还没填模特视频：先在数字人管理里填一个口播底片视频"
                "（放进 Duix 数据目录的 temp 子目录，填文件名或绝对路径都行）")
        path = Path(raw)
        if path.is_absolute():
            try:
                rel = path.resolve().relative_to(data_dir.resolve())
            except (ValueError, OSError):
                raise RenderError(
                    "模特视频不在 Duix 的数据目录里（%s）：把视频复制进它的 temp 子目录，"
                    "再在这里填文件名（只填名字最省事）" % data_dir) from None
        else:
            text = raw.replace("\\", "/").strip("/")
            parts = [part for part in text.split("/") if part and part != "."]
            if ".." in parts:
                raise RenderError("模特视频路径不能带「..」：填文件名，或 data_dir 下的相对路径")
            if len(parts) == 1:
                parts = ["temp", parts[0]]
            rel = Path(*parts)
        host_path = data_dir / rel
        if not host_path.is_file():
            raise RenderError(
                "模特视频不存在：%s（应该放进 %s，然后在配置里填文件名）"
                % (host_path, data_dir / "temp"))
        return rel.as_posix()

    @staticmethod
    def _payload(code: str, audio_url: str, video_url: str) -> dict[str, Any]:
        return {
            "audio_url": audio_url,
            "video_url": video_url,
            "code": code,
            "chaofen": 0,
            "watermark_switch": 0,
            "pn": 1,
        }

    async def _submit(self, code: str, *, audio_url: str, video_url: str,
                      fallback_audio: str, fallback_video: str) -> None:
        body = await self._submit_once(self._payload(code, audio_url, video_url))
        if self._looks_missing(body):
            # 为什么会有这一步：Duix 自己客户端传的是裸文件名（相对 /code/data/temp），
            # 而调研里也提到容器绝对路径「两种都可能被接受」。先按绝对路径传，被拒
            # （400 / 文件不存在）再退回裸文件名重试一次——只重试一次，避免死循环。
            logger.warning("Duix 不认容器路径（{}），退回裸文件名重试一次：{}",
                           body.get("msg") or body.get("_status"), fallback_audio)
            body = await self._submit_once(self._payload(code, fallback_audio, fallback_video))
        self._check_submit(body)

    async def _submit_once(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout(60.0)) as client:
                resp = await client.post(self.base + "/easy/submit", json=payload)
        except httpx.HTTPError as exc:
            raise RenderError("提交 Duix 合成任务失败：%s（8383 在跑吗？）" % _short(exc)) from exc
        if resp.status_code >= 400:
            return {"code": resp.status_code, "msg": _snippet(resp.text),
                    "_status": resp.status_code}
        try:
            body = resp.json()
        except ValueError:
            raise RenderError("提交 Duix 合成任务失败：返回的不是 JSON（%s）"
                              % _snippet(resp.text)) from None
        if not isinstance(body, dict):
            raise RenderError("提交 Duix 合成任务失败：返回格式不对")
        return body

    @staticmethod
    def _looks_missing(body: dict[str, Any]) -> bool:
        if body.get("_status") in (400, 404):
            return True
        msg = str(body.get("msg") or "").lower()
        return any(hint in msg for hint in _MISSING_HINTS)

    @staticmethod
    def _check_submit(body: dict[str, Any]) -> None:
        http_status = body.get("_status")
        if http_status:
            raise RenderError("提交 Duix 合成任务失败：HTTP %s %s"
                              % (http_status, body.get("msg") or ""))
        if _code_of(body) != 10000:
            msg = str(body.get("msg") or "").strip() or "code %s" % body.get("code")
            raise RenderError("提交 Duix 合成任务失败：%s" % msg)

    async def _wait(self, code: str) -> str:
        deadline = time.monotonic() + self._poll_timeout()
        while True:
            data = await self._query(code)
            try:
                status = int(data.get("status"))
            except (TypeError, ValueError):
                status = 0
            if status == 2:
                return str(data.get("result") or "").strip()
            if status == 3:
                raise RenderError("Duix 合成失败：%s"
                                  % (str(data.get("msg") or "").strip() or "它没给原因，看它的控制台"))
            if status == 1:
                logger.debug("Duix 合成中：{}%（{}）", data.get("progress"), code)
            else:
                raise RenderError("Duix 查询进度失败：返回了看不懂的状态 %r" % data.get("status"))
            if time.monotonic() >= deadline:
                raise RenderError(
                    "Duix 合成超时：等了 %.0f 秒还没出片（任务 %s）。"
                    "稍后再试；句子太长时可以把「预合成等待时间」调大（record_timeout）"
                    % (self._poll_timeout(), code))
            await asyncio.sleep(POLL_INTERVAL)

    async def _query(self, code: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout(30.0)) as client:
                resp = await client.get(self.base + "/easy/query", params={"code": code})
        except httpx.HTTPError as exc:
            raise RenderError("查询 Duix 合成进度失败：%s（8383 在跑吗？）" % _short(exc)) from exc
        if resp.status_code >= 400:
            raise RenderError("查询 Duix 合成进度失败：HTTP %s %s"
                              % (resp.status_code, _snippet(resp.text)))
        try:
            body = resp.json()
        except ValueError:
            raise RenderError("查询 Duix 合成进度失败：返回的不是 JSON（%s）"
                              % _snippet(resp.text)) from None
        if not isinstance(body, dict):
            raise RenderError("查询 Duix 合成进度失败：返回格式不对")
        code_value = _code_of(body)
        if code_value in (9999, 10002, 10003):
            msg = str(body.get("msg") or "").strip() or "任务不存在或已过期（code %s）" % code_value
            raise RenderError("Duix 合成失败：%s" % msg)
        if code_value != 10000:
            msg = str(body.get("msg") or "").strip() or "code %s" % body.get("code")
            raise RenderError("查询 Duix 合成进度失败：%s" % msg)
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _read_result(data_dir: Path, result: str) -> bytes:
        """result 是相对路径，可能带 temp/ 前缀也可能不带，两个位置都试。"""
        rel_text = (result or "").strip().replace("\\", "/")
        if not rel_text:
            raise RenderError("Duix 说合成成功了，但没给成片路径（data.result 是空的）")
        if rel_text.startswith(CONTAINER_DATA + "/"):
            rel_text = rel_text[len(CONTAINER_DATA) + 1:]
        rel = Path(rel_text.lstrip("/"))
        candidates = [data_dir / rel, data_dir / "temp" / rel]
        tried: list[str] = []
        for candidate in candidates:
            key = str(candidate)
            if key in tried:
                continue
            tried.append(key)
            try:
                if candidate.is_file():
                    data = candidate.read_bytes()
                    if data:
                        return data
            except OSError:
                continue
        raise RenderError(
            "Duix 合成完成了，但本机读不到成片（%s）。确认配置里的「数据目录」就是 compose "
            "挂载的那个目录（默认 D:\\duix_avatar_data\\face2face）" % " / ".join(tried))


__all__ = ["DuixRenderer"]
