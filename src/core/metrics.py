# -*- coding: UTF-8 -*-
"""播报链路的分阶段耗时与计数器（第四步：可观测性）。

链路：弹幕到达 → 入队 → AI 首字/回复完成 → TTS 出音频 → 数字人出声 → 说完。
每段用 observe(stage, 毫秒) 记一笔样本，读的时候给 p50/p90/p95/p99 和一张固定分桶直方图，
排查「慢在哪一段、是不是排队排老了」比看总耗时有用。全部线程安全（HTTP 看板与事件循环共用）。
"""
from __future__ import annotations

import math
import threading
import time
from collections import Counter, deque
from typing import Any

STAGES = ("chat", "queue", "ai", "tts", "digital", "speak", "end_to_end")
MAX_SAMPLES = 512
# 毫秒分桶：2 秒预算下的关键刻度都在里面，超过 10 秒的都落进最后一桶
BUCKETS_MS = (20, 50, 100, 200, 500, 800, 1000, 1500, 2000, 3000, 5000, 10000)


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = max(0.0, min(1.0, ratio)) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, lo + 1)
    if hi == lo:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo]) * (1.0 - frac) + float(ordered[hi]) * frac


class StageMetrics:
    """阶段耗时环形样本 + 计数器。observe 的入参单位是毫秒。"""

    def __init__(self, max_samples: int = MAX_SAMPLES) -> None:
        self._lock = threading.Lock()
        self._max = max(16, int(max_samples or MAX_SAMPLES))
        self._samples: dict[str, deque[float]] = {stage: deque(maxlen=self._max) for stage in STAGES}
        self._counters: Counter[str] = Counter()
        self._started = time.time()

    def _series(self, stage: str) -> deque[float]:
        name = str(stage or "").strip() or "unknown"
        if name not in self._samples:
            self._samples[name] = deque(maxlen=self._max)
        return self._samples[name]

    def observe(self, stage: str, ms: float) -> None:
        """记一次耗时（毫秒）；负值 / NaN / inf 直接忽略，免得污染分位数。"""
        try:
            value = float(ms)
        except (TypeError, ValueError):
            return
        if value != value or value in (float("inf"), float("-inf")):
            return
        value = max(0.0, value)
        with self._lock:
            self._series(stage).append(value)

    def inc(self, name: str, n: int = 1) -> None:
        key = str(name or "").strip()
        if not key:
            return
        try:
            delta = int(n)
        except (TypeError, ValueError):
            delta = 1
        if delta == 0:
            return
        with self._lock:
            self._counters[key] += delta

    def counter(self, name: str) -> int:
        with self._lock:
            return int(self._counters.get(str(name or "").strip(), 0))

    def reset(self) -> None:
        with self._lock:
            for series in self._samples.values():
                series.clear()
            self._counters.clear()
            self._started = time.time()

    @staticmethod
    def _stage_view(values: list[float]) -> dict[str, Any]:
        count = len(values)
        if not count:
            return {
                "count": 0, "min": 0.0, "max": 0.0, "avg": 0.0,
                "p50": 0.0, "p90": 0.0, "p95": 0.0, "p99": 0.0,
                "histogram": [{"le": le, "count": 0} for le in BUCKETS_MS]
                + [{"le": "inf", "count": 0}],
            }
        ordered = sorted(values)
        total = sum(ordered)
        hist: list[dict[str, Any]] = []
        for le in BUCKETS_MS:
            hist.append({"le": le, "count": sum(1 for v in ordered if v <= le)})
        hist.append({"le": "inf", "count": count})
        return {
            "count": count,
            "min": round(ordered[0], 2),
            "max": round(ordered[-1], 2),
            "avg": round(total / count, 2),
            "p50": round(_percentile(ordered, 0.50), 2),
            "p90": round(_percentile(ordered, 0.90), 2),
            "p95": round(_percentile(ordered, 0.95), 2),
            "p99": round(_percentile(ordered, 0.99), 2),
            "histogram": hist,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            stages = {name: self._stage_view(list(series)) for name, series in self._samples.items()
                      if series or name in STAGES}
            counters = {str(k): int(v) for k, v in self._counters.items()}
            started = self._started
            max_samples = self._max
        return {
            "stages": stages,
            "counters": counters,
            "bucketsMs": list(BUCKETS_MS),
            "maxSamples": max_samples,
            "uptime": round(max(0.0, time.time() - started), 1),
        }

    def stage(self, name: str) -> dict[str, Any]:
        with self._lock:
            values = list(self._samples.get(str(name or "").strip(), []))
        return self._stage_view(values)


# 全局单例：broadcaster / task_engine / runtime / views 直接 import 它
metrics = StageMetrics()
