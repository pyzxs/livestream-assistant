# -*- coding: UTF-8 -*-
"""快手直播采集源：WebSocket 帧（protobuf）+ 弹幕 DOM 双通道。

快手既可以用「快手号」直接拼直播地址（live.kuaishou.com/u/<快手号>），也可以整条粘链接，
所以这里同时认 live_room_id 与 live_url。

弹幕主通道是页面里的 WebSocket（不是 DOM）：参考 Superheroff/kuaishou_websocket 的做法，
只抓弹幕连接，帧是 protobuf。WS 地址来自 `liveroom/websocketinfo` 的 `websocketUrls`：
2026-12 实测是 `wss://livejs-ws.kuaishou.cn/group9` / `wss://livejs.kuaishou.com/group9`，
不再是旧版的 `/websocket`，所以 WS_URL_HINTS 必须同时覆盖 /group、livejs 和 /websocket：

    SocketMessage      { 1: payloadType, 2: compressionType, 3: payload(bytes) }
    payloadType 310 = SC_FEED_PUSH → payload 解成
    SCWebFeedPush      { 1: displayWatchingCount, 2: displayLikeCount,
                         5: commentFeeds, 7: comboCommentFeed, 8: likeFeeds,
                         9: giftFeeds, 11: systemNoticeFeeds, 12: shareFeeds }
    WebCommentFeed     { 1: id, 2: user(SimpleUserInfo), 3: content, 7: showType(2=隐藏) }
    SimpleUserInfo     { 1: principalId, 2: userName, 3: headUrl }

字段号不是猜的：从 kuaishou.proto 编译出来的 kuaishou_pb2.py 里把
FileDescriptorProto 解出来核对过。
"""
from __future__ import annotations

import time
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import ws_capture
from src.utils.sources.protobuf_lite import (
    ProtoError,
    get_all_bytes,
    get_bytes,
    get_int,
    get_str,
    maybe_gunzip,
)
from src.utils.sources.web_base import WebLiveSource

# 快手直播的固定入口，只填号时按这个模板拼地址
LIVE_HOST = "https://live.kuaishou.com"

# ── 协议常量（SocketMessage / SCWebFeedPush / 各 feed 的字段号）──
PAYLOAD_SC_FEED_PUSH = 310
_MSG_PAYLOAD_TYPE = 1
_MSG_COMPRESSION = 2
_MSG_PAYLOAD = 3

# compressionType：UNKNOWN=0 / NONE=1 / GZIP=2 / AES=3。2026-12 线上官方 bundle
# 的帧解码分支正是「3 → AES-128-CBC（sjcl，key/iv 写死在页面 JS 里），2 → gzip」；
# 只认 gzip 时，服务端改用 AES 的推送帧会原样喂给 protobuf、解析失败后静默变成 0 条。
_COMPRESSION_GZIP = 2
_COMPRESSION_AES = 3
_KS_AES_KEY = b"PPbzKKL7NB15leYy"
_KS_AES_IV = b"JRODKJiolJ9xqso0"

_FEED_COMMENTS = 5
_FEED_LIKES = 8
_FEED_GIFTS = 9
_FEED_NOTICES = 11
_FEED_SHARES = 12

_FEED_USER = 2          # comment / like / gift / notice / share 的 user 都在第 2 个字段
_USER_ID = 1
_USER_NAME = 2

_COMMENT_ID = 1
_COMMENT_CONTENT = 3
_COMMENT_SHOW = 7
_SHOW_HIDDEN = 2

_GIFT_ID = 4
_GIFT_BATCH = 7
_GIFT_COMBO = 8
_NOTICE_CONTENT = 4

# 一帧里最多发多少条（likeFeeds 有时一次带上百个「谁赞了」，全播报会刷屏）
MAX_EVENTS_PER_FRAME = 12
# 页面打开后多久还没有弹幕 WebSocket 帧，就提示登录/滑块/无头问题
NO_FRAME_AFTER = 30.0


def kuaishou_url(link: str = "", room: str = "") -> str:
    """把配置里的链接 / 快手号拼成真正要打开的直播地址。

    - 有链接就用链接（原样，不再改写）；
    - 只有号时拼 https://live.kuaishou.com/u/<号>；
    - 号里已经带了域名或路径（老配置把链接存进 live_room_id 过）就当链接用。
    - 两者都没有返回空串，由 web_base 报「未配置直播地址」。
    """
    url = str(link or "").strip()
    if url:
        return url
    key = str(room or "").strip()
    if not key:
        return ""
    if key.startswith(("http://", "https://")):
        return key
    if key.startswith("//"):
        return "https:" + key
    if "/" in key:
        # 没带协议头的老写法：live.kuaishou.com/u/xxx（认域名）或 u/xxx（只认路径）
        head = key.split("/", 1)[0]
        return "https://" + key if "." in head else f"{LIVE_HOST}/{key.lstrip('/')}"
    return f"{LIVE_HOST}/u/{key.lstrip('@')}"


# ────────────────────────── protobuf 帧解析（纯函数，可离线单测） ──────────────────────────

