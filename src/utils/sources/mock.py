# -*- coding: UTF-8 -*-
"""模拟直播源：本地随时可跑通「弹幕 → AI 回复 → TTS 播放」全链路。

演示弹幕**不是随机串**，也不是写死的「染发膏」——按当前选的「主播」和这场在卖的东西取材：

1. 先看「开播准备 › 主播设置」选的人设（room_info / role_prompt）：
   - 陪聊类主播（人设写「陪聊」/ 介绍写「闲聊」，如「轻松陪聊」预设）：
     发**聊天内容**（问候、日常、接梗、吐槽），不拿商品 FAQ 来凑，也不问价钱；
   - 其余主播：本场在卖的商品（product_service.mock_questions()：商品名 + 链接号 + 商品 FAQ）
     优先，其次提示词里的观众问句（「主要问套餐里有什么、几个人够吃」直接照用），
     只有品类词（「主推化妆品」）时才套「化妆品怎么选」；示例对话的观众问也优先用；
2. 都没有才用不指向具体商品的通用问法（陪聊主播用闲聊弹幕池）。

商品和提示词改完 10 秒内生效；选取是轮转而不是随机，演示时每一轮问的东西都可预期。
"""
from __future__ import annotations

import asyncio
import random
import time

from src.config import MOCK_INTERVAL_DEFAULT, clamp_mock_interval
from src.core import events as ev
from src.core.events import LiveEvent
from src.utils.sources import demo_questions
from src.utils.sources.base import LiveSource

USERS = ["小可爱", "阿May", "追风少年", "李三斤", "爱染发的丫丫", "橘子汽水", "老王同学", "莉莉安"]
GIFTS = ["小心心", "玫瑰", "抖音1号", "棒棒糖"]

# 素材缓存：商品增删改、提示词改动后最多 10 秒生效，别每 2 秒查一次库/重算一次
_CACHE: dict[str, object] = {"ts": 0.0, "key": "", "items": []}


def _prompt_texts(cfg) -> tuple[str, str, list[str]]:
    """取「人设与提示词」里的直播间信息、人设和示例对话的观众问。

    配置缺段时一律当空；示例对话是主播自己写的「观众会问」，演示弹幕优先照用。
    """
    settings = getattr(getattr(cfg, "ai", None), "prompt_settings", None)
    examples: list[str] = []
    for ex in getattr(settings, "examples", None) or []:
        user = ex.get("user") if isinstance(ex, dict) else getattr(ex, "user", "")
        text = str(user or "").strip()
        if text:
            examples.append(text)
    return (
        str(getattr(settings, "room_info", "") or ""),
        str(getattr(settings, "role_prompt", "") or ""),
        examples,
    )


def _questions(cfg=None) -> list[str]:
    """演示弹幕库：按当前主播人设取素材（陪聊 → 闲聊弹幕；其余 → 商品 > 提示词 > 通用问法）。"""
    room, role, examples = _prompt_texts(cfg)
    key = room + "\n" + role + "\n" + "\n".join(examples)
    chat = demo_questions.persona_kind(room, role) == "chat"
    now = time.time()
    if now - float(_CACHE["ts"] or 0) > 10 or _CACHE["key"] != key:
        items: list[str] = []
        if not chat:
            # 陪聊主播不吃商品 FAQ：那会把"多少钱/怎么选"塞进聊天场，整场像带货
            try:
                from src.app.products.services import product_service
                items = list(product_service.mock_questions())
            except Exception:
                items = []
        items += demo_questions.prompt_questions(room, role, examples=examples)
        if not items:
            items = list(demo_questions.GENERIC_QUESTIONS)
        unique: list[str] = []
        for line in items:
            text = str(line or "").strip()
            if text and text not in unique:
                unique.append(text)
        _CACHE.update(ts=now, key=key, items=unique)
    return list(_CACHE["items"] or [])


