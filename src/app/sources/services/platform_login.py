# -*- coding: UTF-8 -*-
"""平台登录中心：扫码登录 → Cookie 落库 → 连接状态（抖音/视频号/淘宝/美团共用）。

以前只有抖音能扫码登录取 Cookie，视频号/淘宝/美团只能手填 live_url 靠 CSS 启发式抓弹幕。
这里把「起浏览器 → 等扫码 → 取本平台域名的 Cookie → 写 config.sources.<平台>.cookie」
抽成一份，平台差异只在 cookie_capture.LOGIN_SPECS 里配（登录页 / cookie 域名 / 登录态字段）。

三条约定：
- Cookie 只写 config，落盘统一走注入的 save 回调（runtime 传 save_config 进来）；
- 状态一律从「配置里的 cookie + 登录时间戳 + cookie 过期时间」算，不猜、不假绿；
- 每个平台一个独立 CookieCapturer（独立 user-data-dir），互不串登录态。
"""
from __future__ import annotations

import time
from typing import Any, Callable

from loguru import logger

from src.app.sources.services import cookie_capture as cc

Publish = Callable[[dict[str, Any]], None]
SaveConfig = Callable[[], None]

# 所有能登录的平台按钮在界面上统一叫「自动获取Cookie」（浏览器自动取 Cookie，
# 登录页里扫码或账号密码都可以），状态提示里的按钮名跟它保持一致，
# 见 PlatformView.vue 的 cookieBtnText。
COOKIE_BUTTON = "自动获取Cookie"


def _num(value: Any) -> float:
    """配置里的时间戳宽容取值（老配置可能是字符串或 None）。"""
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


