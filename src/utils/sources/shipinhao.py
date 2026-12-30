# -*- coding: UTF-8 -*-
"""视频号直播采集：旁路读取「视频号助手 · 中控台」的弹幕接口。

2026-11 现场结论（这条链路为什么以前收不到弹幕）：

1. 中控台已经改成 **wujie 微前端**：页面是 https://channels.weixin.qq.com/platform/live/liveBuild，
   真正的直播界面在 https://channels.weixin.qq.com/micro/live/ 这个子应用里，由 wujie 渲染到
   <wujie-app> 的 **Shadow DOM** 中（wujie 源码：this.attachShadow({mode:"open"})）。
   原来的采集脚本只查 document 和 iframe.contentDocument，而 querySelector 不穿透
   Shadow DOM，所以永远返回 no-console；iframe 里只有 wujie 的 JS 沙箱，也没有弹幕节点。
2. 弹幕并不是 WebSocket 推的，而是中控台自己每 1 秒 POST 一次
   /micro/live/cgi-bin/mmfinderassistant-bin/live/msg（微应用内部再落到
   /cgi-bin/mmfinderassistant-bin/live/msg）。原来的 WS 白名单 channels/weixin
   抓不到任何弹幕帧，只是空转。
3. 这条 live/msg 响应里就是干净的 JSON：data.msgList（评论 / 进场 / 上墙）与
   data.appMsgList（礼物 / 回复 / 点赞 / 关注等），data.liveInfo 还有在线人数。
   wxlivespy（fire4nt）与 oba-live-tool 都是旁路这个响应，不碰 DOM。

所以现在的取数顺序是：**线路4（HTTP 响应）为主，DOM 兜底**。DOM 脚本也改成会递归
Shadow Root / iframe，并同时认旧类名 .comment__list .live-message-item 与新结构
.live-message-item-container .message-content；接口正常时不再因为 DOM 找不到而
反复重开页面。

登录/开播是硬前提：中控台未登录会跳 /login*，已登录但没开播会跳 /platform
首页；这两种情况都不会有 live/msg 请求，状态里会直接写清楚是哪一种。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import time
from collections import deque
from typing import Any

from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources.web_base import NAV_TIMEOUT_MS, WebLiveSource

# 中控台必须由主播本人登录（扫码登录拿到的 Cookie 会注入到这个页面）
CONSOLE_URL = "https://channels.weixin.qq.com/platform/live/liveBuild"

# 中控台自己轮询的弹幕接口。微前端里的实际 URL 是
# /micro/live/cgi-bin/mmfinderassistant-bin/live/msg，用子串匹配两条路径都命中。
MSG_API_HINT = "mmfinderassistant-bin/live/msg"

# 中控台弹幕列表里混着的系统身份标签：这些不是观众发言，直接丢
SKIP_BADGES = frozenset({"通知", "主题", "系统", "公告"})

# 每轮最多看列表尾部多少条（中控台只保留最近若干条，翻不到更早的）
MAX_ITEMS = 80
# 「昵称|内容」指纹窗口：压住同一屏被反复读到的旧弹幕
PRINT_WINDOW = 240
# 连续多少轮找不到弹幕列表就认为停在了错的页面上
AUTO_NAV_MISSES = 3
# 页面刚打开时先别跳：wujie 子应用和接口都要时间起来，太早跳会打断加载
AUTO_NAV_WARMUP = 12.0
# 两次自动导航的最小间隔（秒）：别把刚打开的页面又重开一遍
AUTO_NAV_GAP = 60.0
# 跳转后留给中控台渲染评论列表的时间（秒）
NAV_WAIT = 9.0
# 单条评论最大长度，超长截断（防脏数据把播报撑爆）
COMMENT_MAX = 200
# 打开页面后多久还没见到一次 live/msg 响应，就判定弹幕接口没通
NO_MSG_AFTER = 30.0
# 接口正常后，连续多久没有新响应就认为直播/页面已停（中控台每隔 1 秒轮询一次）
NET_SILENCE_AFTER = 20.0
# 接口消息 ID 去重窗口
NET_ID_WINDOW = 2000

# 响应里 msgList[].type 的已知值（wxlivespy / oba-live-tool / 当前中控台 bundle 交叉确认）
MSG_TYPE_COMMENT = 1
MSG_TYPE_JOIN = 10005
MSG_TYPE_TOP_COMMENT = 10017
# 响应里 appMsgList[].msgType 的已知值（取自当前中控台 bundle 的枚举）
APP_TYPE_REPLY = 20002
APP_TYPE_GIFT = 20009
APP_TYPE_COMBO_GIFT = 20013
APP_TYPE_FOLLOW = 20078
APP_TYPE_JOIN_FANCLUB = 20050
APP_TYPE_LIKE = 20122
GIFT_TYPES = frozenset({APP_TYPE_GIFT, APP_TYPE_COMBO_GIFT})
# 礼物 payload 里可能出现的字段名（不同版本叫法不一样）
_GIFT_NAME_KEYS = (
    "reward_product_name", "product_name", "gift_name", "present_name",
    "presentName", "name", "content",
)
_GIFT_COUNT_KEYS = (
    "reward_product_count", "combo_product_count", "gift_num", "count", "product_count",
)

_WHITESPACE = re.compile(r"\s+")
_NICK_TAIL = re.compile(r"[:：]\s*$")
_GIFT_LEAD = re.compile(r"^.*?送出了?\s*")

# 在页面里执行的取数脚本：递归 Shadow Root / 同源 iframe，找评论列表并抽条目。
# 旧版中控台是 comment__list + live-message-item；当前微前端还多一层
# live-message-item-container，两种都认。
COLLECT_SCRIPT = r"""
() => {
  const roots = [];
  const seen = new Set();
  const add = (root) => {
    if (root && !seen.has(root)) { seen.add(root); roots.push(root); }
  };
  add(document);
  for (let i = 0; i < roots.length && i < 12; i += 1) {
    const root = roots[i];
    try {
      if (!root.querySelectorAll) continue;
      // 同源 iframe（wujie 的 JS 沙箱也在这里，虽然它通常没有弹幕节点）
      for (const frame of Array.from(root.querySelectorAll('iframe'))) {
        let doc = null;
        try { doc = frame.contentDocument; } catch (err) { doc = null; }
        add(doc);
      }
      // wujie 把子应用渲染在 <wujie-app> 的 open shadow root 里
      for (const host of Array.from(root.querySelectorAll('wujie-app'))) {
        if (host.shadowRoot) add(host.shadowRoot);
      }
    } catch (err) { /* 跨域 / 页面正在卸载，跳过 */ }
  }
  const pick = (node, selectors) => {
    for (const sel of selectors) {
      let hit = null;
      try { hit = node.querySelector(sel); } catch (err) { hit = null; }
      if (!hit) continue;
      const text = String(hit.innerText || hit.textContent || '').trim();
      if (text) return text;
    }
    return '';
  };
  const rows = [];
  let foundList = false;
  for (const root of roots) {
    let list = null;
    try {
      list = root.querySelector('.comment__list')
        || root.querySelector('.live-message-list')
        || root.querySelector('.live-message-item-container');
    } catch (err) { list = null; }
    if (list) foundList = true;
    let nodes = [];
    try {
      // 当前结构：.live-message-item-container > .live-message-item；
      // 优先取外层容器，避免同一条消息被两个选择器各算一次
      nodes = Array.from(root.querySelectorAll('.live-message-item-container'));
      if (!nodes.length) nodes = Array.from(root.querySelectorAll('.live-message-item'));
    } catch (err) { nodes = []; }
    for (const node of nodes) rows.push(node);
  }
  const items = [];
  for (const node of rows.slice(-80)) {
    const nick = pick(node, ['.message-username-desc', '[class*="username"]', '[class*="nickname"]']);
    const content = pick(node, ['.message-content', '[class*="message-content"]']);
    const badge = pick(node, ['.finder-ui-live-plain-badge__name-text', '.message-type']);
    if (content) items.push({ nick: nick, content: content, badge: badge });
  }
  return JSON.stringify({
    ok: foundList || rows.length > 0,
    found: foundList,
    count: items.length,
    items: items,
    href: String(location.href || ''),
    title: String(document.title || ''),
    wujie: !!document.querySelector('wujie-app')
  });
}
"""


def _clean_text(value: Any) -> str:
    """压掉换行与多余空格，去掉昵称尾部的冒号，并截断超长文本。"""
    text = _WHITESPACE.sub(" ", str(value or "")).strip()
    text = _NICK_TAIL.sub("", text)
    return text[:COMMENT_MAX]


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return default


def _b64_json(value: Any) -> dict[str, Any]:
    """礼物/回复的 payload 是 base64(JSON)；已经是 dict 或纯 JSON 也接住。"""
    if isinstance(value, dict):
        return value
    text = str(value or "").strip()
    if not text:
        return {}
    try:
        raw = base64.b64decode(text + "=" * (-len(text) % 4), validate=False)
        obj = json.loads(raw.decode("utf-8", "ignore"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        obj = None
    if isinstance(obj, dict):
        return obj
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _contact_nick(holder: Any) -> str:
    """fromUserContact / finderLiveContact 里的昵称。"""
    if not isinstance(holder, dict):
        return ""
    contact = holder.get("contact")
    if isinstance(contact, dict):
        nick = _clean_text(contact.get("nickname"))
        if nick:
            return nick
    return _clean_text(holder.get("displayNickname")) or _clean_text(holder.get("nickname"))


def _msg_nick(msg: dict[str, Any]) -> str:
    """msgList 里昵称可能挂 finderLiveContact，也可能直接给 nickname。"""
    return (
        _contact_nick(msg.get("finderLiveContact"))
        or _clean_text(msg.get("nickname"))
        or "观众"
    )


def _gift_fields(payload: dict[str, Any]) -> tuple[str, int]:
    """从礼物 payload 里取 (礼物名, 数量)。

    当前中控台的礼物名在 payload.reward_gift.name，数量在 combo_product_count；
    老版本（wxlivespy 时代）是 reward_product_name / reward_product_count。
    """
    inner = payload.get("reward_gift")
    name = ""
    if isinstance(inner, dict):
        for key in _GIFT_NAME_KEYS:
            name = _clean_text(inner.get(key))
            if name:
                break
    if not name:
        for key in _GIFT_NAME_KEYS:
            name = _clean_text(payload.get(key))
            if name:
                break
    if name:
        name = _GIFT_LEAD.sub("", name).strip() or name
    count = 1
    for key in _GIFT_COUNT_KEYS:
        if payload.get(key) not in (None, "", 0, "0"):
            count = max(1, _to_int(payload.get(key), 1))
            break
    return name or "礼物", count


class ShipinhaoSource(WebLiveSource):
    """视频号（中控台弹幕接口 + DOM 兜底）。"""

    name = "shipinhao"
    label = "视频号（中控台接口旁路 · 推荐）"
    CONF_KEY = "shipinhao"
    DEFAULT_INTERVAL = 1.2

    # 线路4：中控台每 1 秒自己 POST 一次 live/msg，旁路读它的响应即可。
    NET_CAPTURE = True
    NET_URL_HINTS = (MSG_API_HINT,)
    # 中控台的评论不是 WebSocket 推的（以前开着只是空转），关掉省一次注入。
    WS_CAPTURE = False

    CHAT_SELECTORS = [
        ".comment__list .live-message-item",
        ".live-message-item-container .message-content",
        ".live-message-item",
        'div[class*="comment-item"]',
    ]

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        self._prints: deque[str] = deque(maxlen=PRINT_WINDOW)
        self._print_set: set[str] = set()
        self._msg_ids: deque[str] = deque(maxlen=NET_ID_WINDOW)
        self._msg_id_set: set[str] = set()
        self._baseline_done = False      # DOM 第一次读到弹幕列表只建基线
        self._net_baseline_done = False  # 接口第一轮响应只建基线
        self._net_ok = False             # 是否已经成功解析过 live/msg
        self._net_error = ""             # 接口返回的错误（如 300020 Cookie 失效）
        self._online = -1
        self._misses = 0                 # 连续找不到弹幕列表的轮数
        self._nav_at = 0.0               # 上次自动导航的时间戳
        self._navigations = 0
        self._nav_task: asyncio.Task | None = None
        self._emitted = 0
        self._page_url = ""
        self._opened_at = 0.0
        self._last_net_at = 0.0
        self._no_data = False
        self._silent = False
        self._force_visible = False   # 无头模式收不到接口时，自动改用可见浏览器重试
        self._restart_visible = False

    # ── 配置与地址 ──
    def room_url(self) -> str:
        """中控台地址是固定入口：填了直播间链接就先开链接，找不到弹幕再自动跳中控台。"""
        conf = self.conf
        url = (getattr(conf, "live_url", "") or "").strip()
        return url or CONSOLE_URL

    def cookie_domain(self) -> str:
        """登录态 Cookie 属于整个 weixin.qq.com，不要只钉在 channels 子域上。"""
        return ".weixin.qq.com"

    def headless(self) -> bool:
        """无头模式 30 秒收不到 live/msg 时，自动改用可见浏览器重试一次。"""
        if self._force_visible:
            return False
        return super().headless()

    # ── 页面脚本 ──
    def _evaluate_script(self) -> str:
        """返回一段在页面里返回 JSON 字符串的函数表达式（Playwright / CDP 通用）。"""
        return COLLECT_SCRIPT

    async def _poll_loop(self, page: Any) -> None:
        """按间隔跑页面脚本 + 接口旁路，把新弹幕发出去；间或把页面拉回中控台。"""
        script = self._evaluate_script()
        interval = self.interval()
        # 每打开一次页面都重新计时/建基线；上一种模式（无头）的失败结论不能带到这次
        self._opened_at = time.monotonic()
        self._no_data = False
        self._silent = False
        self._net_ok = False
        self._baseline_done = False
        self._net_baseline_done = False
        if self._force_visible:
            logger.info(f"{self.label}已切换为可见浏览器重试（无头模式没收到弹幕接口）")
        self._nav_task = asyncio.create_task(self._watch_console(page), name="shipinhao-nav")
        try:
            while True:
                await asyncio.sleep(interval)
                if page.is_closed():
                    raise RuntimeError("直播页已被关闭，准备重新打开")
                try:
                    payload = await page.evaluate(script)
                except Exception as exc:  # noqa: BLE001
                    if page.is_closed():
                        raise RuntimeError("直播页已被关闭，准备重新打开") from exc
                    logger.debug(f"{self.label}读取弹幕 DOM 失败（本轮跳过）：{exc}")
                    self._check_quiet()
                    self._check_net_silence()
                    self._raise_if_visible_retry()
                    continue
                self._polls += 1
                try:
                    await self._absorb(payload)
                except Exception:  # noqa: BLE001  解析出错不能拖死采集循环
                    logger.exception(f"{self.label}解析弹幕失败")
                self._check_quiet()
                self._check_net_silence()
                self._raise_if_visible_retry()
                if self._error and self._net_ok:
                    # 接口已经恢复：撤掉「没有弹幕接口数据」的结论
                    self._error = ""
                    self._connected = True
                    logger.info(f"{self.label}采集已恢复正常")
        finally:
            task = self._nav_task
            self._nav_task = None
            if task is not None:
                task.cancel()

    async def _absorb(self, payload: Any) -> None:
        """解析一轮页面脚本的返回值，把增量弹幕发成 CHAT 事件。"""
        data: Any = payload
        if isinstance(payload, str):
            try:
                data = json.loads(payload)
            except ValueError:
                data = {}
        if not isinstance(data, dict):
            return

        href = str(data.get("href") or "").strip()
        if href:
            self._page_url = href

        if not data.get("ok"):
            # 接口正常时 DOM 找不到不算失败（wujie 的 Shadow DOM 可能又变了），不刷屏
            if self._net_ok:
                return
            self._misses += 1
            # 视频号以接口为主通道，DOM 在 wujie Shadow DOM 里找不到是常态；
            # 这里只记 debug，真正没数据由 30 秒的 _check_quiet() 给出结论。
            if self._misses == AUTO_NAV_MISSES:
                logger.debug(
                    f"{self.label}DOM 没找到中控台弹幕列表（{data.get('reason') or '未知原因'}），"
                    f"以弹幕接口为准"
                )
            return

        self._misses = 0
        items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
        fresh = 0
        for item in items[-MAX_ITEMS:]:
            badge = _clean_text(item.get("badge"))
            if badge and badge in SKIP_BADGES:
                continue
            content = _clean_text(item.get("content"))
            if not content:
                continue
            nick = _clean_text(item.get("nick")) or "观众"
            key = f"{nick}|{content}"
            if not self._remember(key):
                continue
            fresh += 1
            if not self._baseline_done:
                continue
            event = LiveEvent(
                kind=ev.CHAT,
                user=nick,
                content=content,
                source=self.name,
                raw={"text": content, "platform": self.name, "badge": badge, "channel": "dom"},
            )
            await self.emit(event)
            self._emitted += 1

        if not self._baseline_done:
            self._baseline_done = True
            logger.info(
                f"{self.label}已找到中控台弹幕列表：{len(items)} 条历史弹幕只做基线不朗读，"
                f"之后的新弹幕开始采集"
            )
        if fresh:
            logger.debug(f"{self.label}本轮新增 {fresh} 条，发出 {self._emitted} 条")

    # ── 线路4：弹幕接口响应 ──
    def parse_net_payload(self, url: str, payload: Any) -> list[LiveEvent]:
        """把一条 live/msg 响应还原成事件；第一次响应只建基线。"""
        if not isinstance(payload, dict):
            return []
        code = payload.get("errCode")
        if code is not None and _to_int(code, -1) != 0:
            self._net_error = f"errCode={code}（{payload.get('errMsg') or '未知错误'}）"
            return []
        # errCode=0 就说明接口通了；data 可能因为当前没有新消息而缺省，
        # 不能因此误判成「接口没响应」。
        self._net_ok = True
        self._last_net_at = time.time()
        self._net_error = ""
        if self._no_data or self._silent:
            self._no_data = False
            self._silent = False
            self._connected = True
            self._error = ""
            logger.info(f"{self.label}弹幕接口已恢复")
        data = payload.get("data")
        if not isinstance(data, dict):
            return []
        first = not self._net_baseline_done
        events: list[LiveEvent] = []

        info = data.get("liveInfo")
        if isinstance(info, dict):
            online = _to_int(info.get("onlineCnt"))
            if online > 0 and online != self._online:
                self._online = online
                if not first:
                    events.append(
                        LiveEvent(
                            kind=ev.ONLINE_STATS,
                            user="",
                            content=str(online),
                            source=self.name,
                            raw={
                                "text": f"{online} 人在线",
                                "online": online,
                                "platform": self.name,
                                "channel": "net",
                            },
                        )
                    )

        for msg in data.get("msgList") or []:
            if not isinstance(msg, dict):
                continue
            event = self._net_msg_event(msg)
            if event is not None:
                events.append(event)
        for msg in data.get("appMsgList") or []:
            if not isinstance(msg, dict):
                continue
            event = self._net_app_event(msg)
            if event is not None:
                events.append(event)

        if first:
            self._net_baseline_done = True
            # 首批里可能有开屏前的历史评论：只建基线，不朗读；在线人数照发
            logger.info(
                f"{self.label}已连上中控台弹幕接口：首批 {len(events)} 条只做基线不朗读，"
                f"之后的新弹幕开始采集"
            )
            return [item for item in events if item.kind == ev.ONLINE_STATS]
        return events

    def _net_msg_event(self, msg: dict[str, Any]) -> LiveEvent | None:
        """msgList：评论 / 进场 / 上墙。"""
        msg_type = _to_int(msg.get("type"))
        msg_id = str(msg.get("clientMsgId") or "")
        if not self._remember_msg_id(msg_id):
            return None
        nick = _msg_nick(msg)
        if msg_type == MSG_TYPE_COMMENT:
            content = _clean_text(msg.get("content"))
            if not content:
                return None
            # 与 DOM / 其他通道交叉去重（同一句「昵称|内容」8 秒内只发一次）
            if not self._remember(f"{nick}|{content}"):
                return None
            return LiveEvent(
                kind=ev.CHAT,
                user=nick,
                content=content,
                source=self.name,
                raw={
                    "text": content,
                    "platform": self.name,
                    "channel": "net",
                    "msgId": msg_id,
                    "seq": msg.get("seq"),
                },
            )
        if msg_type == MSG_TYPE_JOIN:
            return LiveEvent(
                kind=ev.MEMBER,
                user=nick,
                source=self.name,
                raw={
                    "text": f"{nick} 进入了直播间",
                    "platform": self.name,
                    "channel": "net",
                    "msgId": msg_id,
                },
            )
        if msg_type == MSG_TYPE_TOP_COMMENT:
            # 上墙只是把某条普通评论再推一遍，正文重复，跳过
            return None
        return None

    def _net_app_event(self, msg: dict[str, Any]) -> LiveEvent | None:
        """appMsgList：礼物 / 回复 / 点赞 / 关注 / 粉丝团。"""
        msg_type = _to_int(msg.get("msgType"))
        msg_id = str(msg.get("clientMsgId") or "")
        if not self._remember_msg_id(msg_id):
            return None
        payload = _b64_json(msg.get("payload"))
        nick = _contact_nick(msg.get("fromUserContact")) or _clean_text(msg.get("fromNickname")) or "观众"

        if msg_type in GIFT_TYPES or any(
            key in payload for key in ("reward_product_id", "combo_product_count", "reward_amount_in_wecoin")
        ):
            name, count = _gift_fields(payload)
            return LiveEvent(
                kind=ev.GIFT,
                user=nick,
                gift_name=name,
                gift_count=count,
                source=self.name,
                raw={
                    "text": f"{nick} 送出了 {name} ×{count}",
                    "platform": self.name,
                    "channel": "net",
                    "msgId": msg_id,
                },
            )

        if msg_type == APP_TYPE_REPLY:
            content = _clean_text(payload.get("content"))
            if not content:
                return None
            if not self._remember(f"{nick}|{content}"):
                return None
            return LiveEvent(
                kind=ev.CHAT,
                user=nick,
                content=content,
                source=self.name,
                raw={"text": content, "platform": self.name, "channel": "net", "msgId": msg_id},
            )

        if msg_type == APP_TYPE_LIKE:
            return LiveEvent(
                kind=ev.LIKE,
                user=nick,
                like_count=1,
                source=self.name,
                raw={
                    "text": f"{nick} 为主播点赞",
                    "platform": self.name,
                    "channel": "net",
                    "msgId": msg_id,
                },
            )

        if msg_type == APP_TYPE_FOLLOW:
            return LiveEvent(
                kind=ev.SOCIAL,
                user=nick,
                source=self.name,
                raw={
                    "text": f"{nick} 关注了主播",
                    "platform": self.name,
                    "channel": "net",
                    "msgId": msg_id,
                    "action": "follow",
                },
            )

        if msg_type == APP_TYPE_JOIN_FANCLUB:
            return LiveEvent(
                kind=ev.FANSCLUB,
                user=nick,
                source=self.name,
                raw={
                    "text": f"{nick} 加入了粉丝团",
                    "platform": self.name,
                    "channel": "net",
                    "msgId": msg_id,
                },
            )

        # 互动通知 / 不同版本的点赞、关注：按 payload 文案兜底
        wording = _clean_text(payload.get("wording"))
        if wording:
            raw = {"text": wording, "platform": self.name, "channel": "net", "msgId": msg_id}
            if "点赞" in wording:
                return LiveEvent(kind=ev.LIKE, user=nick, like_count=1, source=self.name, raw=raw)
            if "关注" in wording:
                raw["action"] = "follow"
                return LiveEvent(kind=ev.SOCIAL, user=nick, source=self.name, raw=raw)
            if "粉丝团" in wording:
                return LiveEvent(kind=ev.FANSCLUB, user=nick, source=self.name, raw=raw)
        return None

    def _remember_msg_id(self, msg_id: str) -> bool:
        """接口消息 ID 去重：同一条响应被重复读到（或两条通道都看到）只算一次。"""
        if not msg_id:
            return True
        if msg_id in self._msg_id_set:
            return False
        if self._msg_ids.maxlen and len(self._msg_ids) >= self._msg_ids.maxlen:
            self._msg_id_set.discard(self._msg_ids.popleft())
        self._msg_ids.append(msg_id)
        self._msg_id_set.add(msg_id)
        return True

    def _check_quiet(self) -> bool:
        """页面开了却一直没有 live/msg 响应：给出结论，别让界面假装已连接。"""
        if self._net_ok or self._no_data or not self._connected or not self._opened_at:
            return False
        elapsed = time.monotonic() - self._opened_at
        if elapsed < NO_MSG_AFTER:
            return False
        self._no_data = True
        self._connected = False
        where = self._page_url or "中控台"
        low = where.lower()
        at_login = "/login" in low
        at_home = where.rstrip("/").endswith("/platform")

        if at_login:
            self._error = (
                f"{self.label}弹幕采集失败：中控台跳到了登录页，视频号登录态已失效。"
                "请在「直播平台」页重新「自动获取Cookie」后重试。"
            )
        elif at_home:
            self._error = (
                f"{self.label}弹幕采集失败：已登录，但当前没有开播（页面停在视频号助手首页）。"
                "视频号中控台只在直播中可用，请先开播再启动采集。"
            )
        elif not self._force_visible and self.headless():
            # 无头模式最容易被微信/浏览器指纹挡住：自动换可见浏览器再试一次。
            # 这一步会抛异常让上层重开浏览器，不是死循环——只重试一次。
            self._force_visible = True
            self._restart_visible = True
            self._url = CONSOLE_URL
            self._error = (
                f"{self.label}无头浏览器打开中控台 {elapsed:.0f} 秒仍没收到弹幕接口"
                f" {MSG_API_HINT} 的响应。已自动改用可见浏览器重试一次；"
                "如果弹出了浏览器窗口，请确认它停在视频号直播中控台（不要手动关掉）。"
            )
            logger.warning(self._error)
            return True
        elif self._net_error:
            self._error = (
                f"{self.label}弹幕采集失败：中控台弹幕接口返回 {self._net_error}。"
                "通常是登录态失效或当前账号没有直播权限，请点「自动获取Cookie」重新登录后再试。"
            )
        else:
            self._error = (
                f"{self.label}打开中控台 {elapsed:.0f} 秒仍没收到弹幕接口 {MSG_API_HINT} 的响应。"
                "请确认：① 已点「自动获取Cookie」并用主播微信登录视频号助手；② 直播已开始（未开播会被重定向到首页）；"
                "③ 在配置里把 sources.shipinhao.headless 设为 false 后重试"
                "（微信可能拦截无头浏览器）。"
            )
        logger.warning(self._error)
        return True

    def _raise_if_visible_retry(self) -> None:
        """把页面里的「该换可见浏览器了」翻译成一次重启，不在这里直接抛。"""
        if not self._restart_visible:
            return
        self._restart_visible = False
        raise RuntimeError("视频号无头浏览器未收到弹幕接口，改用可见浏览器重试")

    def _check_net_silence(self) -> bool:
        """接口曾经通过、后来长时间没有新响应：直播可能已结束，别让界面一直显示已连接。"""
        if self._silent or not self._net_ok or not self._connected or not self._last_net_at:
            return False
        elapsed = time.time() - self._last_net_at
        if elapsed < NET_SILENCE_AFTER:
            return False
        self._silent = True
        self._net_ok = False
        self._connected = False
        self._error = (
            f"{self.label}已超过 {elapsed:.0f} 秒没有收到新的中控台弹幕接口响应。"
            "直播可能已经结束、页面被切走，或登录态刚失效；请确认直播还在进行，"
            "必要时重新打开中控台或点「自动获取Cookie」重新登录。"
        )
        logger.warning(self._error)
        return True

    def _remember(self, key: str) -> bool:
        """记指纹；之前见过返回 False。"""
        if key in self._print_set:
            return False
        if len(self._prints) == self._prints.maxlen:
            old = self._prints.popleft()
            self._print_set.discard(old)
        self._prints.append(key)
        self._print_set.add(key)
        return True

    async def _watch_console(self, page: Any) -> None:
        """页面停错地方时把它拉回中控台，并等评论列表渲染出来。"""
        while True:
            await asyncio.sleep(5.0)
            if self._net_ok:
                # 接口已经在正常返回，DOM 在不在 Shadow DOM 里都无所谓
                continue
            if self._opened_at and time.monotonic() - self._opened_at < AUTO_NAV_WARMUP:
                continue
            if self._misses < AUTO_NAV_MISSES:
                continue
            where = (self._page_url or "").lower()
            if "/login" in where or where.rstrip("/").endswith("/platform"):
                # 登录页 / 未开播首页：再跳也是同一页，别每 60 秒刷一次
                continue
            now = time.time()
            if now - self._nav_at < AUTO_NAV_GAP:
                continue
            if page.is_closed():
                return
            self._nav_at = now
            self._misses = 0
            logger.info(f"{self.label}没找到弹幕列表，自动打开中控台：{CONSOLE_URL}")
            try:
                await self._goto(page, CONSOLE_URL)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"{self.label}打开中控台失败：{exc}")
                continue
            self._navigations += 1
            # 换页后重来一遍基线，免得把中控台里整屏的历史弹幕一次刷出来
            self._baseline_done = False
            self._net_baseline_done = False
            await asyncio.sleep(NAV_WAIT)

    async def _goto(self, page: Any, url: str) -> None:
        """两条通道的 goto 超时单位不同：CDP 收秒，Playwright 收毫秒。"""
        if self._engine == "cdp":
            await page.goto(url, timeout=NAV_TIMEOUT_MS / 1000.0)
        else:
            await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)

    # ── 状态 ──
    def status(self) -> dict[str, Any]:
        data = super().status()
        found = self._net_ok or self._misses < AUTO_NAV_MISSES
        data.update(
            {
                "console": CONSOLE_URL,
                "consoleFound": bool(found and (self._net_ok or self._baseline_done)),
                "missed": self._misses,
                "navigations": self._navigations,
                "net": self._net_ok,
                "netError": self._net_error,
                "netBaseline": self._net_baseline_done,
                "visibleRetry": self._force_visible,
                "pageUrl": self._page_url,
                "online": self._online if self._online >= 0 else None,
            }
        )
        if not found:
            data["note"] = "正在查找中控台弹幕列表（请确认已登录视频号并进入直播中控台）"
        elif self._no_data:
            data["note"] = "中控台已打开，但还没收到弹幕接口数据（详见错误信息）"
        return data
