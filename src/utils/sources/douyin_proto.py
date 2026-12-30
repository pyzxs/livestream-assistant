# -*- coding: UTF-8 -*-
"""抖音 webcast 弹幕帧解析：PushFrame → LiveResponse → 各类 Message → LiveEvent。

字段号不是猜的：LiveAll-In-One 的 `LiveProtobuf.py` 里带一份 protoc 生成的
FileDescriptor，用 `_ref/dump_live_proto.py` 把每条消息的字段名/编号 dump 出来核对：

- PushFrame: 8=payload；LiveResponse: 1=messagesList；Message: 1=method, 2=payload
- ChatMessage: 2=user, 3=content
- GiftMessage: 2=giftId, 4=groupCount, 5=repeatCount, 6=comboCount, 7=user, 8=toUser,
  9=repeatEnd, 15=gift(GiftStruct: 2=describe, 5=id, 16=name), 29=totalCount
- MemberMessage: 2=user, 3=memberCount
- LikeMessage: 2=count, 3=total, 5=user
- SocialMessage: 2=user, 4=action, 6=followCount
- RoomUserSeqMessage: 3=total（在线人数）, 11=totalPvForAnchor（累计观看）
- RoomStatsMessage: 2=displayShort, 4=displayLong, 5=displayValue, 9=total
- FansclubMessage: 3=content, 4=user
- EmojiChatMessage: 2=user, 3=emojiId, 5=defaultContent
- ControlMessage: 2=status（3=直播结束）

网页版（sources/douyin.py 的 CDP 旁路）和直播伴侣版（sources/douyin_companion.py）
用的是同一套 webcast 协议，所以共用这一个解析器。
"""
from __future__ import annotations


import time

from loguru import logger

from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources.protobuf_lite import (
    ProtoError,
    first_bytes,
    first_int,
    first_str,
    maybe_gunzip,
    parse_fields,
    walk_strings,
)

# WebcastControlMessage.status：3 = 直播结束（下播），界面上要停采集并提示
CONTROL_STATUS_END = 3

# 礼物连击：同一笔礼物抖音会连推多条（comboCount 1、2、3…，带 repeatEnd=1 的那条才是最终数量）。
# 以前只有 repeatEnd=1 的帧才出事件，其余整类静默丢弃 —— 结束帧一丢（字段漂移 / 帧被挤掉 /
# 连击被中断），这笔礼物就永远不会进实时消息流（用户 2026-12「抖音监听，礼物未收到」）。
# 现在的规矩：结束帧到了立刻出；没到就先记账，静默 GIFT_SETTLE_SECONDS 秒后按看到的最大数量
# 结算一次。一笔礼物只出一行，但绝不丢（和线路1 页面 Hook 的 giftQuietMs 同一套思路）。
GIFT_SETTLE_SECONDS = 2.5
# 同一笔礼物「结算出来」之后又补来结束帧的窗口：这段时间内数量没变就不再出第二行。
# 实测 2026-12-07 20:00 的线路2：小心心 13 连击被 drain 结算一次、结束帧再发一次，界面上同一笔礼物两行。
GIFT_DEDUPE_SECONDS = 5.0
# 待结算连击的硬上限：采集循环卡死时 drain() 不会被调用，别让这个字典无限长
GIFT_PENDING_LIMIT = 500

# 礼物类消息：网页端按「普通礼物 / 轻礼物 / 绑定礼物」分开发，名字不认全就会掉进
# unknown_methods，整类礼物静默消失。
GIFT_METHODS = frozenset(
    {
        "WebcastGiftMessage",
        "WebcastLightGiftMessage",
        "WebcastBindingGiftMessage",
        "WebcastGiftMessageV2",
    }
)

# 能装「这一批」数量的字段号（见文件头 GiftMessage 字段表）：5=repeatCount、6=comboCount、
# 4=groupCount。字段漂移时取最大值：宁可多报一个数量，也不要因为读到 0 把礼物当噪声丢掉。
_GIFT_COUNT_FIELDS = (5, 6, 4)
# 29=totalCount 是这个用户在这个直播间的**累计**送礼数，不是这一批的数量（送第 42 个小心心
# 时它就是 42）。只在上面三个字段全都读不出来时才拿它兜底，否则「送 1 个」会被念成「送 42 个」。
_GIFT_TOTAL_COUNT_FIELD = 29

