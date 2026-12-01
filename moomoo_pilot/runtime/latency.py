"""Tick-to-trade latency tracking.

Deltas are nanosecond differences between a tick's arrival stamp and the
moment an order for it was handed to the sink. Percentiles are computed over a
bounded rolling window with exact sorting; the window keeps memory flat during
long sessions.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LatencySnapshot:
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float


class LatencyTracker:
    """Rolling-window tracker of tick-to-trade deltas in nanoseconds."""

    def __init__(self, window: int = 10_000) -> None:
        if isinstance(window, bool) or not isinstance(window, int) or window < 1:
            raise ValueError("window must be a positive int")
        self._deltas: deque[int] = deque(maxlen=window)

    def record(self, tick_arrive_ns: int, sent_ns: int) -> None:
        """Record one delta; rejects non-monotonic stamps."""
        if isinstance(tick_arrive_ns, bool) or isinstance(sent_ns, bool):
            raise ValueError("timestamps must be ints")
        if sent_ns < tick_arrive_ns:
            raise ValueError("sent_ns precedes tick_arrive_ns")
        self._deltas.append(sent_ns - tick_arrive_ns)

    def snapshot(self) -> LatencySnapshot:
        if not self._deltas:
            return LatencySnapshot(count=0, p50_ms=0.0, p95_ms=0.0, p99_ms=0.0, max_ms=0.0)
        ordered = sorted(self._deltas)

        def percentile(pct: float) -> float:
            index = min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1)
            return round(ordered[index] / 1_000_000.0, 4)

        return LatencySnapshot(
            count=len(ordered),
            p50_ms=percentile(50.0),
            p95_ms=percentile(95.0),
            p99_ms=percentile(99.0),
            max_ms=round(ordered[-1] / 1_000_000.0, 4),
        )
