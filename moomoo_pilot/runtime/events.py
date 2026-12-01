"""In-memory event types for the event-driven runtime.

Every event is an immutable ``__slots__`` dataclass: pure data with validated
construction and no I/O. These are the only shapes that flow over the bus. The
two tick-usability predicates live here for the same reason: each is a pure
function of event data, so neither can diverge between a recorded and a replayed
session.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from moomoo_pilot.models import OrderIntent, Side


def _require_finite(name: str, value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _require_arrive_ns(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("arrive_ns must be a non-negative int")
    return value


def _require_symbol(value: object) -> str:
    if not isinstance(value, str) or not value or not value.isupper() or not value.isalnum():
        raise ValueError("symbol must be non-empty uppercase alphanumeric")
    return value


@dataclass(frozen=True, slots=True)
class Tick:
    """A normalized best-bid/ask quote update for one symbol."""

    symbol: str
    last: float
    bid: float
    ask: float
    arrive_ns: int
    volume: float | None = None
    turnover: float | None = None

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        for name in ("last", "bid", "ask"):
            value = _require_finite(name, getattr(self, name))
            if value <= 0:
                raise ValueError(f"{name} must be > 0")
        _require_arrive_ns(self.arrive_ns)
        if self.volume is not None:
            volume = _require_finite("volume", self.volume)
            if volume < 0:
                raise ValueError("volume must be >= 0")
        if self.turnover is not None:
            turnover = _require_finite("turnover", self.turnover)
            if turnover < 0:
                raise ValueError("turnover must be >= 0")


@dataclass(frozen=True, slots=True)
class OrderBookSnap:
    """A normalized order book snapshot: ``bids``/``asks`` are (price, volume)."""

    symbol: str
    arrive_ns: int
    bids: tuple[tuple[float, float], ...]
    asks: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        _require_symbol(self.symbol)
        _require_arrive_ns(self.arrive_ns)
        for name, levels in (("bids", self.bids), ("asks", self.asks)):
            if not isinstance(levels, tuple) or not levels:
                raise ValueError(f"{name} must be a non-empty tuple of levels")
            for level in levels:
                if not isinstance(level, tuple) or len(level) != 2:
                    raise ValueError(f"{name} levels must be (price, volume) tuples")
                price = _require_finite(f"{name} price", level[0])
                volume = _require_finite(f"{name} volume", level[1])
                if price <= 0 or volume < 0:
                    raise ValueError(f"{name} levels must have price > 0 and volume >= 0")


@dataclass(frozen=True, slots=True)
class OrderUpdate:
    """An order state push (submission, partial fill, cancel, reject)."""

    order_id: str
    symbol: str
    status: str
    qty: float
    dealt_qty: float
    price: float
    ts_ns: int

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, str) or not self.order_id:
            raise ValueError("order_id must be a non-empty string")
        _require_symbol(self.symbol)
        if not isinstance(self.status, str) or not self.status:
            raise ValueError("status must be a non-empty string")
        for name in ("qty", "dealt_qty", "price"):
            _require_finite(name, getattr(self, name))
        _require_arrive_ns(self.ts_ns)


@dataclass(frozen=True, slots=True)
class FillEvent:
    """A deal (fill) push for one order."""

    order_id: str
    symbol: str
    side: Side
    qty: float
    avg_price: float
    ts_ns: int

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, str) or not self.order_id:
            raise ValueError("order_id must be a non-empty string")
        _require_symbol(self.symbol)
        if not isinstance(self.side, Side):
            raise ValueError("side must be a Side")
        _require_finite("qty", self.qty)
        avg_price = _require_finite("avg_price", self.avg_price)
        if avg_price <= 0:
            raise ValueError("avg_price must be > 0")
        _require_arrive_ns(self.ts_ns)


@dataclass(frozen=True, slots=True)
class IntentEvent:
    """An approved intent with its decision timestamps, published to the bus."""

    intent: OrderIntent
    tick_arrive_ns: int
    decided_ns: int

    def __post_init__(self) -> None:
        if not isinstance(self.intent, OrderIntent):
            raise ValueError("intent must be an OrderIntent")
        _require_arrive_ns(self.tick_arrive_ns)
        _require_arrive_ns(self.decided_ns)


def spread_bps(bid: float, ask: float) -> float:
    """Return the bid/ask spread in basis points; raises on a crossed book."""
    if bid <= 0 or ask < bid:
        raise ValueError("book is crossed or empty")
    return (ask - bid) / bid * 10_000.0


def is_stale(arrive_ns: int, now_ns: int, max_age_ms: float) -> bool:
    """Return True when a tick sat longer than ``max_age_ms`` before processing."""
    if arrive_ns < 0 or now_ns < 0:
        raise ValueError("timestamps must be non-negative")
    return (now_ns - arrive_ns) > int(max_age_ms * 1_000_000)