def _feed_item(raw: bytes) -> dict[str, Any]:
    """各 feed 共有的三件套：消息 id / 昵称 / 用户 id。"""
    user = get_bytes(raw, _FEED_USER) or b""
    return {
        "id": get_str(raw, _COMMENT_ID) or "",
        "user": get_str(user, _USER_NAME) or "",
        "user_id": get_str(user, _USER_ID) or "",
    }


def _aes_decrypt_payload(data: bytes) -> bytes:
    """compressionType=3 的 payload → 明文（AES-128-CBC，PKCS#7 填充）。"""
    if not data or len(data) % 16:
        return b""
    try:
        decryptor = Cipher(algorithms.AES(_KS_AES_KEY), modes.CBC(_KS_AES_IV)).decryptor()
        plain = decryptor.update(data) + decryptor.finalize()
    except ValueError:
        return b""
    pad = plain[-1] if plain else 0
    if 1 <= pad <= 16 and plain[-pad:] == bytes([pad]) * pad:
        plain = plain[:-pad]
    return plain


def decode_feed_push(payload: bytes) -> list[dict[str, Any]]:
    """SCWebFeedPush → 归一化记录（type 取 comment / like / gift / notice / share）。"""
    out: list[dict[str, Any]] = []
    for raw in get_all_bytes(payload, _FEED_COMMENTS):
        if not raw:
            continue
        content = (get_str(raw, _COMMENT_CONTENT) or "").strip()
        if not content:
            continue
        if get_int(raw, _COMMENT_SHOW, 0) == _SHOW_HIDDEN:
            continue
        item = _feed_item(raw)
        item.update({"type": "comment", "content": content})
        out.append(item)
    for raw in get_all_bytes(payload, _FEED_LIKES):
        if not raw:
            continue
        item = _feed_item(raw)
        item["type"] = "like"
        out.append(item)
    for raw in get_all_bytes(payload, _FEED_GIFTS):
        if not raw:
            continue
        item = _feed_item(raw)
        item.update(
            {
                "type": "gift",
                "gift_id": get_int(raw, _GIFT_ID, 0),
                "combo": get_int(raw, _GIFT_COMBO, 0) or get_int(raw, _GIFT_BATCH, 0) or 1,
            }
        )
        out.append(item)
    for raw in get_all_bytes(payload, _FEED_SHARES):
        if not raw:
            continue
        item = _feed_item(raw)
        item["type"] = "share"
        out.append(item)
    for raw in get_all_bytes(payload, _FEED_NOTICES):
        if not raw:
            continue
        item = _feed_item(raw)
        item.update({"type": "notice", "content": (get_str(raw, _NOTICE_CONTENT) or "").strip()})
        out.append(item)
    return out


def decode_socket_message(data: bytes) -> list[dict[str, Any]]:
    """一条二进制帧 → 归一化记录；不是推流帧 / 解不开都返回 []。"""
    if not data:
        return []
    try:
        payload_type = get_int(data, _MSG_PAYLOAD_TYPE, 0)
        if payload_type != PAYLOAD_SC_FEED_PUSH:
            return []
        payload = get_bytes(data, _MSG_PAYLOAD) or b""
        compression = get_int(data, _MSG_COMPRESSION, 0)
        if compression == _COMPRESSION_AES:
            payload = _aes_decrypt_payload(payload)
        elif compression == _COMPRESSION_GZIP or payload[:2] == b"\x1f\x8b":
            payload = maybe_gunzip(payload)
        if not payload:
            return []
        return decode_feed_push(payload)
    except ProtoError:
        return []