# decode_message 直接认识的类型（礼物类由 _is_gift 额外判断）。不认识的类型
# 只读 method 就返回，别为一条用不上的消息去解析整条 body。
_KNOWN_MESSAGE_METHODS = frozenset({
    "WebcastChatMessage",
    "WebcastLikeMessage",
    "WebcastMemberMessage",
    "WebcastSocialMessage",
    "WebcastFansclubMessage",
    "WebcastEmojiChatMessage",
    "WebcastRoomUserSeqMessage",
    "WebcastRoomStatsMessage",
    "WebcastControlMessage",
})

# 字节礼物解不出字段时，同一长度的原始帧只 dump 一次十六进制（诊断用，别刷屏）
_RAW_GIFT_DIAG: set[int] = set()


def _first_bytes(buf: bytes, no: int) -> bytes | None:
    return first_bytes(parse_fields(buf), no)


def _user(buf: bytes | None) -> tuple[str, str]:
    """User 消息 → (昵称, 用户 id)。nickname=3，id=1（id_str=1028 是兜底）。

    只在 User 这条消息上 parse_fields 一次，id / id_str / nickname / 备用昵称
    都从同一份字段表里取；以前每个字段各 parse 一次，帧量大时纯属重复解码。
    """
    if not buf:
        return ("", "")
    try:
        fields = parse_fields(buf)
        uid = str(first_int(fields, 1) or first_str(fields, 1028) or "")
        name = first_str(fields, 3) or first_str(fields, 68) or ""
        return (name, uid)
    except ProtoError:
        return ("", "")


