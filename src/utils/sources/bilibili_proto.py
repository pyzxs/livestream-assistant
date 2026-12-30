# -*- coding: UTF-8 -*-
"""B站（bilibili）直播弹幕采集：走官方 web 弹幕 WebSocket 协议，免 Cookie 也能听。

链路（协议流程参考 cyber-xiaoya-danmaku-main 的 bilibili_client.py，AGPL-3.0，
作者天工开帧；这里按本项目的 asyncio 结构重写，不复制其代码）：

    room_init 拿真实房间号 + 开播状态
      → WBI 签名的 getDanmuInfo 拿 token / host_list
      → wss://{host}/sub 连上，op=7 鉴权（protover=2, zlib）
      → op=5 收命令流，op=3 心跳回包带人气值
      → 归一化成 LiveEvent 交给上层（事件种类与网页采集源完全一致）

要点（踩过的坑都写在注释里）：
  * 鉴权里的 uid 必须和 token 同源：一律问 nav 接口要 mid，
    Cookie 里的 DedeUserID 不能直接用——SESSDATA 失效后服务端按游客发 token，
    这时再报登录 uid 会被立刻踢下线，表现为「连上→鉴权→断开」死循环。
  * 未开播时服务端会立刻关连接，所以没开播就只低频（60 秒）探活，不反复握手。
  * 全程只依赖 httpx + websockets（都已是主依赖），不需要浏览器。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import struct
import time
import zlib
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from loguru import logger

from src.config.settings import normalize_bilibili_mode
from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources.base import Handler, LiveSource
from src.utils.sources.protobuf_lite import ProtoError, parse_fields

# ── 协议常量 ──
OP_HEARTBEAT = 2
OP_HEARTBEAT_REPLY = 3
OP_MESSAGE = 5
OP_AUTH = 7
OP_AUTH_REPLY = 8
HEADER_LEN = 16
PROTOVER_ZLIB = 2
HEARTBEAT_BODY = b"[object Object]"
# 大航海等级：1 总督 / 2 提督 / 3 舰长
GUARD_NAMES = {1: "总督", 2: "提督", 3: "舰长"}

# ── 接口 ──
API_ROOM_INIT = "https://api.live.bilibili.com/room/v1/Room/room_init"
API_DANMU_INFO = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"
API_TICKET = "https://api.bilibili.com/bapis/bilibili.api.ticket.v1.Ticket/GenWebTicket"
API_NAV = "https://api.bilibili.com/x/web-interface/nav"
HOME_URL = "https://www.bilibili.com/"
REFERER = "https://live.bilibili.com/"
DEFAULT_HOST = "broadcastlv.chat.bilibili.com"
DEFAULT_PORT = 443
WS_PATH = "/sub"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
# GenWebTicket 的固定 key（B站前端写死，见 cyber-xiaoya-danmaku-main/bilibili_client.py）
BOOT_KEY = b"XgwSnGZ1p"
# WBI 混淆表（同样来自 B站前端，协议文档见参考项目 docs-ref/wbi.md）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

# ── 运行参数 ──
HEARTBEAT_SECONDS = 30.0        # 官方要求 30 秒一次心跳
STALE_SECONDS = 90.0            # 这么久没收到任何帧就认为连接已死（3 个心跳周期）
MAX_HOST_TRIES = 3              # getDanmuInfo 会下发多个接入点，第一个不通就换下一个
COMBO_WAIT_SECONDS = 1.5        # 礼物连击静默这么久就结算一次
OFFLINE_POLL_SECONDS = 60.0     # 未开播时的低频探活
RETRY_SECONDS = 15.0            # 会话断开后的重连间隔
BACKOFF_STEPS = (5.0, 10.0, 30.0)
HTTP_TIMEOUT = 10.0
OPEN_TIMEOUT = 15.0
MAX_WS_SIZE = 16 * 1024 * 1024
BOOT_TTL = 2 * 24 * 3600.0      # 票据 + WBI 密钥缓存 2 天
NAV_TTL = 300.0                 # 登录态探测缓存 5 分钟
DEDUPE_SECONDS = 4.0            # 同一条事件（舰长购买/上舰提示）去重窗口

# 明确不关心的命令：出现得非常频繁，全部记账会把日志和状态撑爆
IGNORED_COMMANDS = frozenset({
    "ONLINE_RANK_COUNT", "ONLINE_RANK_V2", "ONLINE_RANK_V3", "ONLINE_RANK_TOP3",
    "HOT_RANK_CHANGED", "HOT_RANK_CHANGED_V2", "ROOM_REAL_TIME_MESSAGE_UPDATE",
    "STOP_LIVE_ROOM_LIST", "ROOM_CHANGE", "NOTICE_MSG", "WIDGET_BANNER",
    "ENTRY_EFFECT", "COMBO_END", "WATCHED_CHANGE",
    "POPULARITY_RED_POCKET_NEW", "POPULARITY_RED_POCKET_START",
    "POPULARITY_RED_POCKET_WINNER_LIST", "LIKE_INFO_V3_UPDATE",
    "LIKE_INFO_V3_NOTICE", "HOT_BUY_NUM", "RANK_CHANGED_V2",
})

_ROOM_IN_URL = re.compile(r"live\.bilibili\.com/(?:h5/|blanc/)?(\d{2,})", re.I)
_ROOM_IN_QUERY = re.compile(r"[?&](?:room_?id|id)=(\d+)", re.I)
_ANY_DIGITS = re.compile(r"(\d{2,})")
_KEY_IN_URL = re.compile(r"([0-9a-f]{32})\.\w+")


# ────────────────────────── 纯函数（可离线单测） ──────────────────────────

def parse_room_input(value: Any) -> str:
    """把「直播间链接 / 纯房间号 / 带参数的地址」统一成房间号字符串，认不出来返回空。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        return raw
    for pattern in (_ROOM_IN_URL, _ROOM_IN_QUERY):
        found = pattern.search(raw)
        if found:
            return found.group(1)
    found = _ANY_DIGITS.search(raw)
    return found.group(1) if found else ""