class PlatformLogin:
    """按平台持有 CookieCapturer，并把登录结果写进 config.sources.<平台>。"""

    def __init__(
        self,
        cfg_getter: Callable[[], Any],
        save: SaveConfig | None = None,
        publish: Publish | None = None,
    ) -> None:
        self._cfg_getter = cfg_getter
        self._save = save or (lambda: None)
        self._publish = publish
        self._capturers: dict[str, cc.CookieCapturer] = {}

    # ── 平台清单 ──
    @staticmethod
    def platforms() -> list[dict[str, str]]:
        """支持扫码登录的平台（界面按钮/校验都读这里，不另抄一份）。"""
        return [
            {"source": spec.source, "label": spec.label, "login_url": spec.login_url}
            for spec in (cc.spec_for(name) for name in cc.LOGIN_SOURCES)
        ]

    def capturer(self, source: str = "douyin") -> cc.CookieCapturer:
        """取（或创建）该平台的抓取器；登录成功后回调 save 落库。"""
        spec = cc.spec_for(source)
        cap = self._capturers.get(spec.source)
        if cap is None:
            cap = cc.CookieCapturer(
                on_cookie=lambda cookie, name=spec.source: self.save(name, cookie),
                source=spec.source,
            )
            self._capturers[spec.source] = cap
        return cap

    def _keep_browser(self) -> bool:
        """取到 Cookie 后是否留着浏览器窗口（配置 sources.keep_login_browser，默认取到就关）。"""
        sources = getattr(self._cfg_getter(), "sources", None)
        return bool(getattr(sources, "keep_login_browser", False))

    # ── 配置读写 ──
    def _box(self, source: str) -> Any:
        return getattr(self._cfg_getter().sources, source, None)

    def cookie(self, source: str = "douyin") -> str:
        box = self._box(cc.spec_for(source).source)
        return str(getattr(box, "cookie", "") or "").strip()

    async def save(self, source: str, cookie: str, expires_at: float = 0.0) -> dict[str, Any]:
        """把 cookie 写进配置（带登录时间戳与过期时间），并通知界面刷新。"""
        spec = cc.spec_for(source)
        cookie = (cookie or "").strip()
        if not cookie:
            raise ValueError("Cookie 不能为空")
        box = self._box(spec.source)
        if box is None or not hasattr(box, "cookie"):
            raise ValueError(f"配置里没有 sources.{spec.source}.cookie 字段，无法保存 Cookie")
        cap = self._capturers.get(spec.source)
        if not expires_at and cap is not None:
            # 抓取器从 CDP 拿到的 cookie 过期时间（session cookie 为 0，交给 TTL 估算）
            expires_at = _num(cap.status().get("expiresAt"))
        box.cookie = cookie
        setattr(box, "cookie_saved_at", time.time())
        setattr(box, "cookie_expires_at", _num(expires_at))
        self._save()
        self._notify(spec.source, {"length": len(cookie)})
        logger.info("{} 登录 Cookie 已写入配置（{} 字符）", spec.label, len(cookie))
        return self.status(spec.source)

    async def clear(self, source: str = "douyin") -> dict[str, Any]:
        """清掉该平台的 cookie 与时间戳（换号 / cookie 过期后重来时用）。"""
        spec = cc.spec_for(source)
        box = self._box(spec.source)
        if box is not None and hasattr(box, "cookie"):
            box.cookie = ""
            setattr(box, "cookie_saved_at", 0.0)
            setattr(box, "cookie_expires_at", 0.0)
            self._save()
        self._notify(spec.source, {"length": 0, "cleared": True})
        logger.info("{} 登录 Cookie 已清除", spec.label)
        return self.status(spec.source)

    # ── 扫码登录 ──
    async def start(
        self,
        source: str = "douyin",
        url: str = "",
        timeout: float = cc.DEFAULT_TIMEOUT,
        port: int = 0,
    ) -> dict[str, Any]:
        """打开浏览器等扫码；已经在等就直接返回当前状态。"""
        cap = self.capturer(source)
        # 拿到 Cookie 后要不要关浏览器，读配置里的开关（界面上「登录 Cookie」那行）
        await cap.start(url=url, timeout=timeout, port=port, keep_open=self._keep_browser())
        return self.status(source)

    async def stop(self, source: str = "douyin") -> dict[str, Any]:
        cap = self._capturers.get(cc.spec_for(source).source)
        if cap is not None:
            await cap.stop()
        return self.status(source)

    async def stop_all(self) -> None:
        """退出客户端时把所有平台的浏览器窗口都收掉，别留孤儿进程。"""
        capturers = list(self._capturers.values())
        self._capturers.clear()
        for cap in capturers:
            try:
                await cap.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"关闭扫码浏览器失败（忽略）：{exc}")

    # ── 状态 ──
    def status(self, source: str = "douyin") -> dict[str, Any]:
        """该平台的登录状态：未连接 / 等待扫码 / 已连接 / 已过期 + 上次登录时间。"""
        spec = cc.spec_for(source)
        cap = self._capturers.get(spec.source)
        cap_state = cap.status() if cap is not None else {"running": False, "loggedIn": False}
        box = self._box(spec.source)
        cookie = str(getattr(box, "cookie", "") or "").strip()
        saved_at = _num(getattr(box, "cookie_saved_at", 0.0))
        expires_at = _num(getattr(box, "cookie_expires_at", 0.0))
        base = cc.cookie_status(
            cookie, saved_at, expires_at, spec.source,
            running=bool(cap_state.get("running")),
        )
        out = dict(cap_state)
        out.update(base)
        out["label"] = spec.label
        out["platform"] = spec.source
        # 界面那颗按钮统一叫「自动获取Cookie」：
        # 状态提示里必须写同一个名字，不然主播会去找一个界面上根本不存在的按钮。
        button = COOKIE_BUTTON
        out["button"] = button
        if cap_state.get("running"):
            # 抓取器正在等扫码/登录：配置里可能还留着上一次的（游客/过期前）Cookie，
            # cookie_status() 会把它算成 ok。这时必须改报“等待扫码”，否则前端轮询
            # 一眼看到 ok 就收工，登录窗口还没扫码就显示“已保存”，后续登录也不重新接入。
            out["status"] = cc.STATUS_PENDING
            out["state"] = cc.STATUS_LABELS[cc.STATUS_PENDING]
            out["message"] = str(cap_state.get("message") or base["state"])
            out["cookieLen"] = int(cap_state.get("cookieLen") or base["cookieLen"])
        else:
            out["message"] = cc.describe_cookie_status(base, spec.label, button)
            if cap_state.get("browserKept"):
                # 窗口是照主播设置有意留着的，状态里明说一句，免得他以为程序漏关了
                out["message"] = f"{out['message']}（登录窗口已保留，用完自己关掉即可）"
        return out

    # ── 事件 ──
    def _notify(self, source: str, extra: dict[str, Any]) -> None:
        """给界面推一条 cookie 事件（WS），老前端只认 platform/length 两个字段。"""
        if self._publish is None:
            return
        payload = {"type": "cookie", "platform": source}
        payload.update(extra)
        try:
            self._publish(payload)
        except Exception as exc:  # noqa: BLE001 - 广播失败不影响登录结果
            logger.debug(f"广播 cookie 事件失败（忽略）：{exc}")


__all__ = ["PlatformLogin"]
