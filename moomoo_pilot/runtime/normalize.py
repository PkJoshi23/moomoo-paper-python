"""Raw OpenD row normalization and ingestion filters.

This is the only place raw moomoo push shapes are converted into runtime
events, so the gateway and engine never see broker-specific field names.
Filters are pure functions of event data plus the injected clock, which keeps
them deterministic under replay.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

from moomoo_pilot.runtime.clock import Clock
from moomoo_pilot.runtime.events import OrderBookSnap, Tick

_US_PREFIX = "US."


def _finite(name: str, value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _opt_finite(name: str, value: object) -> float | None:
    if value is None:
        return None
    return _finite(name, value)


def normalize_symbol(code: object) -> str:
    """Map an OpenD code (``US.AAPL``) to the pilot symbol (``AAPL``)."""
    if not isinstance(code, str) or not code:
        raise ValueError("code must be a non-empty string")
    symbol = code[len(_US_PREFIX) :] if code.startswith(_US_PREFIX) else code
    if not symbol.isupper() or not symbol.isalnum():
        raise ValueError(f"unsupported code: {code!r}")
    return symbol


def normalize_quote_row(row: Mapping[str, object], clock: Clock) -> Tick:
    """Build a :class:`Tick` from one QUOTE push row, stamping arrival time."""
    symbol = normalize_symbol(row.get("code"))

    def required(key: str) -> float:
        if key not in row:
            raise ValueError(f"quote row missing {key!r}")
        return _finite(key, row[key])

    last = required("last_price")
    bid = required("bid_price")
    ask = required("ask_price")
    if last <= 0 or bid <= 0 or ask <= 0:
        raise ValueError("quote prices must be > 0")
    return Tick(
        symbol=symbol,
        last=last,
        bid=bid,
        ask=ask,
        arrive_ns=clock.now_ns(),
        volume=_opt_finite("volume", row.get("volume")),
        turnover=_opt_finite("turnover", row.get("turnover")),
    )


def normalize_order_book(data: Mapping[str, object], clock: Clock) -> OrderBookSnap:
    """Build an :class:`OrderBookSnap` from one ORDER_BOOK push payload."""
    return OrderBookSnap(
        symbol=normalize_symbol(data.get("code")),
        arrive_ns=clock.now_ns(),
        bids=_levels(data.get("Bid"), "Bid"),
        asks=_levels(data.get("Ask"), "Ask"),
    )


def _levels(value: object, name: str) -> tuple[tuple[float, float], ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"order book {name} must be a list of levels")
    levels: list[tuple[float, float]] = []
    for level in value:
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            raise ValueError(f"order book {name} levels must have at least price and volume")
        price = _finite(f"{name} price", level[0])
        volume = _finite(f"{name} volume", level[1])
        if price <= 0 or volume < 0:
            raise ValueError(f"order book {name} levels need price > 0 and volume >= 0")
        levels.append((price, volume))
    if not levels:
        raise ValueError(f"order book {name} must be non-empty")
    return tuple(levels)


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
