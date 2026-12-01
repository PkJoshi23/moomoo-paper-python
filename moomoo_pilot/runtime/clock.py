"""Clock abstractions for the event-driven runtime.

All runtime code reads time through :class:`Clock`; only :class:`LiveClock`
touches ``time.perf_counter_ns`` and only :class:`ReplayClock`` maps recorded
wall timestamps onto a monotonic virtual counter. This keeps live and replay
runs on identical engine code.
"""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    """Monotonic nanosecond clock."""

    def now_ns(self) -> int: ...


class LiveClock:
    """Real monotonic clock backed by :func:`time.perf_counter_ns`."""

    def now_ns(self) -> int:
        return time.perf_counter_ns()


class ReplayClock:
    """Virtual clock mapped from recorded wall timestamps.

    The first :meth:`advance_to` call establishes the origin; subsequent calls
    move virtual time forward by the recorded gaps. Out-of-order timestamps
    clamp instead of going backwards, so behavior depends only on event order.
    """

    def __init__(self) -> None:
        self._origin_ns: int | None = None
        self._ns = 0

    def advance_to(self, wall_ns: int) -> None:
        if isinstance(wall_ns, bool) or not isinstance(wall_ns, int) or wall_ns < 0:
            raise ValueError("wall_ns must be a non-negative int")
        if self._origin_ns is None:
            self._origin_ns = wall_ns
        self._ns = max(self._ns, wall_ns - self._origin_ns)

    def now_ns(self) -> int:
        return self._ns
