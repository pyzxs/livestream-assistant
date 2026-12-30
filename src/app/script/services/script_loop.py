# -*- coding: UTF-8 -*-
"""直播话术循环。

取材来自「直播话术」目录（没有就用实时代理里粘的话术），
按播放模式决定是原样念、让 AI 改写，还是让 AI 现写新的；
间隔时间、首尾顺序、预合成批量都在这里控制。
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Any

from loguru import logger

from src.core.events import Outbound, bus
from src.app.library.services.library_service import all_lines
from src.core.utils import pick

# 三档对应三种实际行为：0 念原话术、1 让 AI 改写原话术、4 让 AI 按提示词写新话术。
# 值 2/3 是历史档位（原话术循环 / AI改写），配置加载时由 _migrate 收敛成 0/1。
PLAY_MODE_KEYS = {
    0: "normal",
    1: "original_rewrite",
    4: "new_rewrite",
}

# 需要调用 AI 的模式：这些模式的句子会提前生成进缓冲池
AI_MODES = ("original_rewrite", "new_rewrite")

# 取材来源：auto=轮播池优先（池子空时才回落到话术条目 → 话术库），其余三种显式指定
SOURCES = ("auto", "items", "library", "pool")

SOURCE_LABELS = {
    "auto": "自动（轮播池优先）",
    "items": "话术条目",
    "library": "话术库",
    "pool": "实时话术轮播池",
}


# 轮播池里「插的是音频素材」的行前缀：@audio:文件名.wav
# 2026-11-29 用户：音频素材可以「插入轮播池」，插入的是音频文件本身（播的时候直接放，不再走 TTS）
POOL_AUDIO_PREFIX = "@audio:"


def pool_audio_name(line: Any) -> str:
    """这一行如果是音频素材行，返回文件名（不含前缀）；否则空串。"""
    raw = str(line or "").strip()
    if not raw.startswith(POOL_AUDIO_PREFIX):
        return ""
    return raw[len(POOL_AUDIO_PREFIX):].strip()


AUDIO_SUFFIXES = (".wav", ".mp3", ".m4a", ".flac", ".ogg")

# 话术轮播的队列背压（2026-12 提速）：队列里排着的待播条目达到这个数就先不入新话术。
# 以前每 2~5 秒无条件入一条，主播听得慢时一积压就是 3~6 条，AI 回复虽然优先级更高，
# 仍要排在正在播的那条和一堆旧话术后面。留 2 条（约等于当前播 + 下一条）已经能无缝衔接，
# AI 回复进队后马上就有位置。
SCRIPT_QUEUE_LIMIT = 2


def _pool_audio_path(line: Any) -> "Path | None":
    """这一行是不是「音频素材」：是就返回 data/直播话术 下的真实文件。

    两种写法都认：@audio:文件名.wav（显式前缀）、直接写文件名 xxx.wav
    （用户 2026-11-29：插入轮播池后「话术就是文件名」）。找不到文件返回 None，按普通文本合成。
    """
    from pathlib import Path

    raw = str(line or "").strip()
    name = pool_audio_name(raw) or raw
    if not name or not name.lower().endswith(AUDIO_SUFFIXES):
        return None
    parts = Path(name).parts
    if Path(name).is_absolute() or ".." in parts:
        return None
    try:
        from src.config.settings import DATA_DIR
    except Exception:  # noqa: BLE001 - 配置层异常不该让播报挂掉
        return None
    base = (DATA_DIR / "直播话术").resolve()
    target = (base / name).resolve()
    if target != base and base not in target.parents:
        return None
    if not target.is_file() and "/" not in name and "\\" not in name:
        # 旧轮播池只存了文件名，素材实际在「直播话术/<分组>/」里：唯一匹配就认它
        matches = [p for p in base.glob("*/" + name) if p.is_file()]
        if len(matches) == 1:
            target = matches[0]
    return target if target.is_file() else None


def _split_text(text: Any) -> list[str]:
    """把多行文本切成非空句子（轮播池 / 话术条目共用）。"""
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def _split_pool_text(text: Any) -> list[str]:
    """轮播池专用：每行可带「场景<TAB>话术」前缀（界面表格的场景列），播报只念 TAB 后的话术。

    场景只用于界面上分组，念出来就穿帮了；老数据没有 TAB，整行都是话术。
    """
    out: list[str] = []
    for raw in str(text or "").splitlines():
        if "\t" in raw:
            body = raw.split("\t", 1)[1].strip()
        else:
            body = raw.strip()
        if body:
            out.append(body)
    return out


class ScriptLoop:
    def __init__(self, cfg, ai, broadcaster, tts) -> None:
        self.cfg = cfg
        self.ai = ai
        self.broadcaster = broadcaster
        self.tts = tts
        self._task: asyncio.Task | None = None
        self._prefetch_task: asyncio.Task | None = None
        self._running = False
        self._index = 0
        self._round = 0
        self._played = 0          # 本轮开始后已经播出去的条数（判断「播完一遍」用）
        self._pool: list[str] = []
        self._fill_task: asyncio.Task | None = None
        self._last_error = ""
        self._source = "auto"

    # ── 素材 ──
    def set_source(self, source: str | None) -> str:
        """切换取材来源，返回实际生效的来源。

        「实时话术」页的轮播池以前永远排不上号（库里有话术就只播库里的），
        所以开播时可以显式指定 pool；换源时序号 / 轮数 / 缓冲池一起归零。

        2026-12：界面上只剩「轮播池」可编辑（「音频话术」「话术条目」都不再提供），
        所以 auto 的含义改成**轮播池优先**——池子里有内容就是 pool，间隔 / 状态 /
        队列来源也一并按 pool 算；池子空着才回落到老的话术条目 → 话术库。
        """
        wanted = str(source or "").strip().lower()
        wanted = wanted if wanted in SOURCES else "auto"
        if wanted == "auto" and _split_pool_text(self.cfg.realtime_script.content):
            wanted = "pool"
        if wanted != self._source:
            logger.info("话术取材来源切换：{} → {}", self._source, wanted)
            self._source = wanted
            self._index = 0
            self._round = 0
            self._played = 0
            self._pool = []
        return self._source

    def source(self) -> str:
        return self._source

    def items(self) -> list[str]:
        if self._source == "items":
            return _split_text("\n".join(str(x) for x in (self.cfg.script.items or [])))
        if self._source == "library":
            return all_lines("script")
        if self._source == "pool":
            return _split_pool_text(self.cfg.realtime_script.content)
        # auto：只在轮播池为空时走到这里（set_source 已经把有内容的 auto 变成 pool），
        # 所以保留老的两级兜底：话术条目 → 话术库
        lines = _split_text("\n".join(str(x) for x in (self.cfg.script.items or [])))
        if lines:
            return lines
        lines = all_lines("script")
        if lines:
            return lines
        return _split_pool_text(self.cfg.realtime_script.content)

    def mode(self) -> str:
        return PLAY_MODE_KEYS.get(int(self.cfg.realtime_script.play_mode or 0), "normal")

    @property
    def running(self) -> bool:
        """轮播是不是开着（runtime 用它决定「暂停 → 继续」时要不要把轮播接回来）"""
        return self._running

    # ── 生命周期 ──
    async def start(self) -> None:
        if self._running:
            return
        if not self.items():
            if self._source == "pool":
                raise RuntimeError("实时话术轮播池为空，请先在「实时话术」页填入话术")
            if self._source == "items":
                raise RuntimeError("话术条目为空，请先勾选要轮播的话术")
            raise RuntimeError("直播话术为空，请先在「话术管理」里添加话术")
        self._running = True
        self._played = 0
        self._pool = []
        self._task = asyncio.create_task(self._loop(), name="script-loop")
        self._fill_task = asyncio.create_task(self._fill(), name="script-fill")
        self._prefetch_task = asyncio.create_task(self.prefetch(), name="script-prefetch")
        logger.info("话术循环已启动（模式：{}，共 {} 条，缓冲 {} 条）",
                    self.mode(), len(self.items()), self._buffer_size())

    async def stop(self) -> None:
        tasks = (self._task, self._fill_task, self._prefetch_task)
        for task in tasks:
            if task is not None:
                task.cancel()
        for task in tasks:
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._task = None
        self._fill_task = None
        self._prefetch_task = None
        self._pool = []
        self._running = False
        logger.info("话术循环已停止")

    # ── 主循环 ──
    def _intervals(self) -> tuple[float, float]:
        """播报间隔：轮播池用「实时话术」页的间隔控件，其它来源用话术轮播的间隔。

        以前只读 cfg.script.min_interval/max_interval，实时话术页那两个输入框
        写了配置却没有任何读取者（死控件）。
        """
        conf = self.cfg.realtime_script if self._source == "pool" else self.cfg.script
        low = max(0.5, float(conf.min_interval or 2))
        return low, max(low, float(conf.max_interval or low))

    def _loop_wait(self) -> float:
        """播完一条后额外停顿；轮播池的间隔已由 min/max 体现，不再叠加。"""
        if self._source == "pool":
            return 0.0
        return max(0.0, float(self.cfg.script.loop_interval or 0))

    async def _wait_for_room(self) -> bool:
        """队列积压时先等腾出位置再生成/入下一条；返回 False 表示循环已停。

        只在 broadcaster 真有 queue_size 时生效：测试/老替身没有这个属性就照旧直接放行。
        """
        while self._running:
            try:
                size = int(self.broadcaster.queue_size)
            except Exception:  # noqa: BLE001 - 拿不到队列长度就不做背压，保持老行为
                return True
            if size < SCRIPT_QUEUE_LIMIT:
                return True
            await asyncio.sleep(0.25)
        return False

    async def _loop(self) -> None:  # noqa: D401
        while self._running:
            low, high = self._intervals()
            await asyncio.sleep(random.uniform(low, high))
            if not await self._wait_for_room():
                return
            try:
                text = await self._next_text()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("生成话术失败：{}", exc)
                continue
            if not text:
                continue
            # 2026-11-29 用户：轮播池里可以插「音频素材」——那一行写的是 @audio:文件名.wav，
            # 播这一句时直接放那个音频文件（不再走 TTS），文本列显示文件名本身。
            audio = _pool_audio_path(text)
            if audio is not None:
                # 2026-11-29 用户：音频素材行不是「话术」，用「音频文件」这个类型入队——
                # 否则会被「抑制话术」开关整条丢掉（日志里刷「该类型播报已被抑制（script）」）。
                await self.broadcaster.enqueue(Outbound(
                    category="file", text=audio.name, source="script",
                    meta={"mode": self.mode(), "from": self._source, "wav": str(audio)},
                ))
                self._played += 1
                if self._pass_done():
                    await self._stop_once()
                    return
                await asyncio.sleep(self._loop_wait())
                continue
            await self.broadcaster.enqueue(Outbound(category="script", text=text, source="script",
                                                    meta={"mode": self.mode(), "from": self._source}))
            self._played += 1
            if self._pass_done():
                await self._stop_once()
                return
            await asyncio.sleep(self._loop_wait())

    def _loop_play(self) -> bool:
        """循环播放开关：True=播完从头继续，False=播完一遍就停。"""
        return bool(getattr(self.cfg.realtime_script, "loop_play", True))

    def _pass_done(self) -> bool:
        """播完一遍没有。

        只在轮播池生效——这个开关就摆在「实时话术」页的轮播控制条上，
        话术文件 / 整个话术库那两个页还有自己的播放控制，不该被它悄悄停掉。
        """
        if self._source != "pool" or self._loop_play():
            return False
        total = len(self.items())
        return total > 0 and self._played >= total

    async def _stop_once(self) -> None:
        """播完一遍后自停。

        不能调 self.stop()：那是要 cancel 并 await 三个 task 的，而我们自己就在
        _loop 里，等于 cancel 掉当前 task，会抛 CancelledError。
        """
        self._running = False
        for task in (self._fill_task, self._prefetch_task):
            if task is not None:
                task.cancel()
        self._fill_task = None
        self._prefetch_task = None
        self._task = None
        self._pool = []
        logger.info("话术循环播完一遍（{} 条），没开循环，已自动停止", self._played)
        bus.publish({"type": "script", "status": self.status()})

    async def _next_text(self) -> str:
        mode = self.mode()
        items = self.items()
        if not items and mode != "new_rewrite":
            return ""
        if mode in AI_MODES:
            if self._pool:
                return self._pool.pop(0)
            # 开了缓冲但池子空了：勾了「缓冲空了念原话术」就先念原话术顶上，保证不断播
            if self._buffer_size() > 0 and self.cfg.realtime_script.original_loop_enabled and items:
                return self._take(items)
            return await self._generate(mode)
        if not items:
            return ""
        return self._take(items)

    async def _generate(self, mode: str) -> str:
        if mode == "new_rewrite":
            return await self.ai.generate_script(self.cfg.realtime_script.prompt or "")
        items = self.items()
        if not items:
            return ""
        return await self.ai.rewrite(self._take(items))

    def _take(self, items: list[str]) -> str:
        conf = self.cfg.script
        if conf.loop_mode == "random":
            return pick(items)
        text = items[self._index % len(items)]
        self._index += 1
        if self._index % len(items) == 0:
            self._round += 1
        return text

    def _buffer_size(self) -> int:
        """「缓冲条数」= 提前生成好多少句等着播，0 表示不缓冲、现生成现播。"""
        try:
            return max(0, min(20, int(self.cfg.realtime_script.buffer_size or 0)))
        except (TypeError, ValueError):
            return 0

    # ── 缓冲池 ──
    async def _fill(self) -> None:
        while self._running:
            try:
                if self.mode() in AI_MODES:
                    size = self._buffer_size()
                    while self._running and len(self._pool) < size:
                        text = await self._generate(self.mode())
                        if text:
                            self._pool.append(text)
                        else:
                            await asyncio.sleep(1.0)
                        if len(self._pool) < size:
                            await asyncio.sleep(max(0.5, float(self.cfg.script.synthesis.sleep_seconds or 1.0)))
                elif self._pool:
                    self._pool.clear()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = str(exc)
                logger.debug("缓冲池生成失败：{}", exc)
                await asyncio.sleep(2.0)
            await asyncio.sleep(1.0)

    # ── 预合成 ──
    async def prefetch(self) -> None:
        """提前把接下来几条话术合成好，播报时直接命中缓存。"""
        conf = self.cfg.script.synthesis
        batch = max(1, int(conf.batch_size or 3))
        sleep = max(0.0, float(conf.sleep_seconds or 1.0))
        while self._running:
            items = self.items()
            if not items:
                await asyncio.sleep(3)
                continue
            start = self._index
            for offset in range(batch):
                text = items[(start + offset) % len(items)]
                try:
                    await self.tts.synthesize_wav(text)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("预合成失败（{}）：{}", text[:16], exc)
                await asyncio.sleep(sleep)
            await asyncio.sleep(max(5.0, float(self.cfg.script.loop_interval or 3) * 2))

    def status(self) -> dict[str, Any]:
        total = len(self.items())
        low, high = self._intervals()
        return {
            "running": self._running,
            "source": self._source,
            "sourceLabel": SOURCE_LABELS.get(self._source, self._source),
            "intervals": [low, high],
            "mode": self.mode(),
            "modeIndex": int(self.cfg.realtime_script.play_mode or 0),
            "index": self._index % total if total else 0,
            "round": self._round,
            "total": total,
            "loopMode": self.cfg.script.loop_mode,
            "buffered": len(self._pool),
            "bufferSize": self._buffer_size(),
            "originalLoop": bool(self.cfg.realtime_script.original_loop_enabled),
            "loopPlay": self._loop_play(),
            "played": self._played,
            "error": self._last_error,
            "checkedAt": time.time(),
        }
