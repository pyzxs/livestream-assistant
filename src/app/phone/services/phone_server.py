# -*- coding: UTF-8 -*-
"""手机摄像头那个**独立**的 https 小服务（0.0.0.0:<phone_port>）。

它只做三件事，别的什么都不碰：
    GET  /phone?t=<令牌>          手机页（拿不到摄像头就显示可读原因）
    GET  /phone-static/<文件>     手机页的 js / css（带 mtime 版本号）
    WS   /phone/ws?t=<令牌>       手机把 JPEG 帧 + 状态 JSON 推上来

为什么不挂在主服务上：
1. 主服务故意只绑 127.0.0.1（本机接口没有请求级鉴权，绑到局域网等于把整份管理界面
   交给同网段所有人，见 src/main.py 的警告）；
2. 手机浏览器取摄像头必须走 https（安全上下文），主服务是 http；
3. 这里只暴露一个带令牌的页面 + 一个上行口，泄露面最小。令牌每次运行随机生成，
   页面与 WebSocket 都校验，猜不出来。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response

from src.app.phone.const import PHONE_PAGE_PATH, PHONE_STATIC_PREFIX, PHONE_WS_PATH

PAGE_DIR = Path(__file__).resolve().parent.parent / "page"
INDEX_FILE = PAGE_DIR / "phone.html"
CSS_FILE = PAGE_DIR / "phone.css"
JS_FILE = PAGE_DIR / "phone.js"

NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}

MISSING_HINT = (
    "手机页源码缺失：" + str(PAGE_DIR)
    + "（应有 phone.html / phone.css / phone.js）。源码运行请确认 src/app/phone/page/ 完整；"
    "打包版请在 build.py 里带上 --add-data src/app/phone/page。"
)

DENY_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>链接已失效</title></head>
<body style="margin:0;background:#14161a;color:#e8eaed;font:15px/1.7 system-ui,-apple-system,'Microsoft YaHei',sans-serif">
<div style="max-width:520px;margin:64px auto;padding:0 22px">
  <h2 style="font-size:18px">这个二维码已经失效了</h2>
  <p>手机摄像头的连接地址每次启动客户端都会换一个。请在电脑上重新打开：
  「直播间 → 添加素材 → 手机摄像头」，用手机扫新出来的二维码。</p>
  <p style="color:#9aa0a6;font-size:13px">如果二维码是刚生成的就打不开，检查手机和电脑是不是同一个 WiFi。</p>
</div></body></html>"""


def _stamp(path: Path) -> str:
    try:
        return format(path.stat().st_mtime_ns, "x")
    except OSError:
        return "0"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def page_html() -> str:
    """手机页：每次请求现读盘，改完刷新即生效（和 /wall 一个套路）。"""
    page = _read(INDEX_FILE)
    if not page:
        raise RuntimeError(MISSING_HINT)
    return page.replace("{{CSS_V}}", _stamp(CSS_FILE)).replace("{{JS_V}}", _stamp(JS_FILE))


def _static(name: str, media_type: str) -> Response:
    path = PAGE_DIR / name
    if not path.exists():
        return PlainTextResponse("缺少 " + name, status_code=404)
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache"})


def build_phone_app(cam: Any) -> FastAPI:
    """手机端专用 ASGI 应用（不带 lifespan，状态都在 PhoneCam 里）。"""
    app = FastAPI(title="livestream-phone-cam", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/")
    async def root() -> PlainTextResponse:
        return PlainTextResponse(
            "这是「直播助手」的手机摄像头连接入口。请用电脑上的二维码扫码打开。",
            headers=NO_STORE,
        )

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.get(PHONE_PAGE_PATH, response_class=HTMLResponse)
    async def phone_page(request: Request) -> HTMLResponse:
        if not cam.check_token(request.query_params.get("t")):
            return HTMLResponse(DENY_HTML, status_code=403, headers=NO_STORE)
        try:
            return HTMLResponse(page_html(), headers=NO_STORE)
        except RuntimeError as exc:  # pragma: no cover - 源码缺文件
            return HTMLResponse("<pre>" + str(exc) + "</pre>", status_code=500, headers=NO_STORE)

    @app.get(PHONE_STATIC_PREFIX + "/{name}")
    async def phone_static(name: str) -> Response:
        if name == "phone.js":
            return _static("phone.js", "text/javascript; charset=utf-8")
        if name == "phone.css":
            return _static("phone.css", "text/css; charset=utf-8")
        return PlainTextResponse("404", status_code=404)

    @app.websocket(PHONE_WS_PATH)
    async def phone_ws(ws: WebSocket) -> None:
        if not cam.check_token(ws.query_params.get("t")):
            # 令牌不对就别握手：手机上看到的是一句「链接已失效」，不是无限重连
            await ws.close(code=1008)
            return
        await ws.accept()
        cam.mark_connected({"w": 0, "h": 0, "fps": 0})
        try:
            while True:
                message = await ws.receive()
                kind = message.get("type")
                if kind == "websocket.disconnect":
                    break
                data = message.get("bytes")
                if data:
                    cam.push_frame(data)
                    continue
                text = message.get("text")
                if not text:
                    continue
                try:
                    payload = json.loads(text)
                except ValueError:
                    continue
                if isinstance(payload, dict) and payload.get("type") == "hello":
                    cam.mark_connected({
                        "w": max(0, min(7680, int(payload.get("w") or 0))),
                        "h": max(0, min(4320, int(payload.get("h") or 0))),
                        "fps": max(0, min(120, int(payload.get("fps") or 0))),
                    })
                elif isinstance(payload, dict) and payload.get("type") == "bye":
                    break
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # pragma: no cover - 手机切后台 / 网络断开都会走到这
            logging.getLogger("uvicorn.error").debug("手机摄像头连接断开：%s", exc)
        finally:
            cam.mark_disconnected()

    return app


__all__ = ["build_phone_app", "page_html", "PAGE_DIR"]