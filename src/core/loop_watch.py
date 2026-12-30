# -*- coding: UTF-8 -*-
"""事件循环卡死取证：卡住的那一刻，把事件循环线程的调用栈拍下来。

与 main.py 里的 _loop_lag_watchdog() 分工：那个协程只能**事后**报一句「卡了 N 秒」——
等它重新被调度到，堵住循环的调用早就返回了，栈上什么也看不到。2026-12 用户贴的
「事件循环卡住 58.9 秒」就是这样：前后一片安静，不知道是谁堵的。

卡住期间**别的线程照样能跑**，所以真正能定位的是这里：一条守护线程盯着心跳
（心跳由 asyncio 那边的 watchdog 每次醒来更新），超过阈值就用 sys._current_frames()
把事件循环线程的栈拍下来，一行「卡在 <文件>:<行> in <函数>」写进日志。

两种情况必须分开，不然会冤枉好代码：

- **同步调用堵住循环**：采样线程还在跑 → 栈里直接看到是哪个函数哪一行
  （ffmpeg / sounddevice 枚举 / 大文件 IO / future.result() 之类）；
- **整机休眠 / 进程被挂起**：采样线程自己也睡过去了，醒来时「距上次采样」远大于
  采样间隔 → 记成 paused，日志说「整个进程被挂起，不是代码堵的」（老日志里
  那条「卡住 53733 秒」就是笔记本合盖过夜）。

纯 Python 死循环占着 GIL 时采样线程也会被饿住，看起来和挂起一样——这种情况日志
写的是「采样线程也被冻住」，不硬指某个函数。
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from loguru import logger

# 项目根：栈里的路径尽量写成相对它的形式，日志短、能直接对着代码找
_ROOT = Path(__file__).resolve().parents[2]
# 本模块自己的帧不算「堵住循环的调用」，抓栈时剔掉（heartbeat 恰好落在采样瞬间时也是如此）
_SELF = Path(__file__).resolve()

# 一次卡住只打一次完整栈：抓到的就是「卡住前几秒」的那一帧，再往后没新信息，只是刷屏
# 8 帧不够：asyncio.create_subprocess_exec → CreateProcess 光标准库就有 8 帧，
# 会被截得只剩「最后一行是 CreateProcess」，看不到是谁调用的（2026-12-16 用户日志）。
_STACK_DEPTH = 16


def _short(path: str) -> str:
    """尽量写成相对项目根的路径；库文件（site-packages）保留原样。"""
    try:
        return str(Path(path).resolve().relative_to(_ROOT))
    except (ValueError, OSError):
        return path


class LoopWatch:
    """心跳 + 守护采样线程：事件循环卡住时把它的栈拍下来。

    clock 可注入，测试里用假时钟驱动 sample() 就行，不用真睡。
    """

    def __init__(self, threshold: float = 0.95, sample: float = 0.5,
                 clock: Callable[[], float] = time.monotonic) -> None:
        # 抓栈阈值必须**低于** watchdog 的告警阈值（main.py 里 lag > 1.0 就报）：
        # lag 是扣掉 0.5 秒 sleep 的净值，1.0 秒的 lag ≈ 真堵 1.5 秒。阈值定在
        # 2.0 时，1.0~2.0 秒的卡顿只会得到一句「没抓到栈」——2026-12-09 那条
        # 「事件循环卡住 1.3 秒：没抓到栈」就是这么来的。0.95 秒 + 0.5 秒采样
        # 间隔，保证任何会被 watchdog 报出来的卡顿都在卡住期间拍到了栈。
        self.threshold = float(threshold)     # 卡多久算卡住
        self.interval = float(sample)         # 采样间隔（别叫 sample：和下面的采样方法重名）
        self.clock = clock
        self.loop_ident = 0                   # 事件循环线程
        self.paused = 0.0                     # 采样线程被冻住的最长时间（>0 = 整机挂起）
        self.where = ""                       # 「文件:行 in 函数」
        self.detail = ""                      # 完整栈（多行）
        self.stall_len = 0.0                  # 这一轮卡住多久
        self.dumped = False                   # 这一轮已经打过栈
        self.dumped_at = 0.0                  # 栈是什么时候拍的（旧的结论不许拿来解释新的卡顿）
        self.stalled_since = 0.0
        self.paused_at = 0.0                  # 最近一次「采样线程被冻住」是什么时候
        self._beat = 0.0
        self._last_sample = 0.0
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None

    # ── 生命周期 ──
    def start(self, thread: bool = True) -> None:
        """在事件循环线程里调（记下它是哪条线程），并把采样线程拉起来。"""
        self.loop_ident = threading.get_ident()
        self._beat = self.clock()
        self._last_sample = self._beat
        if not thread or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="loop-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._closing.set()
        thread = self._thread
        if thread is not None:
            thread.join(1.0)

    def heartbeat(self) -> None:
        """循环还活着的证据（asyncio 那边每次醒来调一次）。"""
        self._beat = self.clock()

    # ── 采样 ──
    def _run(self) -> None:
        while not self._closing.wait(self.interval):
            try:
                self.sample()
            except Exception as exc:  # pragma: no cover - 取证线程不许把进程带崩
                logger.debug("事件循环取证采样失败（忽略）：{}", exc)

    def sample(self) -> None:
        """拍一次：判定「卡住 / 挂起 / 正常」，卡住就把栈抓下来。"""
        now = self.clock()
        step = now - self._last_sample
        self._last_sample = now
        if step - self.interval > max(1.0, self.interval * 2.0):
            # 采样线程自己都睡过头了：整机休眠 / 进程被挂起（或别的线程独占 GIL）。
            # 这时心跳的那点偏差是被冻住的，不算「同步调用堵住循环」。
            self.paused = max(self.paused, step - self.interval)
            self.paused_at = now
            self._beat = now
            self.stalled_since = 0.0
            return
        stall = now - self._beat
        if stall <= self.threshold:
            if self.stalled_since:      # 这一轮卡住结束了（结论留着给 watchdog 用）
                self.stalled_since = 0.0
                self.dumped = False
            return
        if not self.stalled_since:      # 新一轮卡住：记起点，清掉上一轮的结论
            self.stalled_since = self._beat
            self.stall_len = stall
            self.where = ""
            self.detail = ""
            self.dumped = False
            self.paused = 0.0
        self.stall_len = max(self.stall_len, stall)
        if not self.dumped:
            self._dump(stall)

    def _dump(self, stall: float) -> None:
        """把事件循环线程当前的栈记下来（自外向内，**最后一行**才是堵住循环的调用）。"""
        self.dumped = True
        self.dumped_at = self.clock()
        frame = sys._current_frames().get(self.loop_ident)
        if frame is None:  # pragma: no cover - 线程还没起 / 已经退出
            return
        summary = [f for f in traceback.extract_stack(frame)
                   if Path(f.filename).resolve() != _SELF][-_STACK_DEPTH:]
        if not summary:  # pragma: no cover
            return
        top = summary[-1]
        self.where = "%s:%d in %s" % (_short(top.filename), top.lineno, top.name)
        self.detail = "\n".join(
            "  %s:%d in %s   %s" % (_short(f.filename), f.lineno, f.name, (f.line or "").strip())
            for f in summary
        )
        logger.warning("事件循环卡住 {:.1f} 秒，卡在这里（自外向内，最后一行是凶手）：\n{}",
                       stall, self.detail)

    # ── 给 watchdog 拼日志 ──
    def suspended(self, lag: float, since: float | None = None) -> bool:
        """这 N 秒是不是整机休眠 / 进程被挂起造成的（采样线程同时被冻住）。

        watchdog 据此决定日志级别：休眠不是代码问题，天天报 WARNING 只会淹没真正的卡死。
        since 是这次卡顿的时间窗口起点：传了它就只认窗口内记下的 paused，
        否则一小时前合盖留下的那条记录会把后来真正的代码卡死也降成 DEBUG 吞掉。
        """
        if since is not None and self.paused_at < since:
            return False
        return self.paused >= max(1.0, lag - 2.0)

    def describe(self, lag: float, since: float | None = None) -> str:
        """一句人话说明这 N 秒是谁造成的（找不到就说找不到，别瞎指）。

        since 同理：只有窗口内拍到的栈才配解释这次卡顿。卡顿恢复后心跳一更新，
        stall 就归零了，但 where / stall_len 会留着给 watchdog 转述——不按时间
        过滤的话，上一轮抓到的函数会被安到后面任何一次短卡顿头上。
        """
        if self.suspended(lag, since):
            return ("整机休眠 / 进程被挂起（采样线程同时被冻住 {:.1f} 秒），不是同步调用堵的"
                    .format(self.paused))
        if (self.where
                and self.stall_len + 0.5 >= lag
                and (since is None or self.dumped_at >= since)):
            return "同步调用堵住了 asyncio，卡在 {}（完整栈见上一条 WARNING）".format(self.where)
        return ("没抓到栈（采样线程这轮没看到超过 {:.1f} 秒的停顿：可能整机休眠，"
                "或被纯 Python 死循环占着 GIL 一起冻住了）".format(self.threshold))


__all__ = ["LoopWatch"]