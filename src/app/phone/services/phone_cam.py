# -*- coding: UTF-8 -*-
"""手机摄像头：把手机浏览器拍到的画面接进本机的画布 / 绿幕窗口。

为什么是「手机开网页 + 服务端转发」，而不是让桌面直接发现手机：
1. 手机浏览器的 getUserMedia 只在**安全上下文**里有（https 或 localhost）。手机访问
   http://192.168.x.x 时 navigator.mediaDevices 直接是 undefined，所以必须给手机一个
   带证书的 https 地址（证书见 phone_cert.py）；
2. 主服务（127.0.0.1:18765）故意只绑回环、而且没有请求级鉴权，不能为了手机把它开到
   局域网（见 src/main.py 里那段警告）。所以另起一个只服务手机页面的小服务；
3. 绿幕窗口和主界面是两个渲染进程，共享不了一路 MediaStream（见 wall_page/media-source.js
   的文件头）。这里让手机只上传一次，桌面两处各自从 /api/phone/stream 拉 MJPEG，谁也不抢设备。

协议（时间顺序）：
    手机页  GET  https://<本机IP>:<端口>/phone?t=<令牌>        拿到页面
            WS   wss://<本机IP>:<端口>/phone/ws?t=<令牌>
                  二进制   = 一帧 JPEG（默认 1280×720 / 15fps，手机页自己调）
                  文本 JSON = {"type":"hello","w":1280,"h":720,"fps":15}
    主服务  GET  /api/phone/stream     multipart/x-mixed-replace；每个观看者一条连接，
                                       永远只收最新一帧（慢的观看者丢旧帧，不拖累别人）

这一层不碰摄像头设备：手机那头开了什么分辨率、前后摄、手电筒，这里只记录并回显。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import socket
import time
from pathlib import Path
from typing import Any, AsyncIterator

from loguru import logger

from src.app.phone.const import DEFAULT_PHONE_PORT, PHONE_PAGE_PATH
from src.app.phone.services.phone_cert import ensure_cert
from src.config import DATA_DIR

# 令牌长度：16 字节 base64url ≈ 22 个字符，局域网里暴力猜是没戏的
TOKEN_BYTES = 16
# 单帧上限：1280×720 JPEG 一般 40~120KB，给到 3MB 足够 1080p 高画质，也挡住乱发大包
MAX_FRAME_BYTES = 3 * 1024 * 1024
# 观看者队列只留 1 帧：拉流慢的一方永远拿到最新的，不会把内存堆起来
VIEW_QUEUE = 1


def lan_ips() -> list[str]:
    """本机现在的局域网 IPv4 地址（第一个是「出网用的那张网卡」，扫码优先用它）。

    不能只用 gethostname()：Windows 上它经常只回一个 127.0.0.1，手机上根本连不过来。
    这里先往 8.8.8.8 做一个 UDP connect（不发包，只让系统选路由）拿到默认网卡地址，
    再补上所有非回环地址兜底（多网卡 / 虚拟机 / 有线无线同时开）。
    """
    out: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            first = sock.getsockname()[0]
            if first:
                out.append(first)
    except OSError:
        pass
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(item[4][0])
            if ip not in out:
                out.append(ip)
    except OSError:
        pass
    return [ip for ip in out if not ip.startswith(("127.", "169.254.", "0."))]


class PhoneCam:
    """手机摄像头的中转站：令牌、帧缓存、订阅者、独立 https 服务的生命周期。"""

    def __init__(self, cfg: Any = None) -> None:
        self.cfg = cfg
        # 令牌只活在这一次运行里：重启客户端 = 旧二维码作废（手机要重新扫）
        self._token = secrets.token_urlsafe(TOKEN_BYTES)
        self._ips: list[str] = []
        self._port = DEFAULT_PHONE_PORT
        self._server: Any = None
        self._task: asyncio.Task | None = None
        self._running = False
        self._error = ""
        self._connected = False
        self._meta: dict[str, Any] = {}
        self._last: bytes | None = None
        self._last_at = 0.0
        self._frames = 0
        self._connected_at = 0.0
        self._subs: set[asyncio.Queue] = set()

    # ── 对外状态 ──
    def state(self) -> dict[str, Any]:
        """给界面 / 绿幕窗口看的轻量状态（每 3 秒被问一次，别在这里做 IO）。"""
        now = time.time()
        age = round(now - self._last_at, 2) if self._last_at else 0.0
        return {
            "running": bool(self._running),
            "port": int(self._port),
            "connected": bool(self._connected),
            "width": int(self._meta.get("w") or 0),
            "height": int(self._meta.get("h") or 0),
            "fps": int(self._meta.get("fps") or 0),
            "frames": int(self._frames),
            "viewers": len(self._subs),
            "lastFrameAge": age,
            "since": round(now - self._connected_at, 1) if self._connected else 0.0,
            "error": self._error,
        }

    def info(self) -> dict[str, Any]:
        """扫码弹窗要的那一份：地址、二维码、本机所有网卡地址、错误。"""
        url = self.url()
        out = self.state()
        out.update({
            "url": url,
            "ips": list(self._ips),
            "qr": self._qr_svg(url) if url else "",
        })
        return out

    def url(self) -> str:
        if not self._ips:
            return ""
        return "https://{}:{}{}?t={}".format(self._ips[0], self._port, PHONE_PAGE_PATH, self._token)

    @staticmethod
    def _qr_svg(url: str) -> str:
        """二维码用 segno 现画（纯 Python，不引 npm 包）：手机扫一下就能打开那个 https 页。"""
        try:
            import segno

            # svg_inline() 自己就是「不带 xml 声明」的那一版，别再传 xmldecl（会撞关键字）
            return segno.make(url, error="m").svg_inline(
                scale=4, border=2, dark="#111111", light="#ffffff")
        except Exception as exc:  # pragma: no cover - 画不出来就给空，界面上还有可复制的地址
            logger.warning("生成手机摄像头二维码失败：{}", exc)
            return ""

    # ── 令牌 ──
    def check_token(self, token: str | None) -> bool:
        """常量时间比较，别让局域网里的人靠计时猜令牌。"""
        given = str(token or "")
        if not given:
            return False
        try:
            return secrets.compare_digest(given, self._token)
        except TypeError:  # pragma: no cover - 非 ASCII 直接判错
            return False

    @property
    def token(self) -> str:
        return self._token

    # ── 生命周期 ──
    def _want_port(self) -> int:
        env = str(os.environ.get("LIVESTREAM_PHONE_PORT") or "").strip()
        raw = env or getattr(getattr(self.cfg, "server", None), "phone_port", 0) or DEFAULT_PHONE_PORT
        try:
            port = int(raw)
        except (TypeError, ValueError):
            port = DEFAULT_PHONE_PORT
        if not 1 <= port <= 65535:
            return DEFAULT_PHONE_PORT
        main = getattr(getattr(self.cfg, "server", None), "port", 0)
        try:
            if port == int(main):
                return DEFAULT_PHONE_PORT if int(main) != DEFAULT_PHONE_PORT else DEFAULT_PHONE_PORT + 1
        except (TypeError, ValueError):
            pass
        return port

    async def start(self) -> dict[str, Any]:
        """起那个独立的 https 小服务（幂等）。失败不抛异常，把原因写进 state().error。"""
        if self._running:
            return self.info()
        if self._task is not None and not self._task.done():
            return self.info()
        self._error = ""
        self._port = self._want_port()
        try:
            self._ips = await asyncio.to_thread(lan_ips)
        except Exception:  # pragma: no cover - 拿不到网卡不等于不能用（还能用 127.0.0.1 调试）
            self._ips = []
        if not self._ips:
            self._error = "没找到局域网地址：这台电脑现在好像没连 WiFi / 网线，手机连不过来"
            return self.info()
        cert_dir = Path(DATA_DIR) / "certs"
        try:
            cert_file, key_file = await asyncio.to_thread(ensure_cert, cert_dir, self._ips)
        except Exception as exc:
            self._error = "生成 https 证书失败：" + str(exc)
            logger.warning("手机摄像头：{}", self._error)
            return self.info()

        from src.app.phone.services.phone_server import build_phone_app

        try:
            import uvicorn

            config = uvicorn.Config(
                build_phone_app(self),
                host="0.0.0.0",
                port=self._port,
                ssl_certfile=cert_file,
                ssl_keyfile=key_file,
                lifespan="off",
                log_level="warning",
                access_log=False,
                proxy_headers=False,
                ws_ping_interval=20.0,
                ws_ping_timeout=20.0,
            )
            sock = config.bind_socket()
        except OSError as exc:
            self._error = ("手机连接服务起不来：端口 {} 绑不上（{}）。"
                           "换一个空端口：系统设置里改 server.phone_port，或设环境变量 LIVESTREAM_PHONE_PORT"
                           ).format(self._port, exc)
            logger.warning("手机摄像头：{}", self._error)
            return self.info()
        except Exception as exc:  # pragma: no cover - 证书 / 依赖缺失
            self._error = "手机连接服务起不来：" + str(exc)
            logger.warning("手机摄像头：{}", self._error)
            return self.info()

        server = uvicorn.Server(config)
        # 别让第二个 uvicorn 抢走 Ctrl+C / SIGTERM：主服务的信号处理必须是唯一的那一份
        server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        self._server = server
        self._task = asyncio.create_task(self._serve(server, sock), name="phone-cam-server")
        for _ in range(120):  # 最多等 6 秒，起不来就当失败
            if server.started:
                break
            if self._task.done():
                break
            await asyncio.sleep(0.05)
        if not server.started:
            self._error = "手机连接服务没有起来（详见日志）"
            self._server = None
            task, self._task = self._task, None
            if task is not None:
                task.cancel()
            return self.info()
        self._running = True
        logger.info("手机摄像头：连接服务已启动 https://{}:{}（{}）",
                    self._ips[0], self._port, "、".join(self._ips))
        return self.info()

    async def _serve(self, server: Any, sock: socket.socket) -> None:
        try:
            await server.serve(sockets=[sock])
        except asyncio.CancelledError:
            raise
        except SystemExit:  # pragma: no cover - uvicorn 绑不上时直接 sys.exit，别带崩主进程
            self._error = "手机连接服务启动失败（uvicorn 退出）"
        except Exception as exc:  # pragma: no cover
            self._error = "手机连接服务异常：" + str(exc)
            logger.warning("手机摄像头：连接服务异常退出：{}", exc)
        finally:
            self._running = False
            self._server = None
            self._connected = False
            self._last = None

    async def stop(self) -> dict[str, Any]:
        """停掉连接服务（手机那头会断，要重新扫码）。主界面退出时也走这里。"""
        server, task = self._server, self._task
        self._server = None
        self._task = None
        if server is not None:
            try:
                server.should_exit = True
            except Exception:  # pragma: no cover
                pass
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
            except Exception:  # pragma: no cover
                pass
        self._running = False
        self._connected = False
        self._last = None
        self._subs.clear()
        logger.info("手机摄像头：连接服务已停止")
        return self.state()

    async def start_if_used(self, has_layer: bool) -> None:
        """启动时调用：画布里已经有手机素材就顺手把服务拉起来（不然重启后窗口里是空的）。"""
        if not has_layer:
            return
        try:
            await self.start()
        except Exception as exc:  # pragma: no cover - 起来失败只影响这一路素材
            logger.debug("手机摄像头：启动时拉起连接服务失败（忽略）：{}", exc)

    # ── 手机端上报 ──
    def mark_connected(self, meta: dict[str, Any] | None = None) -> None:
        """手机连上（握手时一次、hello 带分辨率时再一次：只在真正「从断到连」时打日志）。"""
        was = self._connected
        self._connected = True
        self._connected_at = time.time() if not was else self._connected_at
        if meta:
            self._meta = dict(meta)
        elif not was:
            self._meta = {}
        self._error = ""
        if not was:
            logger.info("手机摄像头：手机已连上")

    def mark_disconnected(self) -> None:
        if self._connected:
            logger.info("手机摄像头：手机已断开")
        self._connected = False
        self._meta = {}

    def push_frame(self, data: bytes) -> bool:
        """收到一帧 JPEG：校验 → 覆盖最后一帧 → 分发给所有观看者（只留最新）。"""
        if not data or len(data) > MAX_FRAME_BYTES:
            return False
        # 只认完整的 JPEG（FFD8 开头 / FFD9 结尾）：半包、乱发的包直接丢
        if not (data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"):
            return False
        self._last = data
        self._last_at = time.time()
        self._frames += 1
        for queue in list(self._subs):
            if queue.full():
                try:
                    queue.get_nowait()
                except Exception:  # pragma: no cover - 队列刚被别的协程取空
                    pass
            try:
                queue.put_nowait(data)
            except Exception:  # pragma: no cover - full 由上面兜住
                pass
        return True

    # ── 主服务的 MJPEG 出口 ──
    async def frames(self) -> AsyncIterator[bytes]:
        """multipart/x-mixed-replace 的帧生成器：先给最后一帧（秒开），之后来一帧发一帧。"""
        queue: asyncio.Queue = asyncio.Queue(maxsize=VIEW_QUEUE)
        self._subs.add(queue)
        try:
            if self._last:
                yield self._part(self._last)
            while True:
                frame = await queue.get()
                yield self._part(frame)
        finally:
            self._subs.discard(queue)

    @staticmethod
    def _part(frame: bytes) -> bytes:
        return (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(frame)).encode("ascii") + b"\r\n\r\n" + frame + b"\r\n")


# 进程内单例由 runtime 持有（runtime.phone）；这里只给测试用的构造口
def create(cfg: Any = None) -> PhoneCam:
    return PhoneCam(cfg)
