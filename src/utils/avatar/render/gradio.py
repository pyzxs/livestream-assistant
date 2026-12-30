# -*- coding: UTF-8 -*-
"""三个「自带 Gradio 页面」的引擎：LatentSync / Sonic / EchoMimic V2。

三家的共同点：都是本机跑、同一个宿主，产物落在服务进程自己的目录里，所以我们
直接读本机文件而不下载（Gradio 的 FileData 里 path 就是服务端绝对路径）。

不同点（协议不兼容，必须各写一段）：
- LatentSync（gradio 5）：upload → POST /gradio_api/call/process_video 拿 event_id
  → GET 同一路径 + event_id 的 SSE，等 event: complete 后的 data。
- Sonic（gradio 3.50）：POST /api/predict/，图片走 base64 data-URI，音频给本机路径，
  响应 data[0].video.name。
- EchoMimic V2（gradio 5.6）：POST /gradio_api/run/generate 同步阻塞，14 个入参顺序固定；
  它每次都重新加载权重（几分钟），所以用模块级锁串行，绝不并发。

文件参数为什么要 upload：gradio 5 只认「服务进程 cwd 或系统临时目录下」的路径，
用户的参考图可能在 D 盘任意位置；先上传换服务端路径最稳，失败了再退回 FileData
直传（错误信息里会说明）。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from src.utils.avatar.render.base import BaseRenderer, RenderError

# 临时音频目录：放在系统临时目录下，EchoMimic 的 FileData 直传才认。
TEMP_DIR_NAME = "livestream_dh"
# 出片可能几十秒到几分钟：上传 5 分钟、SSE 读 10 分钟、同步出片 30 分钟。
UPLOAD_TIMEOUT = 300.0
CALL_TIMEOUT = 60.0
SSE_TIMEOUT = 600.0
SONIC_TIMEOUT = 900.0
ECHOMIMIC_RUN_TIMEOUT = 1800.0
# EchoMimic 姿态目录（相对服务进程 cwd，官方仓库自带）。换姿势改这里。
ECHOMIMIC_POSE_DIR = "assets/halfbody_demo/pose/01"

# 三个引擎各自一把锁：EchoMimic 每次请求都重载权重，并发只会把显存和队列一起打爆；
# 另外两家也一样（同机 GPU），串行反而更快，所以都串起来。模块级 = 进程内共享。
_LATENTSYNC_LOCK = asyncio.Lock()
_SONIC_LOCK = asyncio.Lock()
_ECHOMIMIC_LOCK = asyncio.Lock()

_MIME = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
}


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


def _mime_for(path: Path) -> str:
    return _MIME.get(path.suffix.lower(), "application/octet-stream")


def _image_mime(path: Path) -> str:
    # 没见过的后缀按 png 处理（Sonic 只要求浏览器/服务端能认出 data-URI 的 MIME）
    return _MIME.get(path.suffix.lower(), "image/png")


def _write_temp(wav: bytes, filename: str) -> Path:
    """wav 落到系统临时目录的 livestream_dh/ 下：EchoMimic 的 FileData 只认这里或服务 cwd。"""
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
    """用完就删（删不掉也别影响出片：Windows 上文件可能还被别的进程占着）。"""
    try:
        path.unlink()
    except OSError:
        pass


def _file_data(path: str) -> dict[str, Any]:
    """gradio 5 的 FileData：路径 + 类型标记（少了 meta 会被当成纯字符串）。"""
    return {"path": path, "meta": {"_type": "gradio.FileData"}}


def _candidates(value: Any, depth: int = 0) -> list[str]:
    """把输出摊平成「候选落点」：本机路径优先，url 在后。

    gradio 5 的 Video 输出形态随版本变：{"video": {"path": ..., "url": ...}} /
    {"path": ...} / "<绝对路径>" / [ ... ] 都要认。
    """
    if depth > 6:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(_candidates(item, depth + 1))
        return out
    if isinstance(value, dict):
        out = []
        for key in ("path", "name", "video", "data", "file", "url", "value"):
            if key in value:
                out.extend(_candidates(value[key], depth + 1))
        return out
    return []


def _sse_message(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("error", "message", "detail", "msg"):
            text = str(value.get(key) or "").strip()
            if text:
                return _snippet(text)
        return _snippet(json.dumps(value, ensure_ascii=False))
    return _snippet(str(value))


class _GradioBase(BaseRenderer):
    """Gradio 引擎的公共部分：httpx 超时、上传、SSE、读成片、探测。"""

    label = "Gradio 引擎"
    port_hint = "起服务后把地址改成实际端口"
    probe_paths: tuple[str, ...] = ("/gradio_api/info", "/")
    lock: asyncio.Lock

    # ── 配置（兼容 dict / pydantic） ──
    @property
    def base(self) -> str:
        return _text_of(self.service, "server_url").rstrip("/")

    def _field(self, name: str, default: str = "") -> str:
        return _text_of(self.service, name, default)

    def _require_file(self, field: str, message: str) -> Path:
        raw = self._field(field)
        if not raw:
            raise RenderError(message)
        path = Path(raw)
        if not path.is_file():
            raise RenderError("%s（现在填的路径不存在：%s）" % (message, raw))
        return path

    def _timeout(self, read: float | None = None) -> httpx.Timeout:
        total = float(read if read is not None else getattr(
            getattr(self.cfg, "digital_human", None), "timeout", 5.0) or 5.0)
        return httpx.Timeout(max(1.0, total), connect=3.0)

    # ── HTTP 小工具 ──
    async def _post_json(self, url: str, payload: Any, *, action: str,
                         timeout: float = CALL_TIMEOUT) -> Any:
        try:
            async with httpx.AsyncClient(timeout=self._timeout(timeout)) as client:
                resp = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise RenderError("%s失败：%s（%s 服务没起或端口不对）"
                              % (action, _short(exc), self.label)) from exc
        if resp.status_code >= 400:
            raise RenderError("%s失败：HTTP %s %s"
                              % (action, resp.status_code, _snippet(resp.text)))
        try:
            body = resp.json()
        except ValueError:
            raise RenderError("%s失败：返回的不是 JSON（%s）"
                              % (action, _snippet(resp.text))) from None
        if isinstance(body, dict) and body.get("error"):
            raise RenderError("%s失败：%s" % (action, _snippet(str(body.get("error")))))
        return body

    async def _upload(self, paths: Sequence[Path]) -> list[str]:
        """POST /gradio_api/upload（multipart 字段名 files，可多个）→ 服务端路径数组。"""
        upload_url = self.base + "/gradio_api/upload"
        with contextlib.ExitStack() as stack:
            files = []
            for path in paths:
                try:
                    handle = stack.enter_context(open(path, "rb"))
                except OSError as exc:
                    raise RenderError("读不了要上传的文件（%s）：%s"
                                      % (path, _short(exc))) from exc
                files.append(("files", (path.name, handle, _mime_for(path))))
            try:
                async with httpx.AsyncClient(timeout=self._timeout(UPLOAD_TIMEOUT)) as client:
                    resp = await client.post(upload_url, files=files)
            except httpx.HTTPError as exc:
                raise RenderError("上传素材到 %s 失败：%s（服务没起或端口不对）"
                                  % (self.label, _short(exc))) from exc
        if resp.status_code >= 400:
            raise RenderError("上传素材到 %s 失败：HTTP %s %s"
                              % (self.label, resp.status_code, _snippet(resp.text)))
        try:
            body = resp.json()
        except ValueError:
            raise RenderError("上传素材到 %s 失败：返回的不是 JSON（%s）"
                              % (self.label, _snippet(resp.text))) from None
        server_paths = [str(item).strip() for item in body] if isinstance(body, list) else []
        server_paths = [item for item in server_paths if item]
        if len(server_paths) != len(paths):
            raise RenderError("上传素材到 %s 失败：它回了 %d 个路径，应该有 %d 个"
                              % (self.label, len(server_paths), len(paths)))
        return server_paths

    async def _stream_result(self, url: str, action: str) -> Any:
        """读 gradio 的 SSE（call 的 GET 会挂住几十秒到几分钟）。"""
        try:
            async with httpx.AsyncClient(timeout=self._timeout(SSE_TIMEOUT)) as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", "replace")
                        raise RenderError("%s失败：HTTP %s %s"
                                          % (action, resp.status_code, _snippet(body)))
                    current = ""
                    buffer: list[str] = []
                    plain: list[str] = []
                    async for raw in resp.aiter_lines():
                        line = raw.strip()
                        if not line:
                            continue
                        if line.startswith("event:"):
                            current = line.split(":", 1)[1].strip()
                            buffer = []
                            continue
                        if line.startswith("data:"):
                            buffer.append(line[5:].strip())
                            if current in ("complete", "error"):
                                text = "\n".join(buffer)
                                try:
                                    value = json.loads(text)
                                except ValueError:
                                    # data 可能是多行 JSON，等下一行拼完整
                                    continue
                                if current == "error":
                                    raise RenderError("%s失败：%s"
                                                      % (action, _sse_message(value)))
                                return value
                            continue
                        plain.append(line)
                    if plain:
                        # 少数版本直接回一整段 JSON（不走 SSE），兜一下
                        try:
                            return json.loads("\n".join(plain))
                        except ValueError:
                            pass
        except httpx.HTTPError as exc:
            raise RenderError("%s失败：%s（连接断了或超时，服务可能还在跑，去它控制台看）"
                              % (action, _short(exc))) from exc
        raise RenderError("%s失败：没收到完成事件（连接被对端关了）。去服务控制台看它的报错"
                          % action)

    async def _download(self, url: str, engine: str) -> bytes:
        if url.startswith("/"):
            url = self.base + url
        try:
            async with httpx.AsyncClient(timeout=self._timeout(SSE_TIMEOUT)) as client:
                resp = await client.get(url)
        except httpx.HTTPError as exc:
            raise RenderError("下载 %s 的成片失败：%s" % (engine, _short(exc))) from exc
        if resp.status_code >= 400:
            raise RenderError("下载 %s 的成片失败：HTTP %s %s"
                              % (engine, resp.status_code, _snippet(resp.text)))
        if not resp.content:
            raise RenderError("下载 %s 的成片失败：返回了空文件" % engine)
        return resp.content

    async def _read_output(self, payload: Any, engine: str) -> bytes:
        """按候选顺序：本机绝对路径直接读（同机最快），读不到再用 url 下载。"""
        urls: list[str] = []
        for item in _candidates(payload):
            if item.startswith("data:"):
                continue
            if item.startswith(("http://", "https://")):
                urls.append(item)
                continue
            if item.startswith("/gradio_api/file=") or item.startswith("/file="):
                urls.append(self.base + item)
                continue
            path = Path(item)
            try:
                if path.is_file():
                    data = path.read_bytes()
                    if data:
                        return data
                    logger.warning("{} 给的成片是空文件：{}", engine, path)
            except OSError as exc:
                logger.warning("读 {} 的成片失败（{}）：{}", engine, path, exc)
        for url in urls:
            return await self._download(url, engine)
        raise RenderError(
            "%s 结束了，但没拿到本机成片（路径可能是相对服务 cwd 的，或者被下一次请求清掉了）："
            "再点一次「测试」；一直这样的话去它控制台看输出路径" % engine)

    # ── 探测 ──
    async def probe(self) -> dict[str, Any]:
        if not self.base:
            return {"online": False,
                    "error": "还没填 %s 的服务地址：%s" % (self.label, self.port_hint)}
        last = ""
        for path in self.probe_paths:
            try:
                async with httpx.AsyncClient(timeout=self._timeout(2.0)) as client:
                    resp = await client.get(self.base + path)
            except httpx.HTTPError as exc:
                last = _short(exc)
                continue
            if resp.status_code < 400:
                return {"online": True, "error": ""}
            last = "HTTP %s" % resp.status_code
        return {"online": False,
                "error": "%s 没起或端口不对（%s）：%s。最后错误：%s"
                         % (self.label, self.base, self.port_hint, last or "没有响应")}


class LatentSyncRenderer(_GradioBase):
    """LatentSync：口播底片视频 + 音频 → 只改嘴型的 mp4。"""

    key = "latentsync"
    label = "LatentSync"
    api_name = "process_video"
    port_hint = "它默认跑在 7860（python gradio_app.py），起服务后把地址改成实际端口"
    probe_paths = ("/gradio_api/info", "/")
    lock = _LATENTSYNC_LOCK
    # 和它 gradio_app.py 的默认值一致（画面不动，这些参数通常不用改）
    guidance_scale = 1.5
    inference_steps = 20
    seed = 1247

    async def render(self, wav: bytes, filename: str = "voice.wav") -> bytes:
        video = self._require_file(
            "ref_video",
            "还没填口播底片视频：先在数字人管理里填一个有人脸的 mp4"
            "（LatentSync 只改嘴型，不会生成画面）")
        if not wav:
            raise RenderError("要渲染的音频是空的：先确认这段播报真的生成了 wav")
        audio = _write_temp(wav, filename)
        try:
            async with self.lock:
                uploaded = await self._upload([video, audio])
                event = await self._post_json(
                    self.base + "/gradio_api/call/" + self.api_name,
                    {"data": [uploaded[0], uploaded[1], float(self.guidance_scale),
                              int(self.inference_steps), int(self.seed)]},
                    action="提交 LatentSync 任务",
                )
                event_id = str(event.get("event_id") or "").strip() \
                    if isinstance(event, dict) else ""
                if not event_id:
                    raise RenderError("提交 LatentSync 任务失败：没回 event_id（%s）"
                                      % _snippet(str(event)))
                payload = await self._stream_result(
                    "%s/gradio_api/call/%s/%s" % (self.base, self.api_name, event_id),
                    "等待 LatentSync 出片",
                )
                return await self._read_output(payload, self.label)
        finally:
            _unlink(audio)


class SonicRenderer(_GradioBase):
    """Sonic：一张正脸图 + 音频 → 口播视频（gradio 3.50）。"""

    key = "sonic"
    label = "Sonic"
    port_hint = "Sonic 默认端口 8081（配置里的 7861 只是占位），起服务后在这里改成实际端口"
    probe_paths = ("/info", "/")
    lock = _SONIC_LOCK
    dynamic_scale = 1.0

    async def render(self, wav: bytes, filename: str = "voice.wav") -> bytes:
        image = self._require_file(
            "ref_image",
            "还没填参考图：先在数字人管理里填一张正脸图（Sonic 用一张图 + 音频出片）")
        if not wav:
            raise RenderError("要渲染的音频是空的：先确认这段播报真的生成了 wav")
        audio = _write_temp(wav, filename)
        try:
            async with self.lock:
                body = await self._post_json(
                    self.base + "/api/predict/",
                    {
                        # gradio 3 的 Image 输入要 data-URI（不是文件路径）
                        "data": [
                            _data_uri(image),
                            {"name": str(audio.resolve()), "data": None, "is_file": True},
                            float(self.dynamic_scale),
                        ],
                        "fn_index": 0,
                        "session_hash": "livestream",
                    },
                    action="提交 Sonic 任务",
                    timeout=SONIC_TIMEOUT,
                )
                return await self._read_output(body, self.label)
        finally:
            _unlink(audio)


class EchoMimicRenderer(_GradioBase):
    """EchoMimic V2：参考图 + 音频 + 姿态目录 → 半身口播视频（gradio 5.6）。"""

    key = "echomimic_v2"
    label = "EchoMimic V2"
    api_name = "generate"
    port_hint = "它默认跑在 7860（python app.py），配置里默认填了 7862，按实际端口改"
    probe_paths = ("/gradio_api/info", "/")
    lock = _ECHOMIMIC_LOCK

    async def render(self, wav: bytes, filename: str = "voice.wav") -> bytes:
        image = self._require_file(
            "ref_image",
            "还没填参考图：先在数字人管理里填一张半身人像（EchoMimic V2 用一张图 + 音频出片）")
        if not wav:
            raise RenderError("要渲染的音频是空的：先确认这段播报真的生成了 wav")
        audio = _write_temp(wav, filename)
        try:
            async with self.lock:
                upload_error = ""
                uploaded: list[str] | None = None
                try:
                    uploaded = await self._upload([image, audio])
                except RenderError as exc:
                    # gradio 5 的 FileData 只认服务 cwd / 系统临时目录；用户图片可能在别的盘，
                    # 上传失败就退回直传，把真实失败原因留到出片报错里一起说。
                    upload_error = str(exc)
                    logger.warning("EchoMimic 上传素材失败，退回本机路径直传：{}", exc)
                if uploaded:
                    image_arg = _file_data(uploaded[0])
                    audio_arg = _file_data(uploaded[1])
                else:
                    image_arg = _file_data(str(image.resolve()))
                    audio_arg = _file_data(str(audio.resolve()))
                payload = {
                    # 顺序固定（EchoMimic app.py 的 generate 签名）：
                    # 图片、音频、姿态目录、宽、高、长度、步数、采样率、cfg、fps、
                    # context_frames、context_overlap、int8 量化、seed。
                    "data": [
                        image_arg, audio_arg, ECHOMIMIC_POSE_DIR,
                        768, 768, 120, 30, 16000, 2.5, 24, 12, 3, False, -1,
                    ]
                }
                try:
                    body = await self._post_json(
                        self.base + "/gradio_api/run/" + self.api_name,
                        payload,
                        action="EchoMimic V2 出片",
                        timeout=ECHOMIMIC_RUN_TIMEOUT,
                    )
                except RenderError as exc:
                    if upload_error:
                        raise RenderError(
                            "%s（另：素材上传也失败了：%s。现在传的是本机路径，gradio 只认"
                            "服务 cwd 或系统临时目录下的文件，把参考图放进这两个地方再试）"
                            % (exc, upload_error)) from exc
                    raise
                return await self._read_output(body, self.label)
        finally:
            _unlink(audio)


def _data_uri(path: Path) -> str:
    mime = _image_mime(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RenderError("读不到参考图（%s）：%s" % (path, _short(exc))) from exc
    if not raw:
        raise RenderError("参考图是空文件：%s" % path)
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


def gradio_renderer(cfg: Any, service: Any, key: str = "") -> BaseRenderer:
    """按 key 造对应的 Gradio 渲染器（base.renderer_for 延迟导入的就是它）。"""
    name = str(key or "").strip().lower()
    if name == "latentsync":
        return LatentSyncRenderer(cfg, service)
    if name == "sonic":
        return SonicRenderer(cfg, service)
    if name == "echomimic_v2":
        return EchoMimicRenderer(cfg, service)
    raise RenderError("「%s」不是 Gradio 型离线渲染引擎（只认 latentsync / sonic / echomimic_v2）"
                      % (name or "未知"))


__all__ = [
    "EchoMimicRenderer",
    "LatentSyncRenderer",
    "SonicRenderer",
    "gradio_renderer",
]
