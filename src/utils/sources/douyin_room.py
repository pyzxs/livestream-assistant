# -*- coding: UTF-8 -*-
"""抖音房间号解析：19 位 room_id ↔ 网页房间号 web_rid。

抖音有两套号，用户和客服最容易在这里填错：

- **web_rid**：网页地址 ``https://live.douyin.com/<web_rid>`` 里那串，通常 10~13 位，
  跟着主播账号走，长期不变；
- **room_id**：内部房间 ID，19 位，每场直播一个，App / webcast 接口用它
  （``/webcast/room/reflow/info/?room_id=...``）。

把 19 位 room_id 当房间号填进来时，地址会变成
``https://live.douyin.com/7709481937517284147``，网页端找不到这个 web_rid，
页面就只剩「服务器开小差了，点击刷新重试」——看起来像地址写错，其实是号填错了。

reflow 接口返回的 ``data.room.owner.web_rid`` 正好是同一个主播的网页房间号，
拿它换一下即可。接口不需要登录，纯 HTTP GET。
"""
from __future__ import annotations

import re
import time

import httpx

REFLOW_URL = "https://webcast.amemv.com/webcast/room/reflow/info/"
REFLOW_PARAMS = {"type_id": "0", "live_id": "1", "app_id": "1128"}
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 10_3_1 like Mac OS X) AppleWebKit/603.1.30 "
        "(KHTML, like Gecko) Version/10.0 Mobile/14E304 Safari/602.1"
    ),
    "Referer": "https://live.douyin.com/",
}
FETCH_TIMEOUT = 8.0
CACHE_TTL = 600.0  # 同一个主播的 web_rid 不会变，缓存 10 分钟足够
_UID_RE = re.compile(r"\d{6,20}")

# room_id -> (写入时间, web_rid)
_CACHE: dict[str, tuple[float, str]] = {}


def is_room_id(value: str) -> bool:
    """19 位（15~20 位）纯数字才算内部 room_id；短号是 web_rid，直接用。"""
    text = (value or "").strip()
    return bool(re.fullmatch(r"\d{15,20}", text))


def extract_digits(value: str) -> str:
    """从 "https://live.douyin.com/123" / "123" / "房间 123" 里抠出数字串。"""
    match = _UID_RE.search(value or "")
    return match.group(0) if match else ""


async def fetch_web_rid(room_id: str, *, fetch=None, timeout: float = FETCH_TIMEOUT) -> str:
    """调 reflow 接口把 room_id 换成 web_rid；fetch 可注入，方便测试。"""
    params = {**REFLOW_PARAMS, "room_id": str(room_id)}
    if fetch is None:
        async with httpx.AsyncClient(timeout=timeout, headers=HEADERS) as client:
            response = await client.get(REFLOW_URL, params=params)
            response.raise_for_status()
            payload = response.json()
    else:
        payload = await fetch(REFLOW_URL, params)
    room = ((payload or {}).get("data") or {}).get("room") or {}
    owner = room.get("owner") or {}
    web_rid = str(owner.get("web_rid") or "").strip()
    if not re.fullmatch(r"\d{6,20}", web_rid):
        nickname = str(owner.get("nickname") or "").strip()
        hint = f"（主播：{nickname}）" if nickname else ""
        status = room.get("status")
        raise RuntimeError(
            f"接口没返回 web_rid{hint}，房间号 {room_id} 可能已失效"
            + (f"（房间状态 {status}）" if status is not None else "")
        )
    return web_rid


async def to_web_rid(room_id: str, *, fetch=None, ttl: float = CACHE_TTL) -> str:
    """带缓存的 room_id → web_rid。"""
    key = str(room_id).strip()
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < ttl:
        return cached[1]
    web_rid = await fetch_web_rid(key, fetch=fetch)
    _CACHE[key] = (now, web_rid)
    return web_rid


def clear_cache() -> None:
    """测试/切换配置时清缓存。"""
    _CACHE.clear()
