# -*- coding: UTF-8 -*-
"""应用入口：起一个本地 Web 服务当界面，浏览器就是界面窗口。

这里只管应用装配与启动顺序；本地数据初始化/迁移在 core/bootstrap.py，
业务域路由总表在 app/routes.py，运行期部件总装在 core/runtime.py。
"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from loguru import logger

from src.app.routes import close_api_clients, register_api_routes
from src.app.video.wall import WALL_DIR, wall_page_html
from src.config import (
    APP_NAME,
    APP_VERSION,
    DATA_DIR,
    DEFAULT_PORT,
    LEGACY_PORTS,
    ROOT,
    get_config,
)
from src.core import db, warmup
from src.core.async_noise import install_quiet_disconnects
from src.core.bootstrap import bootstrap_storage
from src.core.env_check import log_lines as env_log_lines, probe_environment
from src.core.events import bus
from src.core.loop_watch import LoopWatch
from src.core.logging_setup import setup_logging
from src.core.runtime import install_log_sink, runtime

# 前端是 gui（Vue 3 + Vite，Electron 当壳），构建产物 dist/ 由本服务直接托管。
FRONTEND_NAME = "gui"
FRONTEND_DIR = Path(__file__).resolve().parent.parent / FRONTEND_NAME
WEB_DIR = FRONTEND_DIR / "dist"

# 事件循环起来之前，把两件「第一次很贵」的库初始化做掉（见 core/warmup.py）：
# mimetypes 在 Windows 上首次扫注册表 ~1.3 秒、httpx 每次新建客户端重装 SSL 证书库 ~1.1 秒。
# 留在请求处理里就是 2026-12-09 日志里那两条「事件循环卡住」——这里同步做，代价只是启动慢 1~2 秒。
WARMUP_COST = warmup.run()


# 事件循环 watchdog：每 0.5 秒醒一次，lag 已经扣掉这 0.5 秒（lag 1.0 ≈ 真堵 1.5 秒）。
# 抓栈阈值在 core/loop_watch.py（默认 0.95 秒），必须比 LAG_WARN 低——阈值对不齐时，
# 1.0~2.0 秒的卡顿只会得到一句「没抓到栈」（2026-12-09 那条 1.3 秒）。
LAG_WARN = 1.0          # 超过这个 lag 写一条日志
LAG_COOLDOWN = 10.0     # 同一轮卡顿里两条日志的最小间隔


async def _loop_lag_watchdog(stop_event: asyncio.Event, watch: LoopWatch | None = None) -> None:
    """每 0.5 秒量一次事件循环的实际间隔，卡住就写一条 WARNING。

    「界面卡死」时分不清是前端还是后端：看这条日志——出现「事件循环卡住 N 秒」就是
    后端被同步调用（数据库、设备枚举、文件 IO、子进程）堵住了，没出现则问题在浏览器/前端。

    光说「卡了 N 秒」定位不了（等这里被调度到时栈早没了），所以卡住期间由 LoopWatch
    的守护线程把事件循环线程的栈拍下来，这里只负责报时长 + 转述抓到的那一行。
    """
    last = time.monotonic()
    last_log = 0.0
    while not stop_event.is_set():
        since = last            # 这次睡眠的起点 = 本窗口内抓到栈才算数（见 describe）
        await asyncio.sleep(0.5)
        if watch is not None:
            watch.heartbeat()
        now = time.monotonic()
        lag = now - since - 0.5
        last = now
        if lag > LAG_WARN and now - last_log > LAG_COOLDOWN:
            last_log = now
            detail = (watch.describe(lag, since) if watch is not None
                      else "同步调用堵住了 asyncio，界面会假死")
            # 整机休眠 / 合盖 / 进程被挂起也会走到这里，但那不是代码堵的：
            # 2026-12-08 那两条 1799 秒 / 2555 秒就是 Windows 新型待机（事件日志
            # Kernel-Power 506/507 + 系统时钟跳变 2555691 ms 三条对得上）。
            # 这种情况降成 DEBUG 留痕即可，WARNING 只留给真正的同步调用堵循环。
            quiet = watch is not None and watch.suspended(lag, since)
            (logger.debug if quiet else logger.warning)("事件循环卡住 {:.1f} 秒：{}", lag, detail)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        # Windows Proactor 在浏览器刷新 / 对端断开时会打「ConnectionResetError 10054」
        # 的 asyncio 回调 traceback；装个过滤器降成 debug，其它异常照旧。
        install_quiet_disconnects()
    except Exception as exc:  # pragma: no cover - 装不上也不能影响启动
        logger.debug(f"安装断连噪音过滤器失败（忽略）：{exc}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    setup_logging()
    if WARMUP_COST:
        # 预热本身在 import 阶段（事件循环起来之前）就做完了，这里只是报一下代价
        logger.info("启动预热：mimetypes {:.0f} ms / SSL 证书库 {:.0f} ms",
                    WARMUP_COST.get("mimetypes", 0.0), WARMUP_COST.get("ssl", 0.0))
    runtime.cfg = bootstrap_storage(runtime.cfg)
    install_log_sink(runtime)
    # 卡死排查：事件循环被同步调用堵住时，这条日志会明确写出来（退出时一并停掉）
    lag_stop = asyncio.Event()
    lag_watch = LoopWatch()          # 卡住时由它的守护线程抓栈（见 core/loop_watch.py）
    lag_watch.start()
    lag_task = asyncio.create_task(_loop_lag_watchdog(lag_stop, lag_watch),
                                   name="loop-lag-watchdog")
    # 环境自检：先确认「能不能起带管道的子进程」「有没有麦克风」。
    # 沙箱/受限令牌里这两件事必挂，提前写进日志，别等采集报一堆 WinError 才让人猜。
    try:
        report = await probe_environment(force=True)
        for line in env_log_lines(report):
            (logger.info if report.get("ok") else logger.warning)(line)
    except Exception as exc:  # pragma: no cover - 自检失败不许影响启动
        logger.debug(f"启动环境自检失败（忽略）：{exc}")
    await runtime.start()
    # 2026-12 用户：启动初始化阶段不能侦听直播源、不能进入直播状态（会提前建直播场次/占浏览器）。
    # 「启动时自动连接」开关已彻底去掉，启动时一律不自动连接；必须由用户在「直播平台」点「开始监听」。
    logger.info("{} {} 已启动", APP_NAME, APP_VERSION)
    try:
        yield
    finally:
        lag_stop.set()
        lag_task.cancel()
        lag_watch.stop()
        await runtime.stop()
        try:
            db.shutdown()          # 排空写队列，别把最后几条消息丢了
        except Exception as exc:  # pragma: no cover
            logger.warning("关闭本地数据库失败：{}", exc)
        try:
            # 外链视频代理的共用 httpx 客户端（进程存活期间一直在）
            await close_api_clients()
        except Exception as exc:  # pragma: no cover
            logger.debug("关闭视频代理客户端失败（忽略）：{}", exc)


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

# 统一在 src/app/routes.py 登记业务域路由（open_router 在前、业务 router 在后）。
register_api_routes(app)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "app": APP_NAME, "version": APP_VERSION}


NO_CACHE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}

BUILD_HINT = (
    "<h1>前端产物缺失：" + str(WEB_DIR) + "</h1>"
    "<p>请先在 " + FRONTEND_NAME + " 目录执行：</p>"
    "<pre>npm install\nnpm run build</pre>"
)


class FrontendStatic(StaticFiles):
    """dist 可能「构建到一半」：index.html 在、assets 目录还没出来（或被另一个构建清空了）。

    Starlette 的 StaticFiles 每次请求都会 check_config()，目录不在就抛 RuntimeError，
    经全局异常处理变成 500 + 一大段 traceback，页面直接白屏。这里退化成 404 + 一句人话：
    刷新页面、重建前端就好，别把日志刷满。
    """

    def __init__(self, *args: Any, no_store: bool = False, **kwargs: Any) -> None:
        """no_store=True：给「文件名不带哈希」的静态资源用（绿幕页那几份）。

        2026-12-12 现场：「原来数字人还能连接上，现在连不上了」——wall.js 靠 ?v=mtime 换版本，
        但它 import 的那几个模块（stage-model / fx-model …）URL 固定不变；浏览器对没有
        Cache-Control 的响应会按 Last-Modified 做启发式缓存，于是可能出现「新 wall.js +
        旧 fx-model.js」：import 的名字对不上，整个 module 链接失败、一句话都跑不起来，
        页面上就是一块永远黑着的预览。这里给这一类资源加 no-cache（每次都带 ETag 回源，
        没改就是 304，几乎不花钱），改完代码刷新即可，不会再被缓存卡住。
        """
        super().__init__(*args, **kwargs)
        self.no_store = bool(no_store)

    async def get_response(self, path: str, scope: Any) -> Response:
        resp = await super().get_response(path, scope)
        if self.no_store and getattr(resp, "headers", None) is not None:
            resp.headers["cache-control"] = "no-cache"
        return resp

    async def __call__(self, scope, receive, send) -> None:  # pragma: no cover - 正常构建时走不到
        try:
            await self.check_config()
        except RuntimeError:
            name = Path(self.directory).name
            response = PlainTextResponse(
                "前端还没构建好：dist 里缺少 " + name
                + "，请重新构建前端（cd " + FRONTEND_NAME + " ; npm run build）后刷新页面",
                status_code=404,
            )
            await response(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    """每次读盘返回，并且禁掉浏览器缓存，避免前端改完还看到旧界面。"""
    page = WEB_DIR / "index.html"
    # 半成品 dist（只有 index.html、没有 assets）也别让浏览器白屏：直接给构建提示
    if not page.exists() or not (WEB_DIR / "assets").is_dir():
        return HTMLResponse(BUILD_HINT, status_code=500)
    return HTMLResponse(page.read_text(encoding="utf-8"), headers=NO_CACHE)


@app.get("/wall", response_class=HTMLResponse)
async def video_wall_page() -> HTMLResponse:
    """绿幕播放窗口（外壳用无边框子窗口加载；浏览器里也能直接开来看）。

    页面零状态：播放状态全走 /api/video/wall/state 与 /ws，关掉再开立刻恢复。
    页面源码在 src/app/video/wall_page/（index.html + wall.css + wall.js），
    这里每次读盘渲染，改完样式/脚本刷新即可，不用重启后端。
    """
    return HTMLResponse(wall_page_html(), headers=NO_CACHE)


# 一次 WebSocket 帧最多合多少条消息。实时消息流（弹幕 / 礼物 / 点赞）在高峰时每秒几十到几百条，
# 以前一条消息一次 send_json：帧头、await、前端一次 JSON.parse 和一次 Vue 调度都按条数重复。
# 把队列里已经排着的消息一次带走，发送次数 / 解析次数一起下降；只合已经排队的消息，
# 不额外等待，所以不会增加单条消息的延迟。
WS_BATCH_MAX = 500


def _drain_ws_batch(queue: asyncio.Queue, first: dict[str, Any]) -> list[dict[str, Any]]:
    """把当前已经排队的消息并进这一批（最多 WS_BATCH_MAX 条），不等待新消息。"""
    batch = [first]
    while len(batch) < WS_BATCH_MAX:
        try:
            batch.append(queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    return batch


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    queue = bus.subscribe()
    try:
        await ws.send_json({"type": "hello", "status": runtime.status(), "logs": runtime.log_tail(100)})
        while True:
            # 把这一拍已经排队的消息一起取走；队列空了就立刻发，不 sleep、不攒批。
            batch = _drain_ws_batch(queue, await queue.get())
            if len(batch) == 1:
                await ws.send_json(batch[0])
            else:
                await ws.send_json({"type": "batch", "items": batch})
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # pragma: no cover
        logger.debug("WebSocket 断开：{}", exc)
    finally:
        bus.unsubscribe(queue)


@app.exception_handler(Exception)
async def unhandled(request, exc: Exception) -> JSONResponse:  # pragma: no cover
    logger.exception("未处理异常 {}：{}", request.url.path, exc)
    return JSONResponse({"detail": f"服务器内部错误：{exc}"}, status_code=500)


# check_dir=False：dist 还没构建时也能挂载，构建完刷新页面即可（无需重启后端）
app.mount("/assets", FrontendStatic(directory=str(WEB_DIR / "assets"), check_dir=False), name="assets")
# 礼物图标按直播源分目录（Vite public/gift-icons/<source>/ 原样拷进 dist）：
# 礼物管理表格按 /gift-icons/<source>/gift-*.png 显示
app.mount("/gift-icons", FrontendStatic(directory=str(WEB_DIR / "gift-icons"), check_dir=False), name="gift-icons")
# 挂件字体（Vite public/fonts/ 原样拷进 dist；绿幕页 /wall 引用）
app.mount("/fonts", FrontendStatic(directory=str(WEB_DIR / "fonts"), check_dir=False), name="fonts")
# 绿幕页 /wall 的样式与脚本（src/app/video/wall_page/，纯静态文件、不走 Vite 构建；
# ?v=<mtime> 由 wall.py 拼进去，改完文件刷新即生效）
app.mount("/wall-static", FrontendStatic(directory=str(WALL_DIR), check_dir=False, no_store=True),
          name="wall-static")


def _bind_error(host: str, port: int) -> OSError | None:
    """试着绑一下端口：能绑返回 None，绑不上返回原始 OSError。

    返回异常本身而不是布尔值，是为了把两种情况分开提示——它们的处理办法完全不同：
    - WinError 10048：端口被另一个进程监听（多半就是上一个没退干净的客户端）；
    - WinError 10013：端口被系统保留或被权限拦住（Hyper-V / WSL / Docker 开机预留的
      端口段很常见），这时「关掉旧进程」根本没用，只能换端口。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            return exc
    return None


