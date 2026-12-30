# -*- coding: UTF-8 -*-
"""sources 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

import json
import os
from typing import Any
from fastapi import APIRouter, Body, Depends
from loguru import logger

from src.config.settings import DEFAULT_PORT
from src.app.sources.services import cookie_capture as cc
from src.app.sources.services.platform_login import PlatformLogin
from src.core.events import EVENT_KINDS, LiveEvent
from src.core.runtime import runtime

from src.core.errors import fail

router = APIRouter(tags=["app"])


@router.get("/sources")
async def sources() -> dict[str, Any]:
    # current 是"用户选的平台"（配置里记住的选择），status.active 是"正在跑的源"，两者可能不同：
    # 例如选了视频号但还没点开始。界面要靠 current 回填单选框。
    return {
        "ok": True,
        "current": getattr(runtime.cfg.sources, "current", ""),
        "sources": runtime.sources.sources(),
        "status": runtime.sources.status(),
    }


@router.post("/source/start")
async def source_start(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise fail("请先选择直播平台")
    try:
        status = await runtime.start_source(name)
    except Exception as exc:
        raise fail(str(exc))
    return {"ok": True, "status": status}


@router.post("/source/stop")
async def source_stop() -> dict[str, Any]:
    return {"ok": True, "status": await runtime.stop_source()}


def _douyin_cookie() -> str:
    conf = getattr(runtime.cfg.sources, "douyin", None)
    return str(getattr(conf, "cookie", "") or "").strip()


def _looks_like_cookie(text: str) -> bool:
    """粗判是不是浏览器 Cookie：至少要有一个 name=value。"""
    return "=" in text and any(part.split("=", 1)[0].strip() for part in text.split(";"))


@router.get("/douyin/cookie")
async def douyin_cookie_state() -> dict[str, Any]:
    st = runtime.cookies.status("douyin")
    cookie = _douyin_cookie()
    # has_cookie 以前只看"非空"，于是一段 sk- 开头的 API Key 也被当成已登录的 Cookie。
    # 这里改成看有没有真正的登录态（sessionid / sid_tt …）。
    login = bool(st.get("has_login"))
    if login:
        message = "已保存抖音登录 Cookie。"
    elif cookie:
        message = "已保存的 Cookie 里没有抖音登录态（sessionid / sid_tt），采集大概率拿不到弹幕，请用「自动获取Cookie」重新登录。"
    else:
        message = "还没有保存抖音登录 Cookie，需要先在浏览器里登录抖音再获取。"
    return {
        "ok": True,
        "state": st,
        "has_cookie": bool(cookie),
        "has_login": login,
        "cookieLen": len(cookie),
        "status": st.get("status"),
        "login_at": st.get("login_at"),
        "expires_at": st.get("expires_at"),
        "message": message,
    }


@router.post("/douyin/cookie/capture")
async def douyin_cookie_capture(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    url = str(payload.get("url") or "").strip()
    if not url:
        room = (getattr(runtime.cfg.sources, "douyin", None) or None)
        room_id = (getattr(room, "live_room_id", "") or "").strip() if room else ""
        url = f"https://live.douyin.com/{room_id}" if room_id.isdigit() else "https://live.douyin.com/"
    try:
        timeout = float(payload.get("timeout") or 300)
    except (TypeError, ValueError):
        timeout = 300.0
    try:
        port = int(payload.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    state = await runtime.cookies.start(url=url, timeout=timeout, port=port)
    return {"ok": True, "state": state}


@router.post("/douyin/cookie/stop")
async def douyin_cookie_stop() -> dict[str, Any]:
    return {"ok": True, "state": await runtime.cookies.stop()}


@router.post("/douyin/cookie/save")
async def douyin_cookie_save(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    cookie = str(payload.get("cookie") or "").strip()
    if not cookie:
        raise fail("Cookie 不能为空")
    if not _looks_like_cookie(cookie):
        raise fail(
            "这不是浏览器 Cookie。请填 name=value; name2=value2 形式的整段 Cookie"
            "（浏览器开发者工具 → 网络 → 请求标头 → Cookie），或直接用「自动获取Cookie」。"
        )
    # 走和 /platform/cookie/save 同一个公开入口：以前调 runtime 的私有钩子，
    # 落库失败只记一条 warning，界面照样回 "已保存"，主播以为好了其实没存上。
    try:
        await runtime.cookies.save("douyin", cookie)
    except ValueError as exc:
        raise fail(str(exc))
    login = cc.has_login_cookie(cookie)
    warning = ""
    if not login:
        warning = (
            "已保存，但没有检测到抖音登录态（sessionid / sid_tt）。"
            "若采集拿不到弹幕，请用「自动获取Cookie」扫码登录。"
        )
    return {"ok": True, "has_cookie": True, "has_login": login, "length": len(cookie), "warning": warning}


# ── 扫码登录 / 连接状态（抖音、视频号、淘宝、美团共用一套） ──
# 平台差异全部收敛在 cookie_capture.LOGIN_SPECS：登录页 URL、cookie 域名、登录态字段名。


def _num(value: Any, default: float) -> float:
    try:
        return float(value or default)
    except (TypeError, ValueError):
        return float(default)


def _login_spec(value: Any, default: str = "douyin") -> Any:
    """把前端传来的 source 校验成登录规格；不支持的平台直接 400，不静默兜底。"""
    source = str(value or "").strip().lower() or default
    try:
        return cc.spec_for(source)
    except ValueError as exc:
        raise fail(str(exc))


def _login_state(spec: Any) -> dict[str, Any]:
    """该平台的完整登录状态（未连接 / 等待扫码 / 已连接 / 已过期 + 上次登录时间）。"""
    st = runtime.cookies.status(spec.source)
    st.update({"ok": True, "platform": spec.source, "label": spec.label})
    return st


@router.get("/platform/cookie")
async def platform_cookie_state(source: str = "douyin") -> dict[str, Any]:
    return _login_state(_login_spec(source))


@router.get("/platform/cookie/platforms")
async def platform_cookie_platforms() -> dict[str, Any]:
    return {"ok": True, "platforms": PlatformLogin.platforms()}


@router.post("/platform/cookie/capture")
async def platform_cookie_capture(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """打开可见浏览器等扫码/登录，登录成功后自动取本平台 Cookie 落库。"""
    spec = _login_spec(payload.get("source"))
    url = str(payload.get("url") or "").strip()
    if not url and spec.source == "douyin":
        # 抖音沿用老习惯：配置了直播间号就直接开那个房间，否则开首页。
        room = getattr(runtime.cfg.sources, "douyin", None)
        room_id = (getattr(room, "live_room_id", "") or "").strip() if room else ""
        url = f"https://live.douyin.com/{room_id}" if room_id.isdigit() else ""
    timeout = _num(payload.get("timeout"), cc.DEFAULT_TIMEOUT)
    port = int(_num(payload.get("port"), 0))
    # 没装 playwright/websockets 时 start() 不抛异常，而是把原因写进 message，界面照实显示。
    await runtime.cookies.start(spec.source, url=url, timeout=timeout, port=port)
    return _login_state(spec)


@router.post("/platform/cookie/stop")
async def platform_cookie_stop(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    spec = _login_spec(payload.get("source"))
    await runtime.cookies.stop(spec.source)
    return _login_state(spec)


@router.post("/platform/cookie/save")
async def platform_cookie_save(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """手工粘贴 Cookie（扫码不方便时的手动兜底），同样记登录时间戳。"""
    spec = _login_spec(payload.get("source"))
    cookie = str(payload.get("cookie") or "").strip()
    if not cookie:
        raise fail("Cookie 不能为空")
    if not _looks_like_cookie(cookie):
        raise fail(
            "这不是浏览器 Cookie。请填 name=value; name2=value2 形式的整段 Cookie"
            "（浏览器开发者工具 → 网络 → 请求标头 → Cookie），或直接用「自动获取Cookie」。"
        )
    try:
        await runtime.cookies.save(spec.source, cookie)
    except ValueError as exc:
        raise fail(str(exc))
    st = _login_state(spec)
    warning = ""
    if not st.get("has_login"):
        names = " / ".join(spec.login_cookie_names) or "登录态字段"
        warning = (
            f"已保存，但没有检测到{spec.label}登录态（{names}）。"
            "若采集拿不到弹幕，请点「自动获取Cookie」重新登录一次。"
        )
    st["warning"] = warning
    return st


@router.post("/platform/cookie/clear")
async def platform_cookie_clear(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """清除 Cookie（换号或过期后重来时用）。"""
    spec = _login_spec(payload.get("source"))
    try:
        await runtime.cookies.clear(spec.source)
    except ValueError as exc:
        raise fail(str(exc))
    return _login_state(spec)


# 外部推送：一次最多 200 条，字段全部做白名单 + 类型校验。
# 以前不校验 kind（写错也会落库）、gift_count 不转 int（"abc" 直接 500 裸栈）、
# events 传字符串会被当成一整条事件。
PUSH_MAX_ITEMS = 200


def _push_event(item: dict[str, Any], index: int) -> LiveEvent:
    kind = str(item.get("kind") or "chat").strip()
    if kind not in EVENT_KINDS:
        raise fail(f"第 {index} 条事件的 kind={kind} 不支持（可选：{'、'.join(EVENT_KINDS)}）")
    raw_count = item.get("gift_count", 1)
    try:
        gift_count = int(raw_count)
    except (TypeError, ValueError):
        raise fail(f"第 {index} 条事件的 gift_count 必须是正整数，收到：{raw_count!r}")
    if gift_count < 1:
        gift_count = 1
    return LiveEvent(
        kind=kind,
        user=str(item.get("user") or "").strip()[:64],
        user_id=str(item.get("user_id") or "").strip()[:64],
        content=str(item.get("content") or "").strip()[:2000],
        gift_name=str(item.get("gift_name") or "").strip()[:64],
        gift_count=gift_count,
        source=str(item.get("source") or "push").strip()[:32] or "push",
        raw=item.get("raw") if isinstance(item.get("raw"), dict) else {},
    )


@router.post("/live/push")
async def live_push(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    raw_items = payload.get("events", None)
    if raw_items is None:
        items: list[Any] = [payload]
    elif isinstance(raw_items, list):
        items = raw_items
    else:
        raise fail('events 必须是数组，例如 {"events": [{...}, {...}]}；也可以直接 POST 单个事件对象')
    if not items:
        raise fail("events 是空数组，没有可推送的事件")
    if len(items) > PUSH_MAX_ITEMS:
        raise fail(f"一次最多推送 {PUSH_MAX_ITEMS} 条事件（收到 {len(items)} 条），请分批发送")
    events: list[LiveEvent] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise fail(f"第 {index} 条事件不是对象，收到：{type(item).__name__}")
        events.append(_push_event(item, index))
    for event in events:
        await runtime.push_event(event)
    return {"ok": True, "accepted": len(events)}


# 外部推送的「接收地址 + 请求/响应参数」：界面「外部推送」那一栏整块渲染这份数据。
# 参数表放在后端而不是写死在 Vue 模板里，是因为真正的校验就在下面的 _push_event()：
# 两边各写一份，早晚会出现「文档说能传、接口其实拒」的错位。
PUSH_FIELDS: list[dict[str, str]] = [
    {"name": "kind", "type": "string", "required": "否", "desc": "事件类型，默认 chat；可选 " + " / ".join(EVENT_KINDS)},
    {"name": "user", "type": "string", "required": "聊天必填", "desc": "观众昵称，超过 64 字截断"},
    {"name": "content", "type": "string", "required": "聊天必填", "desc": "弹幕内容，超过 2000 字截断（礼物/进场可空）"},
    {"name": "gift_name", "type": "string", "required": "礼物必填", "desc": "礼物名，例如 小心心"},
    {"name": "gift_count", "type": "int", "required": "否", "desc": "礼物数量，默认 1；非整数直接报错"},
    {"name": "user_id", "type": "string", "required": "否", "desc": "观众 ID，同一个人连发时用来合并去重"},
    {"name": "source", "type": "string", "required": "否", "desc": "来源标记，默认 push；界面上显示成「来自哪个抓取程序」"},
    {"name": "raw", "type": "object", "required": "否", "desc": "原始字段透传（点赞数可放 raw.count），播报规则里能取到"},
    {"name": "events", "type": "array", "required": "否", "desc": "批量推送：一次最多 " + str(PUSH_MAX_ITEMS) + " 条；不传 events 时按单条事件解析"},
]

PUSH_SAMPLE: dict[str, Any] = {
    "events": [
        {"kind": "chat", "user": "小明", "content": "主播好漂亮"},
        {"kind": "gift", "user": "小红", "gift_name": "小心心", "gift_count": 3},
    ]
}
PUSH_RESPONSE: dict[str, Any] = {"ok": True, "accepted": 2}
PUSH_ERRORS: list[str] = [
    "kind 不在可选列表里 → 400 " + "「第 N 条事件的 kind=xxx 不支持…」",
    "gift_count 不是整数 → 400「第 N 条事件的 gift_count 必须是正整数」",
    "events 不是数组 → 400「events 必须是数组…」",
    "events 是空数组 / 一次超过 " + str(PUSH_MAX_ITEMS) + " 条 → 400，请分批发送",
    "登录态失效 → 401 / 403（由各平台采集服务返回）",
]


@router.get("/sources/push")
async def push_docs() -> dict[str, Any]:
    """外部推送要用的接收地址与参数说明（纯读配置，不启动任何东西）。

    host 是 server.host：默认 127.0.0.1 只有本机能推；改成 0.0.0.0 时局域网里的抓取
    程序也能推，界面就把提示换成「把 127.0.0.1 换成这台机器的 IP」。
    """
    server = getattr(runtime.cfg, "server", None)
    host = str(getattr(server, "host", "") or "").strip() or "127.0.0.1"
    try:
        port = int(os.environ.get("LIVESTREAM_PORT") or getattr(server, "port", DEFAULT_PORT) or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    wildcard = host in ("0.0.0.0", "::", "[::]")
    shown_host = "127.0.0.1" if wildcard else host
    url = f"http://{shown_host}:{port}/api/live/push"
    sample_text = json.dumps(PUSH_SAMPLE, ensure_ascii=False)
    return {
        "ok": True,
        "url": url,
        "path": "/api/live/push",
        "host": host,
        "port": port,
        "wildcard": wildcard,
        "lanHint": (
            f"server.host 现在是 {host}：局域网里的抓取程序把 {shown_host} 换成这台机器的 IP 也能推。"
            if wildcard
            else ""
        ),
        "maxItems": PUSH_MAX_ITEMS,
        "kinds": list(EVENT_KINDS),
        "fields": PUSH_FIELDS,
        "sample": PUSH_SAMPLE,
        "response": PUSH_RESPONSE,
        "errors": PUSH_ERRORS,
        "curl": f'curl -X POST {url} -H "Content-Type: application/json" -d "{sample_text}"',
    }


# ── 直播伴侣（线路3 / 线路4 那一栏：路径、调试端口、带端口启动）──
# 伴侣自己没有「设置面板」可改通信方式：端口只能靠启动参数给。界面这边做的就是把
# 「找 exe → 配上 --remote-debugging-port → 拉起来 → 等端口就绪」串成一个按钮，
# 免得主播去手写快捷方式（写错引号就报「目标框中指定的名称无效」）。
def _douyin_conf() -> Any:
    return getattr(getattr(runtime.cfg, "sources", None), "douyin", None)


def _companion_port(conf: Any) -> int:
    from src.utils.sources import douyin_companion as companion
    try:
        value = int(getattr(conf, "companion_port", companion.DEFAULT_PORT))
    except (TypeError, ValueError):
        value = companion.DEFAULT_PORT
    return value if 0 < value < 65536 else companion.DEFAULT_PORT


@router.get("/sources/companion")
async def companion_state(mode: str = "") -> dict[str, Any]:
    """线路3/4 面板的探测结果：exe 在哪、哪版、会不会封调试端口、端口通不通。

    mode 只是让 blockedHint 用对措辞（线路3 自己启动伴侣 / 线路4 接管已启动的伴侣），
    传空或非法值一律按线路3 处理。
    """
    from src.utils.sources import douyin_companion as companion
    conf = _douyin_conf()
    configured = str(getattr(conf, "companion_path", "") or "") if conf is not None else ""
    listen_mode = companion.MODE_HOOK if str(mode).strip() == companion.MODE_HOOK else companion.MODE_COMPANION
    info = await companion.probe(
        configured,
        _companion_port(conf) if conf is not None else companion.DEFAULT_PORT,
        listen_mode,
    )
    info["ok"] = True
    info["configured"] = bool(configured.strip())
    return info


def _companion_target(payload: dict[str, Any]) -> tuple[Any, str, int, str]:
    """线路3/4 两个操作（启动 / 解锁）共用：把路径、端口落进配置并解析出伴侣本体。

    返回 (exe, source, port, listen_mode)；路径/端口非法抛 fail，找不到伴侣也抛 fail。
    """
    from src.config import save_config
    from src.utils.sources import douyin_companion as companion
    conf = _douyin_conf()
    if conf is None:
        raise fail("配置里没有抖音直播源（sources.douyin），无法操作直播伴侣")
    if "path" in payload:
        conf.companion_path = str(payload.get("path") or "").strip()
    if payload.get("port") not in (None, ""):
        try:
            port = int(payload.get("port"))
        except (TypeError, ValueError):
            raise fail(f"调试端口必须是数字，收到：{payload.get('port')!r}")
        if not 0 < port < 65536:
            raise fail(f"调试端口超出范围：{port}（应在 1 到 65535 之间）")
        conf.companion_port = port
    save_config(runtime.cfg)
    port = _companion_port(conf)
    exe, source = companion.resolve_exe(str(getattr(conf, "companion_path", "") or ""))
    if exe is None:
        raise fail(
            "找不到直播伴侣：请在「直播伴侣路径」里点「选择」，指定 直播伴侣.exe 的路径"
            "（不要选 直播伴侣 Launcher.exe 或卸载程序）"
        )
    listen_mode = (
        companion.MODE_HOOK if str(payload.get("mode") or "").strip() == companion.MODE_HOOK else companion.MODE_COMPANION
    )
    return exe, source, port, listen_mode


@router.post("/sources/companion/launch")
async def companion_launch(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """带调试端口启动直播伴侣：先落配置（路径/端口），再拉起进程并等端口。

    失败也返回 200 + ok=false：这是「操作结果」不是「接口错误」，界面直接把 message 显示出来。
    """
    from src.utils.sources import douyin_companion as companion
    exe, source, port, listen_mode = _companion_target(payload)
    result = await companion.launch_with_port(exe, port)
    result.update({"exe": str(exe), "source": source, "port": port})
    result["probe"] = await companion.probe(str(exe), port, listen_mode)
    return result


@router.post("/sources/companion/unlock")
async def companion_unlock(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """一键解锁直播伴侣的调试端口（弹管理员 UAC 改 index.js 的守卫），再按当前端口拉起伴侣。

    主播在界面里只点一次；失败也返回 200 + ok=false + 中文 message（和 launch 一个约定）。
    """
    from src.utils.sources import douyin_companion as companion
    exe, source, port, listen_mode = _companion_target(payload)
    result = await companion.unlock_debug_port(exe, port)
    result.update({"exe": str(exe), "source": source, "port": port})
    result["probe"] = await companion.probe(str(exe), port, listen_mode)
    return result


@router.post("/sources/mock/auto")
async def mock_auto(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """演示数据源：自动生成模拟事件的开关（立即生效，不需要重连）。"""
    enabled = bool(payload.get("enabled", True))
    if not runtime.sources.set_mock_auto(enabled):
        raise fail("当前不是「演示数据」源：先选演示数据并开始监听，再切换自动生成")
    return {"ok": True, "enabled": enabled}


@router.post("/sources/mock/interval")
async def mock_interval(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """演示数据源：自动生成模拟事件的时间间隔（秒，0.3~60）。

    2026-12 用户：在「开始监听」这一处给一个间隔输入框，控制演示消息流的快慢。
    立即生效（正在跑的演示源下一轮就按新间隔睡）；没在监听时先把值落到配置，
    下次点「开始监听」按这个间隔开始。非法 / 越界值统一夹回合法范围并回给界面。
    """
    from src.config import clamp_mock_interval, save_config

    seconds = clamp_mock_interval(payload.get("seconds", payload.get("interval")))
    applied = runtime.sources.set_mock_interval(seconds)
    try:
        mock = getattr(getattr(runtime.cfg, "sources", None), "mock", None)
        if mock is not None:
            mock.interval = seconds
        save_config(runtime.cfg)
    except Exception as exc:  # noqa: BLE001 - 存盘失败不影响本轮立即生效
        logger.warning("保存演示数据间隔失败：{}", exc)
    return {"ok": True, "seconds": seconds, "applied": applied is not None}


routers = [router]