def pack_frame(op: int, body: bytes, protover: int = 1, seq: int = 1) -> bytes:
    """弹幕协议头：total(4) headerLen(2) protover(2) op(4) seq(4)，大端。"""
    return struct.pack(">IHHII", len(body) + HEADER_LEN, HEADER_LEN, protover, op, seq) + body


def unpack_frame(raw: bytes) -> tuple[int, int, bytes] | None:
    """拆一个外层帧，返回 (op, protover, payload)；帧不完整返回 None。"""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < HEADER_LEN:
        return None
    total, hlen, protover, op, _seq = struct.unpack(">IHHII", bytes(raw[:HEADER_LEN]))
    if hlen < HEADER_LEN or total < hlen or total > len(raw):
        return None
    return op, protover, bytes(raw[hlen:total])


def decode_messages(payload: bytes, protover: int) -> list[tuple[str, dict[str, Any]]]:
    """把 op=5 的 payload 拆成 [(cmd, data)]；protover=2 先 zlib 解压。

    zlib 解开后是一串**连续**的子包，每个子包一个 JSON（偶尔一个子包是数组），
    必须按子包头里的 total 逐段切，不能简单 split。
    """
    body = payload
    if protover == PROTOVER_ZLIB:
        try:
            body = zlib.decompress(payload)
        except zlib.error:
            return []
    elif protover not in (0, 1):
        # brotli(3) 没接：鉴权里已经明确只要 protover=2，正常不会走到这里
        return []

    out: list[tuple[str, dict[str, Any]]] = []
    off = 0
    size = len(body)
    while off + HEADER_LEN <= size:
        total, hlen, _pv, _op, _seq = struct.unpack(">IHHII", body[off:off + HEADER_LEN])
        if total < HEADER_LEN or hlen < HEADER_LEN or off + total > size:
            break
        chunk = body[off + hlen:off + total]
        off += total
        if not chunk:
            continue
        try:
            item = json.loads(chunk.decode("utf-8", "ignore"))
        except Exception:
            continue
        for one in (item if isinstance(item, list) else [item]):
            if isinstance(one, dict) and one.get("cmd"):
                out.append((str(one["cmd"]), one))
    return out