class KuaishouSource(WebLiveSource):
    """快手（网页采集）。"""

    name = "kuaishou"
    label = "快手（网页采集）"
    CONF_KEY = "kuaishou"
    DEFAULT_INTERVAL = 1.0

    # 线路3：抓页面里的弹幕 socket（DOM 只当兜底）
    WS_CAPTURE = True
    # 2026-12 起 websocketinfo 下发的是 livejs.../groupN；留 /websocket 兼容旧房间
    WS_URL_HINTS = ("/group", "livejs", "/websocket")

    # 快手直播间的弹幕容器（按命中率从高到低，多个选择器一起匹配）
    CHAT_SELECTORS = [
        '[class*="chat-item"]',
        '[class*="chatMessage"]',
        '[class*="comment-item"]',
        '[class*="danmu"]',
    ]

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._force_visible = False
        self._quiet_error = False
        # 下行帧的 (payloadType, compressionType) 计数，排查「有帧没弹幕」时看日志
        self._frame_stats: dict[str, int] = {}
        self._no_event_notified = False

    def _note_ws_url(self, url: Any) -> None:
        """页面 WebSocket 地址：命中的记 info，没命中的 warning（弹幕地址又变了时一眼能看到）。"""
        full = str(url or "").strip()
        if not full:
            return
        shown = full.split("#", 1)[0].split("?", 1)[0]
        if shown in self._ws_urls:
            return
        self._ws_urls.add(shown)
        hints = tuple(str(h).lower() for h in self.WS_URL_HINTS if str(h))
        if any(h in full.lower() for h in hints):
            logger.info(f"{self.label}页面 WebSocket：{shown}")
        else:
            logger.warning(
                f"{self.label}页面有不在抓帧白名单里的 WebSocket：{shown}（弹幕地址可能又变了）"
            )

    def headless(self) -> bool:
        """无头模式 30 秒零帧时，自动改用可见浏览器给用户过滑块/登录。"""
        if self._force_visible:
            return False
        return super().headless()

    def check_quiet(self) -> bool:
        """页面开了却一直没有弹幕 WebSocket 下行帧：先切可见浏览器，再给出结论。"""
        if not self._connected or not self._opened_at:
            return False
        elapsed = time.monotonic() - self._opened_at
        if elapsed < NO_FRAME_AFTER:
            return False
        if self._ws_frames:
            # 有下行帧但一直没解析出事件：只提示一次，把帧类型写进日志（压缩/字段又变了时一眼能看到），
            # 不切浏览器——帧已经通了，换可见浏览器解决不了。
            if not self._ws_events and not self._no_event_notified:
                self._no_event_notified = True
                logger.warning(
                    f"{self.label}已收到 {self._ws_frames} 个 WebSocket 下行帧"
                    f"（payloadType/compression：{self._frame_stats}），但 {elapsed:.0f} 秒内"
                    "没有解析出任何弹幕；如果直播间确实有人说话，请把这条日志发给开发。"
                )
            return False
        self._quiet_error = True
        if not self._force_visible and self.headless():
            self._force_visible = True
            self._connected = False
            self._error = (
                f"{self.label}无头浏览器打开 {elapsed:.0f} 秒仍没收到弹幕 WebSocket 帧，"
                "已自动改用可见浏览器重试一次。如果还没登录，请先点「自动获取Cookie」完成登录，"
                "并在弹出的窗口里完成滑块验证。"
            )
            logger.warning(self._error)
            raise RuntimeError("快手无头浏览器没有弹幕帧，改用可见浏览器重试")
        self._connected = False
        self._error = (
            f"{self.label}页面已打开 {elapsed:.0f} 秒，但还没收到弹幕 WebSocket 帧。"
            "快手网页端现在未登录时通常不会推送弹幕：请先点上方「自动获取Cookie」完成登录，"
            "再重新开始采集；如果窗口里出现滑块验证，请先在窗口里完成验证。"
        )
        logger.warning(self._error)
        return True

    def room_url(self) -> str:
        """直播间链接优先，只填了快手号时按模板拼地址。"""
        conf = self.conf
        return kuaishou_url(
            getattr(conf, "live_url", ""),
            getattr(conf, "live_room_id", ""),
        )

    def parse_ws_frame(self, frame: dict[str, Any]) -> list[LiveEvent]:
        """快手二进制帧 → 事件。

        礼物帧里只有 giftId（没有礼物名），念出来是「送出了礼物 12345」这种噪声，
        所以礼物只计数不播报；系统公告同理（不是观众说的话）。
        """
        if frame.get("dir") == "out":
            return []
        kind, payload = ws_capture.decode_frame(frame)
        if kind != "bytes" or not payload:
            return []
        try:
            frame_key = f"{get_int(payload, _MSG_PAYLOAD_TYPE, 0)}/{get_int(payload, _MSG_COMPRESSION, 0)}"
        except ProtoError:
            frame_key = "?"
        self._frame_stats[frame_key] = self._frame_stats.get(frame_key, 0) + 1
        records = decode_socket_message(payload)
        if not records:
            return []
        if self._error:
            self._error = ""
            self._quiet_error = False
            self._connected = True
            self._no_event_notified = False
            logger.info(f"{self.label}弹幕通道已恢复")
        events: list[LiveEvent] = []
        skipped = 0
        for item in records:
            if len(events) >= MAX_EVENTS_PER_FRAME:
                skipped += 1
                continue
            user = item.get("user") or "观众"
            base = {
                "platform": self.name,
                "channel": "ws",
                "msgId": item.get("id", ""),
                "userId": item.get("user_id", ""),
            }
            if item["type"] == "comment":
                text = item.get("content") or ""
                if not text:
                    continue
                events.append(
                    LiveEvent(
                        kind=ev.CHAT,
                        user=user,
                        content=text,
                        source=self.name,
                        raw={**base, "text": f"{user}：{text}"},
                    )
                )
            elif item["type"] == "like":
                events.append(
                    LiveEvent(
                        kind=ev.LIKE,
                        user=user,
                        source=self.name,
                        raw={**base, "text": f"{user} 点亮了"},
                    )
                )
            elif item["type"] == "share":
                events.append(
                    LiveEvent(
                        kind=ev.SOCIAL,
                        user=user,
                        source=self.name,
                        raw={**base, "text": f"{user} 分享了直播间", "action": "share"},
                    )
                )
        if skipped:
            logger.debug(f"{self.label}本帧 {skipped} 条记录已丢弃（单帧上限 {MAX_EVENTS_PER_FRAME}）")
        return events
