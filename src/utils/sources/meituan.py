# -*- coding: UTF-8 -*-
"""美团直播采集源：按界面「通信方式」选的三条通道之一采集（pike / browser / pullmsg）。

2026-12 实测：美团直播真正的实时弹幕不来自免登录 HTTP 接口的 messageVO.msgs——
对直播中的房间反复请求 livestudiobaseinfo.bin，该字段经常是空的；实时消息走
pike IM，H5 页面把它渲染成 .message-item（昵称 .name / 正文 .content）。

通信方式（sources.meituan.listen_mode，配置层会把老 web/visible 迁移掉）：
  * pike（默认）：pike 直连，不启浏览器。livegeneralinfo.bin 拿 alias/chatRoomId，
    连 pike WebSocket 登录、入房、拉消息（协议与签名在 utils/sources/meituan_pike.py）；
  * browser：浏览器打开 H5 观看页，同时抓 pike WebSocket 帧（parse_ws_frame）和读 DOM；
  * pullmsg：H5 自己的 HTTP 轮询兜底接口，15 秒零弹幕就抛错重试。

选择哪条就只走哪条，失败由外层退避重试，不再静默切别的通道；老的 web/visible
在配置层分别迁移成 pike / browser（visible 会把 headless 设为 False）。
liveinfo.bin 只用来判断是否真的在直播：H5 枚举 1=预告、2=直播或回放、3=已结束，
status=2 还要 remainTime/endTime 未过期才算直播；否则直接写 error 并等待开播，
不拿历史弹幕冒充实时弹幕。旧的 _poll_api() 仅留作离线回归。
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from typing import Any

import httpx
from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import meituan_pike
from src.utils.sources.web_base import (
    MAX_LINES_PER_POLL,
    USER_AGENT,
    WebLiveSource,
    _normalize,
)

LIVE_URL_TEMPLATE = "https://live.meituan.com/{live_id}"
# H5 观看页：真实弹幕由页面里的 pike IM 渲染成 .message-item，只有打开它才能收到
VIEWER_URL_TEMPLATE = (
    "https://g.meituan.com/app/business-live-broadcast/live-detail-new.html"
    "?liveid={live_id}&notitlebar=1&page_source=livestream_share"
)

# ── 官方接口 ──
API_STUDIO = "https://i.meituan.com/mapi/dzu/live/livestudiobaseinfo.bin"
# 只读直播状态（H5 口径：1=预告/未开播，2=直播/回放，3=已结束，-1=未知）
API_LIVE_INFO = "https://i.meituan.com/mapi/dzu/live/liveinfo.bin"
# 直播中的 alias / chatRoomId 在这里（pike 登录和 pullmsg 都要用；liveinfo 里没有）
API_LIVE_GENERAL = "https://i.meituan.com/mapi/dzu/live/livegeneralinfo.bin"
# pike 断线时 H5 自己用的兜底轮询接口
API_PULL_MSG = "https://i.meituan.com/mapi/dzu/live/pullmsg"
# 历史消息（只做基线/排障；H5 在没有初始 messageVO.msgs 时用它补历史）
API_HISTORY = "https://i.meituan.com/mapi/dzu/live/livehismsg.bin"
WAIT_LIVE_SECONDS = 10.0   # 未开播 / 已结束时隔多久再查一次状态
PULLMSG_ATTEMPT_SECONDS = 15.0  # pike 直连失败后，pullmsg 最多试多久再退回浏览器
PULLMSG_INTERVAL = 1.0
# sharekey 是美团 H5 端写死的公开常量（参考 markadc/meituan-live）
API_BASE_PARAMS = {
    "platform": "2",
    "appid": "10",
    "inapp": "false",
    "sharekey": "B3053BB78F172E06BEA628B879C4FDC7",
    "access_source": "",
    "invokeApp": "",
    "yodaReady": "h5",
    "csecplatform": "4",
    "csecversion": "2.4.0",
}
API_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://live.meituan.com/",
    "Accept": "application/json, text/plain, */*",
}
HTTP_TIMEOUT = 10.0
SEEN_IDS = 300          # 记住最近多少条 commentId 用于跨轮去重
MAX_CONTENT = 300

_LIVE_ID_QUERY = re.compile(r"[?&](?:live_?id|liveId|feed_?id)=([A-Za-z0-9_-]+)", re.I)
_LIVE_ID_PATH = re.compile(r"live\.meituan\.com/(?:live/)?([A-Za-z0-9_-]{4,})", re.I)
_MESSAGE_KEYS = ("msgs", "messageList", "messages")


def _id_from_link(link: str) -> str:
    raw = str(link or "").strip()
    if not raw:
        return ""
    match = _LIVE_ID_QUERY.search(raw)
    if match:
        return match.group(1)
    match = _LIVE_ID_PATH.search(raw)
    if match:
        return match.group(1)
    return ""


def meituan_live_id(live_id: str = "", link: str = "") -> str:
    """从「直播 ID」或「直播间链接」里拿到接口要的 liveid，认不出返回空串。"""
    raw = str(live_id or "").strip().lstrip("/")
    if raw and not raw.startswith(("http://", "https://")):
        return raw
    return _id_from_link(raw or link)


def live_id_from_location(location: str) -> str:
    """从短链跳转的 Location 里取 liveid（dpurl.cn 短链会 302 到带 liveid 的地址）。"""
    raw = str(location or "")
    match = re.search(r"[?&](?:live_?id|liveId)=([A-Za-z0-9_-]+)", raw, re.I)
    return match.group(1) if match else ""


def meituan_viewer_url(live_id: str) -> str:
    """美团 H5 观看页地址（短链解析后 / 只填直播 ID 时都用它）。"""
    return VIEWER_URL_TEMPLATE.format(live_id=str(live_id or "").strip())


def _live_box(payload: Any) -> dict[str, Any] | None:
    """状态字段所在的对象：liveinfo 在 data，livestudiobaseinfo 在 liveInfoVo。"""
    if not isinstance(payload, dict):
        return None
    info = payload.get("liveInfoVo")
    if isinstance(info, dict):
        return info
    data = payload.get("data")
    if isinstance(data, dict):
        return data
    return payload


def meituan_live_status(payload: Any) -> int | None:
    """从 liveinfo.bin 或 livestudiobaseinfo.bin 的响应里读状态。

    美团 H5 的枚举（live-detail-new.js）：BLANK=-1、NOT_START=1（预告/未开播）、
    ISLIVING=2（直播或回放）、END=3（已结束）。
    """
    box = _live_box(payload)
    if box is None:
        return None
    value = box.get("liveStatus")
    if value is None:
        value = box.get("status")
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def meituan_is_living(payload: Any, now_ms: int | float | None = None) -> bool:
    """是否真的在直播：status=2 且还没到结束时间。

    坑：已结束但还能看回放的房间也一直是 status=2（H5 仍走 Living 组件），
    只看 status 会把回放当直播。remainTime（接口直接给）或 endTime 才区分得开。
    """
    if meituan_live_status(payload) != 2:
        return False
    box = _live_box(payload) or {}
    remain = box.get("remainTime")
    if isinstance(remain, (int, float)) and not isinstance(remain, bool):
        return remain > 0
    end = box.get("endTime")
    if isinstance(end, (int, float)) and not isinstance(end, bool) and end > 0:
        now = time.time() * 1000 if now_ms is None else now_ms
        return end > now
    # 没有任何时间信息时按 H5 语义当作直播中（宁可开浏览器，也不漏掉真直播）
    return True


def _not_live_message(status: int | None) -> str:
    """未直播时给主播看的原因（别让他们对着「已连接、零弹幕」干等）。"""
    if status == 1:
        return (
            "直播间还没开播（当前是预告/预约），还没有实时弹幕；"
            "等开播后再点开始监听（美团每次开播都会生成新的直播 ID）"
        )
    if status == 2:
        return (
            "直播间已结束，当前只能看回放，回放没有实时弹幕；"
            "请换成正在直播的那场链接（美团每次开播都会生成新的直播 ID）"
        )
    if status in (3, 5):
        return (
            "直播间已结束，没有实时弹幕；"
            "请换成正在直播的那场链接（美团每次开播都会生成新的直播 ID）"
        )
    if status in (0, -1):
        return "这个直播 ID 不存在或还没开播，暂时没有弹幕；请确认贴的是正在直播的那场链接"
    return f"直播间当前未在直播（状态 {status}），没有实时弹幕；请换成正在直播的那场的链接"


def _find_messages(node: Any, depth: int = 0) -> list[Any]:
    """在响应里找消息数组（响应外层偶尔包一层 data，不写死路径）。"""
    if depth > 5:
        return []
    if isinstance(node, dict):
        for key in _MESSAGE_KEYS:
            value = node.get(key)
            if isinstance(value, list):
                return value
        for value in node.values():
            found = _find_messages(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_messages(item, depth + 1)
            if found:
                return found
    return []


def _msg_record(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    user_box = raw.get("imUserDTO") or raw.get("imUserDto") or {}
    msg_box = raw.get("imMsgDTO") or raw.get("imMsgDto") or {}
    if not isinstance(user_box, dict) or not isinstance(msg_box, dict):
        return None
    content = " ".join(str(msg_box.get("content") or "").split())
    if not content:
        return None
    return {
        "id": str(msg_box.get("commentId") or "").strip(),
        "user": str(user_box.get("userName") or "").strip(),
        "user_id": str(user_box.get("userId") or "").strip(),
        "content": content[:MAX_CONTENT],
    }


def meituan_messages(payload: Any) -> list[dict[str, str]]:
    """接口响应 → 归一化弹幕列表（没有 msgs 就返回空）。"""
    out: list[dict[str, str]] = []
    for raw in _find_messages(payload):
        record = _msg_record(raw)
        if record is not None:
            out.append(record)
    return out


class MeituanSource(WebLiveSource):
    """美团直播（H5 观看页 DOM 采集 + 官方接口判直播状态）。"""

    name = "meituan"
    label = "美团直播（网页采集）"
    CONF_KEY = "meituan"

    # 线路3：浏览器页面内的 pike WebSocket 帧（DOM 之外的第二条浏览器通道）
    WS_CAPTURE = True
    WS_URL_HINTS = ("pike", "live", "sankuai")

    # 真实弹幕节点是 .message-item（模板见 H5 的 msg-item 组件）；
    # 旧选择器只剩 .comment/.msg-item，抓不到任何 DOM 弹幕。
    CHAT_SELECTORS = [
        ".message-item",
        '[class*="comment-item"]',
        '[class*="comment"]',
        '[class*="msg-item"]',
    ]

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._resolved_live_id = ""
        self._quiet_error = False   # 未直播的提示不能被每轮 DOM 轮询清掉
        self._dom_primed = False    # 首轮 DOM 只建基线，历史弹幕不播报
        self._channel = ""          # pike / pullmsg / browser，status() 里给排查用
        self._history_ids: set[str] = set()  # 历史消息 id：pike 若回放旧消息，按 id 扔掉
        self._pike_state: dict[str, Any] = {}  # pike 跨帧状态（点赞累计值）

    async def prepare_url(self, url: str) -> tuple[str, str]:
        """短链（dpurl.cn / 美团分享链）先解析出 liveid；解析失败也不报错。"""
        fixed, note = await super().prepare_url(url)
        if self.api_live_id():
            return fixed, note
        if "dpurl.cn" not in (url or "").lower() and "meituan.com" not in (url or "").lower():
            return fixed, note
        live_id = await self._resolve_short_link(url)
        if not live_id:
            return fixed, note
        self._resolved_live_id = live_id
        extra = f"短链已解析出 liveid={live_id}，改用直播间观看页采集"
        return fixed, f"{note}；{extra}" if note else extra

    async def _resolve_short_link(self, url: str) -> str:
        """跟随最多 3 次 302，从 Location 里取 liveid；失败返回空串。"""
        current = url
        try:
            async with httpx.AsyncClient(
                timeout=HTTP_TIMEOUT, headers=API_HEADERS, follow_redirects=False
            ) as client:
                for _ in range(3):
                    response = await client.get(current)
                    location = response.headers.get("location") or ""
                    live_id = live_id_from_location(location)
                    if live_id:
                        return live_id
                    if not location:
                        break
                    current = location
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}解析短链失败（忽略）：{exc}")
        return ""

    def room_url(self) -> str:
        """优先 live_url；只填了 live_id 时按官方直播页格式拼一个地址。"""
        conf = self.conf
        url = (getattr(conf, "live_url", "") or "").strip()
        if url:
            return url
        live_id = meituan_live_id(getattr(conf, "live_id", ""), "")
        if not live_id:
            return ""
        return LIVE_URL_TEMPLATE.format(live_id=live_id)

    def api_live_id(self) -> str:
        """直播间 liveid（短链解析结果优先）。"""
        if self._resolved_live_id:
            return self._resolved_live_id
        conf = self.conf
        return meituan_live_id(
            getattr(conf, "live_id", ""),
            getattr(conf, "live_url", ""),
        )

    def browser_url(self) -> str:
        """浏览器真正打开的地址：live.meituan.com/<id> 与 dpurl.cn 短链换成 H5 观看页。

        H5 观看页才会连 pike IM 并把弹幕渲染成 .message-item；老的
        https://live.meituan.com/<id> 实测是 404。用户贴的 g.meituan.com 分享链接原样使用。
        """
        url = (self._url or self.room_url() or "").strip()
        live_id = self.api_live_id()
        low = url.lower()
        if live_id and (
            not url
            or "live.meituan.com" in low
            or "dpurl.cn" in low
        ):
            return meituan_viewer_url(live_id)
        return url

    async def _fetch_live_payload(self, live_id: str) -> dict[str, Any] | None:
        """查直播状态响应；网络/接口异常返回 None，按「状态未知」继续开浏览器。"""
        params = dict(API_BASE_PARAMS)
        params["liveid"] = live_id
        try:
            async with httpx.AsyncClient(
                timeout=HTTP_TIMEOUT, headers=API_HEADERS, follow_redirects=True
            ) as client:
                response = await client.get(API_LIVE_INFO, params=params)
            if response.status_code != 200:
                logger.debug(f"{self.label}查直播状态失败：HTTP {response.status_code}")
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else None
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}查直播状态失败（忽略）：{exc}")
            return None

    async def _fetch_live_general(self, live_id: str) -> dict[str, Any] | None:
        """取直播中的 alias / chatRoomId（pike 直连登录与 pullmsg 都依赖它）。"""
        params = dict(API_BASE_PARAMS)
        params.update({"liveid": live_id, "version": "2"})
        try:
            async with httpx.AsyncClient(
                timeout=HTTP_TIMEOUT, headers=API_HEADERS, follow_redirects=True
            ) as client:
                response = await client.get(API_LIVE_GENERAL, params=params)
            if response.status_code != 200:
                logger.debug(f"{self.label}取直播间信息失败：HTTP {response.status_code}")
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else None
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}取直播间信息失败（忽略）：{exc}")
            return None

    async def _fetch_history_ids(self, live_id: str) -> set[str]:
        """livehismsg.bin 只取历史 message id 当基线；接口失败就当空集。"""
        params = dict(API_BASE_PARAMS)
        params["liveid"] = live_id
        try:
            async with httpx.AsyncClient(
                timeout=HTTP_TIMEOUT, headers=API_HEADERS, follow_redirects=True
            ) as client:
                response = await client.get(API_HISTORY, params=params)
            if response.status_code != 200:
                return set()
            records = meituan_messages(response.json())
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}取历史弹幕失败（忽略）：{exc}")
            return set()
        ids = {record["id"] for record in records if record.get("id")}
        if ids:
            logger.debug(f"{self.label}历史弹幕基线 {len(ids)} 条（liveid={live_id}）")
        return ids

    def _is_history_event(self, event: LiveEvent) -> bool:
        """pike / WS 帧里回放了历史接口里已经有的聊天消息时返回 True。"""
        if event.kind != ev.CHAT:
            return False
        msg_id = str((event.raw or {}).get("msgId") or "")
        return bool(msg_id and msg_id in self._history_ids)

    async def _fetch_studio_payload(self, live_id: str) -> dict[str, Any] | None:
        """备用：livegeneralinfo 取不到 alias/chatRoomId 时，从工作室接口捞一份。"""
        params = dict(API_BASE_PARAMS)
        params.update({"liveid": live_id, "anchorId": "0"})
        try:
            async with httpx.AsyncClient(
                timeout=HTTP_TIMEOUT, headers=API_HEADERS, follow_redirects=True
            ) as client:
                response = await client.get(API_STUDIO, params=params)
            if response.status_code != 200:
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else None
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label}取工作室信息失败（忽略）：{exc}")
            return None

    async def _wait_for_live(self, status: int | None) -> None:
        """直播间不在直播：把结论写进状态（界面「已连接、零弹幕」的假象必须去掉）。"""
        message = f"{self.label}：{_not_live_message(status)}"
        self._connected = False
        self._quiet_error = True
        if self._error != message:
            self._error = message
            logger.warning(message)
        await asyncio.sleep(WAIT_LIVE_SECONDS)

    def selected_mode(self) -> str:
        """界面「通信方式」选的通道：pike / browser / pullmsg；老 web/visible 兜底迁移。"""
        raw = (self.listen_mode() or "").strip().lower()
        if raw == "web":
            return "pike"
        if raw == "visible":
            return "browser"
        if raw in ("pike", "browser", "pullmsg"):
            return raw
        return "pike"

    async def _collect(self) -> None:
        """按界面选的通信通道采集：pike 直连 / 浏览器（pike 帧 + DOM）/ pullmsg。

        注意：不能再用 livestudiobaseinfo 当弹幕通道——2026-12 实测正在直播的房间
        messageVO.msgs 常为空，实时消息只通过 pike IM 下发。选择哪条就只走哪条，
        失败由外层退避重试，不再偷偷切到别的通道（界面上的「通信方式」必须可信）。
        """
        live_id = self.api_live_id()
        if live_id:
            payload = await self._fetch_live_payload(live_id)
            status = meituan_live_status(payload)
            if payload is not None and status is not None and not meituan_is_living(payload):
                await self._wait_for_live(status)
                return
            if meituan_is_living(payload):
                self._quiet_error = False
                if self._error:
                    self._error = ""
                    logger.info(f"{self.label}直播间已开播，开始采集（liveid={live_id}）")
        mode = self.selected_mode()
        general = await self._fetch_live_general(live_id) if live_id else None
        alias = str((general or {}).get("alias") or "").strip()
        chat_room_id = (general or {}).get("chatRoomId") or ""
        if live_id and (not alias or not chat_room_id):
            # H5 用 livegeneralinfo 的 alias；它被风控时退回工作室接口的 alias/chatroomId
            studio = await self._fetch_studio_payload(live_id)
            if studio:
                alias = alias or str(studio.get("alias") or "").strip()
                info = studio.get("liveInfoVo")
                if not chat_room_id and isinstance(info, dict):
                    chat_room_id = info.get("chatroomId") or ""
        self._history_ids = await self._fetch_history_ids(live_id) if live_id else set()
        self._pike_state = {}
        like_num = (general or {}).get("likeNum")
        if like_num not in (None, ""):
            try:
                self._pike_state["like_count"] = int(float(str(like_num)))
            except (TypeError, ValueError):
                pass
        if mode == "pike":
            self._channel = "pike"
            if not (live_id and alias and chat_room_id):
                raise RuntimeError(
                    f"{self.label}pike 直连缺少直播间信息（liveid={live_id or '空'}、"
                    f"alias={alias or '空'}、chatRoomId={chat_room_id or '空'}），"
                    "请确认直播间正在直播；也可以在通信方式里改选浏览器"
                )
            await self._collect_pike(live_id, alias, chat_room_id)
            return
        if mode == "pullmsg":
            self._channel = "pullmsg"
            if not chat_room_id:
                raise RuntimeError(
                    f"{self.label}pullmsg 缺少 chatRoomId（liveid={live_id or '空'}），"
                    "请确认直播间正在直播；也可以在通信方式里改选 pike 或浏览器"
                )
            await self._collect_pullmsg(chat_room_id, live_id)
            return
        self._channel = "browser"
        url = self.browser_url()
        if url:
            self._url = url
        self._dom_primed = False
        await super()._collect()

    async def _on_pike_ready(self) -> None:
        """pike 登录 + 入房成功，界面显示已连接。"""
        self._channel = "pike"
        self._connected = True
        self._quiet_error = False
        if self._error:
            self._error = ""
            logger.info(f"{self.label} pike 直连已恢复")

    async def _collect_pike(self, live_id: str, alias: str, chat_room_id: Any) -> None:
        """pike 直连（无需浏览器）；连接结束/全节点失败抛异常给外层退避重试。"""
        async for events in meituan_pike.stream_pike_events(
            alias,
            chat_room_id,
            live_id,
            source=self.name,
            label=self.label,
            on_ready=self._on_pike_ready,
            state=self._pike_state,
        ):
            self._polls += 1
            for event in events:
                if self._is_history_event(event):
                    self._deduped += 1
                    continue
                await self.emit(event)
        raise RuntimeError("pike 直连已断开")

    async def _collect_pullmsg(self, chat_room_id: Any, live_id: str) -> None:
        """H5 的 pullmsg 轮询：一段时间内毫无弹幕就抛错，由外层退避重试。

        注意：首轮当作基线不播报；只有真的收到过新弹幕才无限轮询。
        """
        params = dict(API_BASE_PARAMS)
        params.update(
            {
                "chatRoomId": str(chat_room_id),
                "anchor": "false",
                "lastMsgTimestamp": str(int(time.time() * 1000)),
            }
        )
        # 美团 pullmsg 匿名可取（H5 不登录也在轮询这个接口），不带 Cookie
        headers = dict(API_HEADERS)
        deadline = time.monotonic() + PULLMSG_ATTEMPT_SECONDS
        baseline = True
        got_any = False
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT, headers=headers, follow_redirects=True
        ) as client:
            while True:
                response = await client.get(API_PULL_MSG, params=params)
                if response.status_code != 200:
                    raise RuntimeError(f"pullmsg 返回 HTTP {response.status_code}")
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise RuntimeError("pullmsg 返回的不是 JSON") from exc
                if not isinstance(payload, dict):
                    raise RuntimeError("pullmsg 响应格式不认识")
                if payload.get("code") not in (0, "0", 200, "200"):
                    raise RuntimeError(f"pullmsg 返回 code={payload.get('code')} {str(payload.get('msg'))[:80]}")
                stamp = payload.get("lastMsgTimestamp")
                if stamp not in (None, ""):
                    params["lastMsgTimestamp"] = str(stamp)
                messages = meituan_pike.extract_pike_messages(payload)
                if baseline:
                    baseline = False
                    # 基线消息不播报，但仍喂给转换器更新累计赞数等跨帧状态。
                    for message in messages:
                        meituan_pike.pike_message_to_events(
                            message,
                            source=self.name,
                            channel="pullmsg",
                            state=self._pike_state,
                        )
                    if messages:
                        logger.info(
                            f"{self.label}pullmsg 已连上（chatRoomId={chat_room_id}），"
                            f"{len(messages)} 条历史消息只做基线不播报"
                        )
                else:
                    for message in messages:
                        for event in meituan_pike.pike_message_to_events(
                            message,
                            source=self.name,
                            channel="pullmsg",
                            state=self._pike_state,
                        ):
                            got_any = True
                            await self.emit(event)
                if got_any:
                    self._channel = "pullmsg"
                    self._connected = True
                    self._quiet_error = False
                    deadline = float("inf")
                if time.monotonic() > deadline:
                    raise RuntimeError("pullmsg 试了 15 秒没有收到任何弹幕")
                self._polls += 1
                await asyncio.sleep(PULLMSG_INTERVAL)

    def _evaluate_script(self) -> str:
        """美团 H5 的弹幕节点是 .message-item，昵称与正文分别在 .name / .content。"""
        window = MAX_LINES_PER_POLL * 3
        return (
            "() => {"
            "  try {"
            "    const nodes = document.querySelectorAll('.message-item');"
            "    const out = [];"
            f"    for (const el of Array.from(nodes).slice(-{window})) {{"
            "      const nameEl = el.querySelector('.name');"
            "      const contentEl = el.querySelector('.content');"
            "      const name = nameEl ? (nameEl.innerText || nameEl.textContent || '').trim().replace(/[:：]+$/, '').trim() : '';"
            "      const content = contentEl ? (contentEl.innerText || contentEl.textContent || '').trim() : '';"
            "      let text = '';"
            "      if (name && content) { text = name + '：' + content; }"
            "      else if (content) { text = content; }"
            "      else { text = (el.innerText || el.textContent || '').trim(); }"
            "      if (text) { out.push(text); }"
            "    }"
            f"    return out.slice(-{window});"
            "  } catch (err) { return []; }"
            "}"
        )

    async def _dispatch(self, lines: list[Any]) -> None:
        """首轮 DOM 只把页面上已有的消息记进去重，不当作新弹幕播报。"""
        if not self._dom_primed:
            self._dom_primed = True
            kept = 0
            for raw in lines:
                text = _normalize(raw)
                if text:
                    self._is_seen(text)
                    kept += 1
            if kept:
                logger.info(f"{self.label}首轮只建基线：{kept} 条已有弹幕不播报")
            return
        await super()._dispatch(lines)

    def parse_ws_frame(self, frame: dict[str, Any]) -> list[LiveEvent]:
        """浏览器抓到的 pike WebSocket 帧 → 事件（与直连共用解析）。"""
        if frame.get("dir") != "in":
            return []
        packet = meituan_pike.parse_pike_frame(frame.get("text"))
        if packet is None:
            return []
        command, data = packet
        if command != 16:
            return []
        events: list[LiveEvent] = []
        for message in meituan_pike.extract_pike_messages(data):
            for event in meituan_pike.pike_message_to_events(
                message,
                source=self.name,
                channel="ws",
                state=self._pike_state,
            ):
                if not self._is_history_event(event):
                    events.append(event)
        return events

    def status(self) -> dict[str, Any]:
        base = super().status()
        base["channel"] = self._channel
        return base

    async def _poll_api(self, live_id: str) -> None:
        """（历史通道，保留给离线回归）轮询接口快照：首轮建基线，之后按 commentId 去重发事件。

        接口的 messageVO.msgs 在直播中并不更新，实时采集不要走这里；
        见 _collect() 顶部说明，以及 _poll_api 的单测。
        """
        params = dict(API_BASE_PARAMS)
        params["liveid"] = live_id
        params["anchorId"] = "0"
        seen: deque[str] = deque(maxlen=SEEN_IDS)
        baseline_done = False
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT, headers=API_HEADERS, follow_redirects=True
        ) as client:
            while True:
                response = await client.get(API_STUDIO, params=params)
                if response.status_code != 200:
                    raise RuntimeError(f"接口返回 HTTP {response.status_code}")
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise RuntimeError("接口返回的不是 JSON（可能被风控拦了）") from exc
                records = meituan_messages(payload)
                self._polls += 1
                self._connected = True
                if not baseline_done:
                    for record in records:
                        if record["id"]:
                            seen.append(record["id"])
                    baseline_done = True
                    logger.info(
                        f"{self.label}官方弹幕接口已连上（liveid={live_id}），"
                        f"{len(records)} 条历史弹幕只做基线不播报"
                    )
                else:
                    for record in records:
                        key = record["id"]
                        if key and key in seen:
                            self._deduped += 1
                            continue
                        if key:
                            seen.append(key)
                        text = record["content"]
                        await self.emit(
                            LiveEvent(
                                kind=ev.CHAT,
                                user=record["user"] or "观众",
                                content=text,
                                source=self.name,
                                raw={
                                    "text": f"{record['user']}：{text}" if record["user"] else text,
                                    "platform": self.name,
                                    "channel": "api",
                                    "msgId": key,
                                    "userId": record["user_id"],
                                },
                            )
                        )
                if self._error:
                    self._error = ""
                    logger.info(f"{self.label}采集已恢复正常")
                await asyncio.sleep(self.interval())