def wbi_mixin(img_key: str, sub_key: str) -> str:
    """WBI 密钥：img_key+sub_key 按混淆表重排后取前 32 位。"""
    raw = f"{img_key}{sub_key}"
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]


def wbi_sign(params: dict[str, Any], mixin: str, now: float | None = None) -> dict[str, str]:
    """WBI 签名：先把值里的 !'()* 去掉，再按 key 排序 urlencode，拼 mixin 取 md5。"""
    signed = {str(k): re.sub(r"[!'()*]", "", str(v)) for k, v in (params or {}).items()}
    signed["wts"] = str(int(now if now is not None else time.time()))
    query = urlencode(sorted(signed.items()), quote_via=quote)
    signed["w_rid"] = hashlib.md5(f"{query}{mixin}".encode("utf-8")).hexdigest()
    return signed


def wbi_key_from_url(url: Any) -> str:
    """从 wbi_img 的图片地址里抠出 32 位 key，抠不到返回空。"""
    text = str(url or "")
    found = _KEY_IN_URL.search(text)
    return found.group(1) if found else ""


def _b64(text: Any) -> bytes:
    if not text:
        return b""
    try:
        return base64.b64decode(str(text), validate=False)
    except Exception:
        return b""


def parse_gift_v2(pb: Any) -> str:
    """新版礼物命令（SEND_GIFT_V2）只带 base64 protobuf，field 2 是送礼人昵称。"""
    raw = _b64(pb)
    if not raw:
        return ""
    try:
        fields = parse_fields(raw)
    except ProtoError:
        return ""
    for no, wire, value in fields:
        if no == 2 and wire == 2:
            return value.decode("utf-8", "ignore").rstrip("*＊")  # type: ignore[union-attr]
    return ""


def parse_interact_v2(pb: Any) -> dict[str, Any]:
    """新版进场/关注命令（INTERACT_WORD_V2）的 protobuf：field2 昵称、5 类型、6 来源房间、9.3 未打码昵称。"""
    out: dict[str, Any] = {"uname": "", "real": "", "msg_type": 0, "room": 0}
    raw = _b64(pb)
    if not raw:
        return out
    try:
        fields = parse_fields(raw)
    except ProtoError:
        return out
    for no, wire, value in fields:
        if no == 2 and wire == 2:
            out["uname"] = value.decode("utf-8", "ignore")  # type: ignore[union-attr]
        elif no == 5 and wire == 0:
            out["msg_type"] = int(value)  # type: ignore[arg-type]
        elif no == 6 and wire == 0:
            out["room"] = int(value)  # type: ignore[arg-type]
        elif no == 9 and wire == 2:
            try:
                for s_no, s_wire, s_val in parse_fields(value):  # type: ignore[arg-type]
                    if s_no == 3 and s_wire == 2:
                        out["real"] = s_val.decode("utf-8", "ignore")  # type: ignore[union-attr]
            except ProtoError:
                pass
    return out


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clean_nick(name: Any) -> str:
    return str(name or "").rstrip("*＊").strip()


def _describe_error(label: str, exc: BaseException) -> str:
    """协议源的错误翻译：网络层的错说人话，其余的带上原始信息。"""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout)):
        return f"{label}采集失败：连不上 B站接口（{exc}），请检查网络或代理"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"{label}采集失败：B站接口返回 HTTP {exc.response.status_code}"
    return f"{label}采集失败：{exc}"