class MockSource(LiveSource):
    name = "mock"
    # 界面列表里这个源一直叫"演示数据"，这里以前叫"模拟直播间"，连上后顶部标题会突然换名
    label = "演示数据"

    def __init__(self, cfg, handler, interval: float = MOCK_INTERVAL_DEFAULT) -> None:
        super().__init__(cfg, handler)
        self.interval = clamp_mock_interval(interval)
        self._task: asyncio.Task | None = None
        self._online = 128
        # 观众与问题都轮着来（不随机抽）：同一段演示重复跑，问的东西是同一个顺序
        self._ui = 0
        self._qi = 0
        # 是否自动造事件：关掉后 _loop 照样在跑（在线人数不动），但一条事件也不发，
        # 由界面「发送模拟事件」手动推进
        self._auto = True
        # 把 _loop 从 sleep 里叫醒：间隔从 60 秒改到 0.5 秒时不该再白等一分钟
        self._wake = asyncio.Event()

    def set_auto(self, enabled: bool) -> None:
        """界面开关：立即生效，不用重连。"""
        self._auto = bool(enabled)
        self._wake.set()

    def set_interval(self, seconds) -> float:
        """界面改了「生成间隔」：立即生效，不用重连。

        _loop 每轮按 self.interval 重新算 sleep；这里 set 一下把它叫醒，
        正在睡的「60 秒」会马上作废，按新值重新开始。
        返回真正生效的秒数（越界 / 非法值会被夹到合法范围，界面据此回填）。
        """
        self.interval = clamp_mock_interval(seconds)
        self._wake.set()
        return self.interval

    async def _start(self) -> None:
        conf = getattr(self.cfg.sources, "mock", None)
        self._auto = bool(getattr(conf, "auto_emit", True))
        # 间隔从配置读（界面输入框存的是 seconds）：老配置没有这个键时用默认 2.5 秒
        self.interval = clamp_mock_interval(getattr(conf, "interval", MOCK_INTERVAL_DEFAULT))
        self._task = asyncio.create_task(self._loop())

    async def _stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        roll = 0
        while True:
            delay = self.interval * random.uniform(0.6, 1.4)
            # 睡到点，或者被 set_interval / set_auto 叫醒：两件事都意味着「参数变了，
            # 按新的重算」，所以醒来就重来一轮，不在这里造事件。
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
                continue
            except asyncio.TimeoutError:
                pass
            if not self._auto:
                continue
            roll += 1
            user = USERS[self._ui % len(USERS)]
            self._ui += 1
            # 在线人数每轮都动一下，并且挂在所有事件上：界面顶部的"在线"就是靠它刷新的
            self._online = max(1, self._online + random.randint(-3, 5))
            raw = {"online": self._online}
            if roll % 7 == 0:
                await self.emit(LiveEvent(kind=ev.MEMBER, user=user, source=self.name, raw=raw))
            elif roll % 11 == 0:
                await self.emit(
                    LiveEvent(kind=ev.GIFT, user=user, gift_name=random.choice(GIFTS), gift_count=random.randint(1, 3),
                              source=self.name, raw=raw)
                )
            elif roll % 5 == 0:
                await self.emit(LiveEvent(kind=ev.LIKE, user=user, like_count=random.randint(1, 5),
                                          source=self.name, raw=raw))
            elif roll % 13 == 0:
                await self.emit(LiveEvent(kind=ev.SOCIAL, user=user, raw=dict(raw, action="follow"), source=self.name))
            elif roll % 9 == 0:
                await self.emit(LiveEvent(kind=ev.ONLINE_STATS, content=str(self._online), source=self.name, raw=raw))
            else:
                questions = _questions(self.cfg)
                content = questions[self._qi % len(questions)] if questions else "这个多少钱"
                self._qi += 1
                await self.emit(LiveEvent(kind=ev.CHAT, user=user, content=content, source=self.name, raw=raw))