class DouyinDecoder:
    """把 PushFrame 字节流还原成 LiveEvent 列表。"""

    def __init__(self, source: str = "douyin") -> None:
        self.source = source
        self.unknown_methods: set[str] = set()
        # 直播结束（ControlMessage status=3）：采集侧据此停掉并给出可读状态
        self.room_closed = False
        # 最近一次上报的人数，状态面板 / 采集日志用
        self.online = 0
        self.total_viewers = 0
        # 礼物：key=(用户|礼物) → (待结算事件, 已见最大数量, 最后一次帧的时间)
        self._gift_pending: dict[str, tuple[LiveEvent, int, float]] = {}
        # 已经发出去的礼物：key → (数量, 时间, 是不是静默结算发的)
        self._gift_emitted: dict[str, tuple[int, float, bool]] = {}
        # 收到的礼物帧数、以及「有 id 但解析不出名字」的礼物 id（诊断用）
        self.gift_frames = 0
        self.unnamed_gifts: set[int] = set()

    # ── 礼物 ──
    @staticmethod
    def _is_gift(method: str) -> bool:
        """是不是礼物消息。名字认全了才算，认不全就会整类掉进 unknown_methods。"""
        if not method:
            return False
        if method in GIFT_METHODS:
            return True
        # 兜底：网页端偶尔会改名（WebcastXxxGiftMessage），认「Webcast 开头、GiftMessage 结尾」。
        # 以前只要求名字里有 gift，结果团播的 WebcastGroupLiveGiftRecipientRecommendMessage
        # （"推荐送礼对象"提示）被当成一笔礼物入库 —— 凭空多一条礼物，礼物 id 还是用户 id。
        return method.startswith("Webcast") and method.endswith(("GiftMessage", "GiftMessageV2"))

    @staticmethod
    def _gift_name_from_fields(fields: list[tuple[int, int, object]]) -> str:
        """GiftStruct：16=name；老的 / 精简的消息只有 2=describe。"""
        return (first_str(fields, 16) or first_str(fields, 2) or "").strip()

    @staticmethod
    def _gift_name(gift_buf: bytes | None) -> str:
        if not gift_buf:
            return ""
        try:
            return DouyinDecoder._gift_name_from_fields(parse_fields(gift_buf))
        except ProtoError:
            return ""

    @staticmethod
    def _gift_count_from_fields(fields: list[tuple[int, int, object]]) -> int:
        best = 0
        for no in _GIFT_COUNT_FIELDS:
            value = first_int(fields, no, 0)
            if value > best:
                best = value
        if best:
            return int(best)
        # 兜底：只有累计数可读时，报它总比报 1 个强
        return int(first_int(fields, _GIFT_TOTAL_COUNT_FIELD, 0) or 1)

    @staticmethod
    def _gift_count(body: bytes) -> int:
        try:
            return DouyinDecoder._gift_count_from_fields(parse_fields(body))
        except ProtoError:
            return 1

    def _gift_events(self, method: str, body: bytes,
                     fields: list[tuple[int, int, object]] | None = None) -> list[LiveEvent]:
        """礼物帧 → 事件。结束帧立刻出；连击中途先记账，交给 drain() 结算。

        fields 是调用方已经解析好的 body 字段表（decode_message 取 method/body 时
        已经 parse 过一次）；一条礼物里用户、GiftStruct、几个计数字段都从这一份
        结果里取，不再按字段号把整条 body 反复解析。
        """
        if fields is None:
            fields = parse_fields(body)
        try:
            name, uid = _user(first_bytes(fields, 7) or first_bytes(fields, 8))
        except ProtoError:
            name, uid = ("", "")
        gift_buf = first_bytes(fields, 15)
        try:
            gift_fields = parse_fields(gift_buf) if gift_buf else []
        except ProtoError:
            gift_fields = []
        gift_name = self._gift_name_from_fields(gift_fields)
        try:
            gift_id = first_int(fields, 2, 0) or (
                first_int(gift_fields, 5, 0) if gift_buf else 0)
        except ProtoError:
            gift_id = 0
        count = self._gift_count_from_fields(fields)
        repeat_end = first_int(fields, 9, 0)
        self.gift_frames += 1
        if not gift_name and gift_id and gift_id not in self.unnamed_gifts:
            # 名字解析不出来也要出礼物：占位「礼物」+ 一行日志，别让主播以为没收到礼物
            self.unnamed_gifts.add(gift_id)
            logger.info(f"抖音礼物 #{gift_id} 没解析出名字（{method}），先按「礼物」记一条")
        key = f"{uid or name}|{gift_id or gift_name}"
        prev = self._gift_pending.get(key)
        if prev is not None:
            # 同一笔连击：数量取「看到过的最大值」，别被中间帧的数量覆盖
            count = max(count, prev[1])
        event = LiveEvent(
            kind=ev.GIFT,
            user=name or "观众",
            user_id=uid,
            gift_name=gift_name or "礼物",
            gift_count=int(count),
            source=self.source,
            raw={"gift_id": int(gift_id), "combo": int(count), "method": method},
        )
        if repeat_end:
            # 结束帧：这才是这一笔礼物的总数，立刻出队，不留尾巴
            self._gift_pending.pop(key, None)
            return [event] if self._accept_gift(key, int(count)) else []
        self._gift_pending[key] = (event, int(count), time.time())
        self._trim_pending()
        return []

    def _accept_gift(self, key: str, count: int, settled: bool = False) -> bool:
        """压掉「静默结算已发过、结束帧又晚到」造成的重复行。

        只压这一种：上一次是结算发的、数量没变大、还在窗口内。用户连着送两笔 ×1 的
        小心心（结束帧各发一条）不受影响 —— 宁可多一行，也不能吞掉真的礼物。
        """
        now = time.time()
        last = self._gift_emitted.get(key)
        if last is not None and last[2] and now - last[1] < GIFT_DEDUPE_SECONDS and count <= last[0]:
            return False
        self._gift_emitted[key] = (int(count), now, bool(settled))
        if len(self._gift_emitted) > 200:
            cutoff = now - GIFT_DEDUPE_SECONDS
            for old_key, (_c, stamp, _s) in list(self._gift_emitted.items()):
                if stamp < cutoff:
                    self._gift_emitted.pop(old_key, None)
        return True

    def drain(self, now: float | None = None, force: bool = False) -> list[LiveEvent]:
        """把静默够久的连击礼物结算出来（采集循环每秒调一次；收尾时 force=True 全结）。

        没有这一步，等 repeatEnd=1 的那笔礼物在结束帧丢失时永远不会出现 —— 这是
        「礼物未收到」的第二个丢点（接口字段一漂就整类静默，和线路1 修过的坑同源）。
        """
        stamp = time.time() if now is None else float(now)
        out: list[LiveEvent] = []
        for key, (event, _count, seen) in list(self._gift_pending.items()):
            if not force and stamp - seen < GIFT_SETTLE_SECONDS:
                continue
            self._gift_pending.pop(key, None)
            if self._accept_gift(key, int(event.gift_count), settled=True):
                out.append(event)
        return out

    @property
    def pending_gifts(self) -> int:
        return len(self._gift_pending)

    def _trim_pending(self) -> None:
        extra = len(self._gift_pending) - GIFT_PENDING_LIMIT
        if extra <= 0:
            return
        # 极端情况（采集循环卡住、drain 一直没被调用）：先丢最旧的，保住内存
        oldest = sorted(self._gift_pending.items(), key=lambda kv: kv[1][2])[:extra]
        for key, _item in oldest:
            self._gift_pending.pop(key, None)

    # ── 帧 ──
    def decode_frame(self, raw: bytes) -> list[LiveEvent]:
        try:
            frame_fields = parse_fields(raw)
        except ProtoError as exc:
            logger.debug(f"PushFrame 解析失败：{exc}")
            return []
        payload = None
        # 同号字段以最后一个为准（原实现遍历 field_map(raw).get(8) 的语义）
        for fno, wire, value in frame_fields:
            if fno == 8 and wire == 2 and isinstance(value, bytes):
                payload = value
        if not payload:
            return []
        payload = maybe_gunzip(payload)
        try:
            response_fields = parse_fields(payload)
        except ProtoError:
            return []
        messages: list[LiveEvent] = []
        for fno, wire, msg_buf in response_fields:
            if fno != 1 or wire != 2 or not isinstance(msg_buf, bytes):
                continue
            try:
                messages.extend(self.decode_message(msg_buf))
            except ProtoError:
                continue
        return messages

    # ── 一条消息 ──
    def decode_message(self, buf: bytes) -> list[LiveEvent]:
        fields = parse_fields(buf)
        method = ""
        body = None
        # 原实现用 field_map 后分别遍历 1/2 字段；这里顺手在同一次遍历里取最后一个
        # （多个同号字段时以最后一个为准，和原来的循环语义一致）。
        for fno, wire, value in fields:
            if wire != 2 or not isinstance(value, bytes):
                continue
            if fno == 1:
                method = value.decode("utf-8", "ignore")
            elif fno == 2:
                body = value
        if not body:
            return []
        return self.decode_payload(method, body)

    def decode_payload(self, method: str, body: bytes) -> list[LiveEvent]:
        """method + 原始 payload 字节 → 事件。

        2026-12 的抖音网页端改成了 ByteLink / live-schema-im SDK：页面 Hook 拦到的外层
        Message 里 payload 是原始 protobuf 字节（method 才是明文），网页稍后才会把 payload
        解成对象再 push 一次。只认「payload 已经是对象」那一路的话，没走对象那一步的消息就
        整类丢失。这里给字节形态一个同样的解码入口，字段号与底部帧路径共用一套。
        """
        if not body:
            return []
        if self._is_gift(method):
            return self._gift_events(method, body)
        if method not in _KNOWN_MESSAGE_METHODS:
            if method and method not in self.unknown_methods:
                self.unknown_methods.add(method)
                # INFO 而不是 DEBUG：DEBUG 默认不落盘，线上出「某类消息一条都收不到」时
                # 最需要的就是这个名字，每个方法每场只打一行，不吵。
                logger.info(f"未处理的抖音消息类型：{method}")
            return []
        bfields = parse_fields(body)

        if method == "WebcastChatMessage":
            name, uid = _user(first_bytes(bfields, 2))
            content = first_str(bfields, 3) or ""
            if content:
                return [LiveEvent(kind=ev.CHAT, user=name or "观众", user_id=uid, content=content, source=self.source)]

        elif method == "WebcastLikeMessage":
            name, uid = _user(first_bytes(bfields, 5) or first_bytes(bfields, 2))
            count = first_int(bfields, 2, 0) or 1
            total = first_int(bfields, 3, 0)
            return [LiveEvent(kind=ev.LIKE, user=name or "观众", user_id=uid, source=self.source,
                              like_count=int(count),
                              raw={"count": int(count), "total": int(total)})]

        elif method == "WebcastMemberMessage":
            name, uid = _user(first_bytes(bfields, 2))
            member_count = first_int(bfields, 3, 0)
            return [LiveEvent(kind=ev.MEMBER, user=name or "观众", user_id=uid, source=self.source,
                              raw={"member_count": int(member_count)})]

        elif method == "WebcastSocialMessage":
            name, uid = _user(first_bytes(bfields, 2))
            action = first_int(bfields, 4, 0)
            follow_count = first_int(bfields, 6, 0)
            return [LiveEvent(kind=ev.SOCIAL, user=name or "观众", user_id=uid, source=self.source,
                              raw={"action": int(action), "follow_count": int(follow_count)})]

        elif method == "WebcastFansclubMessage":
            # 粉丝团：3=content（JSON 文案），4=user
            name, uid = _user(first_bytes(bfields, 4))
            content = first_str(bfields, 3) or ""
            return [LiveEvent(kind=ev.FANSCLUB, user=name or "观众", user_id=uid, content=content, source=self.source)]

        elif method == "WebcastEmojiChatMessage":
            name, uid = _user(first_bytes(bfields, 2))
            emoji_id = first_str(bfields, 3) or ""
            text = first_str(bfields, 5) or ""
            return [LiveEvent(kind=ev.EMOJI, user=name or "观众", user_id=uid, content=text or "[表情]",
                              source=self.source, raw={"emoji_id": emoji_id})]

        elif method == "WebcastRoomUserSeqMessage":
            # 3=当前在线人数，11=本场累计观看
            online = first_int(bfields, 3, 0)
            total = first_int(bfields, 11, 0)
            out: list[LiveEvent] = []
            if online > 0:
                self.online = online
                out.append(LiveEvent(kind=ev.ONLINE_STATS, content=str(online), source=self.source,
                                     raw={"online": int(online), "total": int(total)}))
            if total > 0:
                self.total_viewers = total
                out.append(LiveEvent(kind=ev.ROOM_STATS, content=str(total), source=self.source,
                                     raw={"online": int(online), "total": int(total)}))
            return out

        elif method == "WebcastRoomStatsMessage":
            # 2=displayShort（"1.2万"）, 4=displayLong, 5=displayValue, 9=total
            value = str(first_int(bfields, 5, 0) or "")
            text = first_str(bfields, 2) or first_str(bfields, 4) or value
            if not text:
                return []
            return [LiveEvent(kind=ev.ROOM_STATS, content=text, source=self.source,
                              raw={"display_value": first_int(bfields, 5, 0),
                                   "total": first_int(bfields, 9, 0)})]

        elif method == "WebcastControlMessage":
            status = first_int(bfields, 2, 0)
            if status == CONTROL_STATUS_END:
                self.room_closed = True
                logger.info("抖音直播已结束（WebcastControlMessage status=3）")
            return []
        return []

