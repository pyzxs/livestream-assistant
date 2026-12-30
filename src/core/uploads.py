# -*- coding: UTF-8 -*-
"""上传体的读取：先看 Content-Length，再边收边计数，超限立刻中断。

三个上传口（素材 / 视频 / 云端音色）以前都是 await request.body() 之后才判大小：
300MB 的素材会先完整进内存，再进一次 save_video 的 bytes，低配机直接卡死。
这里只做两件事：声明的长度超了立刻 413；真的边收边算，超了马上停。
"""
from __future__ import annotations

from fastapi import Request

from .errors import fail

MB = 1024 * 1024


def _too_big(label: str, size: float, limit: int) -> str:
    return "{}太大：{:.1f} MB，上限 {} MB".format(label, size / MB, max(1, limit // MB))


async def read_upload(request: Request, limit: int, label: str = "文件") -> bytes:
    """读完整上传体；超过 limit 抛 413（不再等整个文件下载完才拒绝）。"""
    # 单测里常用只实现 body() 的假 Request：这里对 headers/stream 都取 getattr，
    # 缺了就退回 body()，别让「更严格的读取」把既有用例弄红。
    headers = getattr(request, "headers", None) or {}
    try:
        declared = str(headers.get("content-length") or "").strip()
    except AttributeError:  # 假 headers 不是 mapping
        declared = ""
    if declared.isdigit() and int(declared) > limit:
        raise fail(_too_big(label, int(declared), limit), code=413)

    stream = getattr(request, "stream", None)
    if not callable(stream):
        body = await request.body()
        if len(body) > limit:
            raise fail(_too_big(label, len(body), limit), code=413)
        return body

    chunks: list[bytes] = []
    total = 0
    async for chunk in stream():
        total += len(chunk)
        if total > limit:
            raise fail(_too_big(label, total, limit), code=413)
        chunks.append(chunk)
    return b"".join(chunks)