def _enable_faulthandler() -> None:
    """硬崩溃（访问冲突 / 栈溢出）不走 Python traceback：把栈直接写进 crash.log。

    源码运行时原来是 python -m src.main，崩溃只在控制台留一行；打包版才走 main.py 的
    crash.log。这里补上，下次「卡死之后进程没了」至少能拿到栈。crash.log 和 app.log 一样
    放在数据根（打包版 = 安装目录）根下，不再单独埋进 logs/。
    """
    try:
        import faulthandler

        ROOT.mkdir(parents=True, exist_ok=True)
        fh = open(ROOT / "crash.log", "a", buffering=1, encoding="utf-8")
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:  # pragma: no cover - 启用失败不影响启动
        pass


def main() -> None:
    _enable_faulthandler()
    cfg = get_config()
    host = cfg.server.host or "127.0.0.1"
    # 端口优先级：环境变量 LIVESTREAM_PORT > 配置 server.port > DEFAULT_PORT（18765）。
    # 有它才能在端口不可用时（或同机跑两份）临时换端口，Electron 外壳也按它探测。
    port = int(os.environ.get("LIVESTREAM_PORT") or cfg.server.port or DEFAULT_PORT)
    # 8020 / 8765 是历史默认端口，已停用；环境变量也不能把它们带回来（免得又和本机别的服务撞车）。
    if port in LEGACY_PORTS:
        print(f"端口 {port} 已停用（历史默认端口），改用 {DEFAULT_PORT}")
        port = DEFAULT_PORT
    err = _bind_error(host, port)
    if err is not None:
        if getattr(err, "winerror", None) == 10013:
            print(
                f"端口 {port} 绑不上：这段被系统保留、或该端口被别的程序独占（WinError 10013），"
                f"不是 {APP_NAME} 开在跑，关进程没用。"
                f"请改配置里的 server.port（或设环境变量 LIVESTREAM_PORT）换一个空闲端口。"
            )
        else:
            print(f"端口 {port} 已被占用：可能已经开着一个 {APP_NAME}，请关掉旧进程或改配置里的 server.port")
        sys.exit(2)
    print(f"{APP_NAME} {APP_VERSION} 已就绪 → http://{host}:{port}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        # 业务接口没有请求级认证：绑到局域网 = 同网段任何人都能改配置、
        # 伪造弹幕、写文件。这里不拦（有人就是要用平板看画面），但必须把话说清楚。
        warning = (
            f"注意：server.host = {host}，不是本机回环地址。"
            "本机接口没有请求级认证，同网段的任何人都能调用（改配置 / 伪造弹幕 / 上传文件）；"
            "只在自己的可信网络里这样用，平时请改回 127.0.0.1。"
        )
        print(warning)
        logger.warning(warning)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