# ── 页面 Hook 直接给的礼物字节 ──
def _guess_string(buf: bytes | None) -> str:
    """GiftStruct 里字段号漂了时的兜底：挖出第一个像名字的字符串。"""
    if not buf:
        return ""
    for text in walk_strings(buf):
        value = text.strip()
        if value and not value.isdigit() and len(value) <= 24:
            return value
    return ""


def _log_raw_gift(raw: bytes, method: str) -> None:
    size = len(raw)
    if size in _RAW_GIFT_DIAG:
        return
    _RAW_GIFT_DIAG.add(size)
    logger.info(
        f"抖音礼物字节解不出字段（{size} 字节 / {method or '未知方法'}）：{raw[:64].hex()}"
    )


def decode_gift_bytes(raw: bytes, source: str = "douyin_web", method: str = "") -> LiveEvent | None:
    """页面 Hook 只拿到礼物消息的**原始字节**时，自己按 protobuf 线格式解。

    抖音网页把聊天/点赞/进场解成 JS 对象再 push，礼物却常常只给字节：2026-12 实测拦到的
    payload 是 72 字节的 Uint8Array，Object.keys 全是 "0"…"71"，线路1 按字段名取值
    一个都读不到，礼物整类静默丢失（同样是「礼物未收到」）。
    字段号与线路2 共用一份（见文件头 GiftMessage 那张表）。
    """
    if not raw:
        return None
    body = raw
    try:
        raw_fields = parse_fields(raw)
        head = first_str(raw_fields, 1) or ""
        if head.startswith("Webcast"):
            # 少数情况给的是整条 Message（1=method，2=payload）
            method = head
            body = first_bytes(raw_fields, 2) or raw
            bfields = parse_fields(body) if body is not raw else raw_fields
        else:
            bfields = raw_fields
        name, uid = _user(first_bytes(bfields, 7) or first_bytes(bfields, 8))
        gift_buf = first_bytes(bfields, 15)
        try:
            gift_fields = parse_fields(gift_buf) if gift_buf else []
        except ProtoError:
            gift_fields = []
        gift_name = DouyinDecoder._gift_name_from_fields(gift_fields) or _guess_string(gift_buf)
        gift_id = int(first_int(bfields, 2, 0) or (
            first_int(gift_fields, 5, 0) if gift_buf else 0))
        count = int(DouyinDecoder._gift_count_from_fields(bfields))
        repeat_end = int(first_int(bfields, 9, 0))
    except ProtoError as exc:
        logger.debug(f"抖音礼物字节解析失败：{exc}")
        return None
    if not name and not gift_name and not gift_id:
        _log_raw_gift(raw, method)
        return None
    return LiveEvent(
        kind=ev.GIFT,
        user=name or "观众",
        user_id=uid,
        gift_name=gift_name or "礼物",
        gift_count=max(1, count),
        source=source,
        raw={
            "gift_id": gift_id,
            "combo": max(1, count),
            "repeat_end": repeat_end,
            "method": method,
            "gift_raw": True,
        },
    )

