# -*- coding: UTF-8 -*-
"""抖音网页采集源：无头 chromium 打开 live.douyin.com 直播间，轮询弹幕 DOM。

和 douyin.py（CDP 旁路 WebSocket + protobuf）互为备份：那条路线更精确，
但抖音改协议就失效；这里只认页面上的弹幕文本，DOM 一变就要改选择器。
"""
from __future__ import annotations

import base64
import json
import re
import time
from typing import Any

from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import douyin_login, douyin_proto, douyin_room
from src.utils.sources.web_base import PAGE_END_HINTS as DOUYIN_PAGE_END_HINTS, WebLiveSource

# 从 live_url 里抠房间号
ROOM_ID_RE = re.compile(r"live\.douyin\.com/(?P<room>\d{3,})")
# 用户可能直接把「123456789」或者带查询串的地址填进房间号输入框
BARE_NUMBER_RE = re.compile(r"(?P<room>\d{3,})")

LIVE_URL_TEMPLATE = "https://live.douyin.com/{room}"

# 线路1（JS Hook）：必须在页面脚本之前注入。抖音 web 端把 protobuf 解成 JS 对象、
# push 进数组消费；这里包一层 Array.prototype.push，把消息对象顺出来用 console.log 交给
# Python 侧的 console 事件（Playwright: page.on('console')；CDP: Runtime.consoleAPICalled）。
HOOK_SCRIPT = r"""
(() => {
  if (window.__DY_HOOK__) return;
  window.__DY_HOOK__ = true;
  // 礼物连击：抖音对同一笔礼物会连推多条（数量 1、2、3…，最后一条 repeat_end=1 带总数）。
  // 目标：一笔礼物在消息流里只出现一行。做法是「等它涨完再发」：
  //   · 收到结束帧 → 立刻用总数量发一条；
  //   · 还在涨（2.5 秒内又来了新帧）→ 每次把定时器往后推，一直不发；
  //   · 2.5 秒没有新帧 → 当作这次礼物结束，用最新数量发一条。
  // 以前是「发第一帧 + 发结束帧」，同一笔礼物会刷出两行（用户 2026-12「消息不能重复」）。
  const giftSeen = new Map();
  const giftPending = new Map();
  const giftQuietMs = 2500;
  const seenAt = (key, now) => {
    const ts = giftSeen.get(key) || 0;
    if (giftSeen.size > 200) giftSeen.clear();
    return now - ts;
  };
  // 礼物消息有时压根没被页面解成对象：payload 是原始 protobuf 字节（2026-12 实测 72 字节的
  // Uint8Array，Object.keys 全是 "0"…"71"）。这种形状在线路1 里按字段名一个都读不到，
  // 只能 base64 送回 Python，交给 douyin_proto.decode_gift_bytes 按字段号解。
  const isGiftMethod = (m) => m === 'WebcastGiftMessage' || m === 'WebcastLightGiftMessage'
    || m === 'WebcastBindingGiftMessage' || m === 'WebcastGiftMessageV2';
  const isBinary = (v) => {
    try {
      if (!v || typeof v !== 'object') return false;
      return ArrayBuffer.isView(v) || v instanceof ArrayBuffer
        || (typeof v.byteLength === 'number' && typeof v.byteOffset === 'number');
    } catch (e) { return false; }
  };
  const asBytes = (v) => (v instanceof ArrayBuffer)
    ? new Uint8Array(v)
    : new Uint8Array(v.buffer || v, v.byteOffset || 0, v.byteLength);
  const toB64 = (v) => {
    const bytes = asBytes(v);
    let s = '';
    for (let i = 0; i < bytes.length; i += 0x2000) {
      s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x2000));
    }
    return btoa(s);
  };
  const hexHead = (v, n) => {
    const bytes = asBytes(v);
    let s = '';
    for (let i = 0; i < Math.min(n, bytes.length); i++) {
      s += (bytes[i] < 16 ? '0' : '') + bytes[i].toString(16);
    }
    return s;
  };
  const pushGift = (user, uid, gift, count) => {
    try {
      console.log('DY_MSG:' + JSON.stringify({ type: 'gift', user: user, user_id: uid, gift: gift, count: count }));
    } catch (e) {}
  };
  // 2026-12 抖音网页端把 IM 换成了 ByteLink / live-schema-im SDK：解码器先把外层 Message
  // 连同「原始 payload 字节」push 进数组，稍后才把 payload 解成对象再 push 一次。只认对象
  // 那一次的话，对象路径没跑到的消息会整类丢失。下面把聊天 / 点赞 / 进场 / 关注 / 粉丝团 /
  // 表情的字节形态也送一份给 Python，按 method + protobuf 字段号现解（两条路之间由跨通道
  // 去重挡重复）。礼物保持原来的 gift_raw 入口，别改。
  const protoMethods = new Set([
    'WebcastChatMessage', 'WebcastLikeMessage', 'WebcastMemberMessage',
    'WebcastSocialMessage', 'WebcastFansclubMessage', 'WebcastEmojiChatMessage',
  ]);
  const rawLimit = 128 * 1024;   // 单条 payload 上限：再大经 console/CDP 传会把后端内存撑高
  const oldPush = Array.prototype.push;
  Array.prototype.push = function (...args) {
    try {
      for (const msg of args) {
        if (!msg || typeof msg !== 'object') continue;
        const method = msg.method;
        // 页面上大量对象也有 method 字段（HTTP 的 POST/GET 之类），只认 IM 消息，省掉无谓开销
        if (typeof method !== 'string' || !method.startsWith('Webcast')) continue;
        const payload = msg.payload || {};
        // 字节礼物：先原样送出去解，别掉进下面的「解析不出礼物名」诊断
        if (isGiftMethod(method) && isBinary(payload)) {
          try {
            if (payload.byteLength <= rawLimit) {
              console.log('DY_MSG:' + JSON.stringify({ type: 'gift', gift_raw: toB64(payload), method: method }));
            }
          } catch (e) {}
          continue;
        }
        // 其它已知消息的字节形态：交给 Python 按 method + 字段号解
        if (protoMethods.has(method) && isBinary(payload)) {
          try {
            if (payload.byteLength <= rawLimit) {
              console.log('DY_MSG:' + JSON.stringify({ type: 'proto', method: method, payload_b64: toB64(payload) }));
            }
          } catch (e) {}
          continue;
        }
        const user = (payload.user && (payload.user.desensitized_nickname || payload.user.nickname)) || '';
        const uid = String((payload.user && (payload.user.id || payload.user.id_str)) || '');
        let out = null;
        if (method === 'WebcastChatMessage') {
          const c = payload.content || '';
          if (user && c) out = { type: 'chat', user: user, user_id: uid, content: c };
        } else if (isGiftMethod(method)) {
          // 页面把 protobuf 解成 JS 对象后，字段名可能是 snake_case（combo_count）也可能是
          // camelCase（comboCount），礼物名也可能挂在 gift.name / gift_name / describe 上；
          // 以前只认 combo_count + repeat_end，字段一漂就整类礼物静默丢失（用户 2026-12
          // 「今天没有送礼物的消息」——库里 3 天内 douyin_web 的礼物事件是 0 条）。
          const inner = (method === 'WebcastBindingGiftMessage' && payload.msg) ? payload.msg : payload;
          const gs = inner.gift || {};
          const g = String(gs.name || gs.gift_name || gs.giftName || gs.describe
            || inner.gift_name || inner.giftName || '').trim();
          const num = (v) => { const x = Number(v); return Number.isFinite(x) && x > 0 ? x : 0; };
          const n = Math.max(num(inner.combo_count), num(inner.comboCount),
            num(inner.repeat_count), num(inner.repeatCount),
            num(inner.total_count), num(inner.totalCount), num(inner.count), 1);
          const endRaw = inner.repeat_end !== undefined ? inner.repeat_end : inner.repeatEnd;
          const done = endRaw === true || String(endRaw) === '1' || String(endRaw).toLowerCase() === 'true';
          // 有没有「连击结束」这个字段：有就等它（连击中途的 1、2、3 帧都不发，避免同一笔礼物刷好几行）；
          // 完全没有这个字段说明是别的消息形状，立刻发，宁可多发也不要丢。
          const hasEnd = endRaw !== undefined && endRaw !== null && String(endRaw) !== '';
          if (user && g) {
            const now = Date.now();
            const key = user + '|' + g;
            const prev = giftPending.get(key);
            if (prev) {
              clearTimeout(prev.timer);
              giftPending.delete(key);
            }
            if (done) {
              if (seenAt(key, now) > 10000) {
                giftSeen.set(key, now);
                pushGift(user, uid, g, n);
              }
            } else if (hasEnd) {
              const timer = setTimeout(() => {
                giftPending.delete(key);
                if (seenAt(key, Date.now()) > 10000) {
                  giftSeen.set(key, Date.now());
                  pushGift(user, uid, g, n);
                }
              }, giftQuietMs);
              giftPending.set(key, { timer: timer, count: n });
            } else if (seenAt(key, now) > 10000) {
              giftSeen.set(key, now);
              pushGift(user, uid, g, n);
            }
          } else {
            // 解析不出礼物名时留一条诊断（同一分钟内最多 1 条），下次看 app.log 就知道真实字段名
            const dbgKey = '__dy_gift_dbg__';
            if (seenAt(dbgKey, Date.now()) > 60000) {
              giftSeen.set(dbgKey, Date.now());
              try {
                console.info('DY_DBG:' + JSON.stringify({
                  method: method, user: user,
                  keys: isBinary(payload) ? null : Object.keys(payload || {}),
                  bytes: isBinary(payload) ? payload.byteLength : null,
                  head: isBinary(payload) ? hexHead(payload, 24) : null,
                  giftKeys: Object.keys(gs || {}),
                }));
              } catch (e) {}
            }
          }
        } else if (method === 'WebcastLikeMessage') {
          if (user) out = { type: 'like', user: user, user_id: uid, count: Number(payload.count || 1), total: Number(payload.total || 0) };
        } else if (method === 'WebcastMemberMessage') {
          if (user) out = { type: 'enter', user: user, user_id: uid };
        } else if (method === 'WebcastSocialMessage') {
          if (user) out = { type: 'follow', user: user, user_id: uid };
        } else if (method === 'WebcastFansclubMessage') {
          out = { type: 'fansclub', user: user, user_id: uid, content: payload.content || '' };
        } else if (method === 'WebcastEmojiChatMessage') {
          out = { type: 'emoji', user: user, user_id: uid, emoji_id: String(payload.emoji_id || ''), default_content: payload.default_content || '' };
        } else if (method === 'WebcastRoomUserSeqMessage') {
          out = { type: 'online', current: Number(payload.total || 0), total: Number(payload.total_pv_for_anchor || 0) };
        } else if (method === 'WebcastRoomStatsMessage') {
          const d = payload.display_long || payload.display_short || '';
          if (d) out = { type: 'room_stats', display_long: d };
        } else if (method === 'WebcastControlMessage') {
          out = { type: 'control', status: Number(payload.status || 0) };
        }
        if (out) {
          try { console.log('DY_MSG:' + JSON.stringify(out)); } catch (e) {}
        }
      }
    } catch (e) {}
    return oldPush.apply(this, args);
  };
})();
"""


# 注入脚本打在 console 上的前缀（线路1 与线路4 共用同一个标记）
CONSOLE_PREFIX = "DY_MSG:"
# 页面 Hook 送来的原始 payload 上限（JS 侧也按同样大小拦一次）
RAW_PAYLOAD_LIMIT = 128 * 1024


def parse_console_payload(
    text: str,
    source: str = "douyin_web",
    label: str = "抖音（网页 · 线路1）",
) -> LiveEvent | None:
    """把 console 上 DY_MSG: 后面的那段 JSON 转成 LiveEvent。

    线路1（网页里注入 Hook）与线路4（在直播伴侣页面注入同一个 HOOK_SCRIPT）走的是
    同一份字段解析：两边注入的都是下面这个 HOOK_SCRIPT，console 上拿到的 JSON 完全同构。
    所以解析只写这一份，两个源调同一个函数——否则各抄一遍，字段迟早会漂。
    """
    try:
        data = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("type") or "")
    if kind == "proto":
        # 新 SDK 的外层 Message：method 是明文、payload 还是原始 protobuf 字节。
        # 这里按同一套字段号解，不依赖页面先把 payload 解成对象（对象那一次仍照常走）。
        method = str(data.get("method") or "")
        raw_payload = data.get("payload_b64")
        if not method or not raw_payload:
            return None
        try:
            blob = base64.b64decode(str(raw_payload))
        except (TypeError, ValueError):
            return None
        if not blob or len(blob) > RAW_PAYLOAD_LIMIT:
            return None
        events = douyin_proto.DouyinDecoder(source=source).decode_payload(method, blob)
        return events[0] if events else None
    user = str(data.get("user") or "")
    uid = str(data.get("user_id") or "")
    if kind == "chat":
        content = str(data.get("content") or "").strip()
        if content:
            return LiveEvent(kind=ev.CHAT, user=user or "观众", user_id=uid, content=content, source=source)
    elif kind == "gift":
        raw_gift_bytes = data.get("gift_raw")
        if raw_gift_bytes:
            # 页面没把礼物解成对象，只给了原始字节（见 douyin_proto.decode_gift_bytes）
            try:
                blob = base64.b64decode(str(raw_gift_bytes))
            except (TypeError, ValueError):
                blob = b""
            event = douyin_proto.decode_gift_bytes(
                blob, source=source, method=str(data.get("method") or "")
            )
            if event is not None:
                return event
            return None
        # 礼物名可能挂在 gift（字符串）/ gift.name（结构体）/ gift_name / giftName / item 上；
        # 数量可能是 combo_count / comboCount / repeat_count / repeatCount / total_count / count。
        raw_gift = data.get("gift")
        name = ""
        if isinstance(raw_gift, dict):
            name = str(raw_gift.get("name") or raw_gift.get("gift_name") or "").strip()
        elif raw_gift:
            name = str(raw_gift).strip()
        name = name or str(data.get("gift_name") or data.get("giftName") or data.get("item") or "").strip()
        count = 1
        for key in ("count", "combo_count", "comboCount", "repeat_count", "repeatCount",
                    "total_count", "totalCount"):
            try:
                value = int(data.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                count = value
                break
        return LiveEvent(kind=ev.GIFT, user=user or "观众", user_id=uid,
                         gift_name=name or "礼物", gift_count=max(1, count), source=source)
    elif kind == "like":
        # count 可能是字符串（Hook 拿到的原始 JSON 不一定带类型），转不动就当 1 个赞
        try:
            like_count = int(data.get("count") or 1)
        except (TypeError, ValueError):
            like_count = 1
        return LiveEvent(kind=ev.LIKE, user=user or "观众", user_id=uid, source=source,
                         like_count=max(1, like_count),
                         raw={"count": max(1, like_count), "total": int(data.get("total") or 0)})
    elif kind == "enter":
        return LiveEvent(kind=ev.MEMBER, user=user or "观众", user_id=uid, source=source)
    elif kind == "follow":
        return LiveEvent(kind=ev.SOCIAL, user=user or "观众", user_id=uid, source=source,
                         raw={"action": 1})
    elif kind == "fansclub":
        return LiveEvent(kind=ev.FANSCLUB, user=user or "观众", user_id=uid,
                         content=str(data.get("content") or ""), source=source)
    elif kind == "emoji":
        return LiveEvent(kind=ev.EMOJI, user=user or "观众", user_id=uid,
                         content=str(data.get("default_content") or "[表情]"), source=source,
                         raw={"emoji_id": str(data.get("emoji_id") or "")})
    elif kind == "online":
        current = int(data.get("current") or 0)
        if current > 0:
            return LiveEvent(kind=ev.ONLINE_STATS, content=str(current), source=source,
                             raw={"online": current, "total": int(data.get("total") or 0)})
    elif kind == "room_stats":
        text_value = str(data.get("display_long") or "").strip()
        if text_value:
            return LiveEvent(kind=ev.ROOM_STATS, content=text_value, source=source)
    elif kind == "control":
        status = int(data.get("status") or 0)
        if status == 3:
            logger.info(f"{label}：抖音下播（ControlMessage status=3）")
    return None


class DouyinWebSource(WebLiveSource):
    """抖音（网页 · 线路1 JS Hook）：hook 页面内存里的消息对象；DOM 轮询仍作兜底。"""

    name = "douyin_web"
    label = "抖音（网页 · 线路1）"
    CONF_KEY = "douyin"
    HOOK_SCRIPT = HOOK_SCRIPT
    # 页面显示「直播已结束 / 直播间不存在」时，把结论写到 error，别让界面一直显示「已连接、零弹幕」
    PAGE_END_HINTS = DOUYIN_PAGE_END_HINTS
    CHAT_SELECTORS = [
        '[class*="webcast-chatroom___item"]',
        '[data-e2e="chat-message"]',
    ]

    def guest_cookie_hint(self) -> str:
        """没填登录 cookie 时提醒：线路1 同样收不到礼物（抖音不给游客推）。"""
        return douyin_login.guest_gift_hint(self.cookie())

    def cookie_domain(self) -> str:
        """登录态 cookie 注入到 douyin.com 父域，不能只钉在 live.douyin.com。

        弹幕推送网关是 webcast*.douyin.com/webcast/im/push，页面往那里建 WebSocket 时
        只会带 douyin.com 域的 cookie。domain 写成 .live.douyin.com 时网关拿不到 sessionid，
        把这条连接按游客处理：聊天 / 点赞 / 进场照常，但 WebcastGiftMessage 一条都不推，
        页面上只有打开瞬间首屏历史里的几条礼物——看起来就是「开始侦听一会就收不到礼物，
        停了再开又好了」。所以必须和 douyin.py（线路2）一样注入到 .douyin.com。
        """
        return ".douyin.com"

    def __init__(self, cfg: Any, handler: Any) -> None:
        super().__init__(cfg, handler)
        # 字节礼物（douyin_proto.decode_gift_bytes）在 Python 侧也要等连击涨完：
        # key → (待发事件, 最后一次见到的时间)
        self._gift_pending: dict[str, tuple[LiveEvent, float]] = {}

    async def _on_hook_event(self, event: LiveEvent) -> None:
        """Hook 事件出口：字节礼物先压住，静默 GIFT_SETTLE_SECONDS 秒后才发（一笔礼物一行）。"""
        if event is None or event.kind != ev.GIFT or not (event.raw or {}).get("gift_raw"):
            await self.emit(event)
            return
        raw = event.raw or {}
        key = f"{event.user_id or event.user}|{raw.get('gift_id') or event.gift_name}"
        prev = self._gift_pending.get(key)
        if prev is not None:
            # 连击中途的帧数量只会越来越大：留最大的那个，别被后面的小数字盖回去
            event.gift_count = max(int(event.gift_count or 1), int(prev[0].gift_count or 1))
            if event.user == "观众" and prev[0].user != "观众":
                event.user = prev[0].user
            if event.gift_name == "礼物" and prev[0].gift_name != "礼物":
                event.gift_name = prev[0].gift_name
        if raw.get("repeat_end"):
            # 结束帧带的才是这笔礼物的总数：立刻出队，不留尾巴
            self._gift_pending.pop(key, None)
            await self.emit(event)
            return
        self._gift_pending[key] = (event, time.monotonic())

    async def _tick(self) -> None:
        """每秒一次：把静默够久的连击礼物结算出去（和线路2 的 drain 同一条规矩）。"""
        if not self._gift_pending:
            return
        now = time.monotonic()
        for key, (event, seen) in list(self._gift_pending.items()):
            if now - seen < douyin_proto.GIFT_SETTLE_SECONDS:
                continue
            self._gift_pending.pop(key, None)
            await self.emit(event)

    async def _stop(self) -> None:
        """停止采集时把还压着的礼物结算掉，别让最后那笔连击丢在队列里。"""
        await super()._stop()
        for event, _seen in list(self._gift_pending.values()):
            await self.emit(event)
        self._gift_pending.clear()

    # ── 线路1：console 消息 → LiveEvent ──
    def parse_console_message(self, text: str) -> LiveEvent | None:
        """字段解析在模块级 parse_console_payload 里：线路4（伴侣页面 Hook）复用同一份。"""
        return parse_console_payload(text, source=self.name, label=self.label)

    def room_url(self) -> str:
        """优先用 live_url 里的房间号，其次 live_room_id / 全局 live_room_id。"""
        conf = self.conf
        url = (getattr(conf, "live_url", "") or "").strip()
        room = ""
        if url:
            matched = ROOM_ID_RE.search(url)
            if matched:
                room = matched.group("room")
            elif not url.startswith(("http://", "https://")):
                # 用户在地址栏里只填了房间号
                room = url
        if not room:
            room = (getattr(conf, "live_room_id", "") or "").strip()
        if not room:
            room = (self.cfg.live_room_id or "").strip()
        if room:
            if not room.isdigit():
                matched = BARE_NUMBER_RE.search(room)
                room = matched.group("room") if matched else ""
            if room:
                return LIVE_URL_TEMPLATE.format(room=room)
        return url

    async def prepare_url(self, url: str) -> tuple[str, str]:
        """19 位内部 room_id → 网页房间号 web_rid。

        用户常把 App/分享链接里的 19 位 room_id 当房间号填进来，拼出来的地址网页端
        不认（页面只显示「服务器开小差了」）。这里换成 web_rid 再打开。
        """
        matched = ROOM_ID_RE.search(url) or re.search(r"live\.douyin\.com/(?P<room>\d{3,})", url)
        room = matched.group("room") if matched else ""
        if not douyin_room.is_room_id(room):
            return url, ""
        web_rid = await douyin_room.to_web_rid(room)
        logger.info(f"{self.label}：{room} 是内部 room_id，已换成网页房间号 {web_rid}")
        return (
            LIVE_URL_TEMPLATE.format(room=web_rid),
            f"填的是 19 位 room_id {room}，已换成网页房间号 {web_rid}",
        )
