"""Raw OpenD row normalization and ingestion filters.

This is the only place raw moomoo push shapes are converted into runtime
events, so the gateway and engine never see broker-specific field names.
Filters are pure functions of event data plus the injected clock, which keeps
them deterministic under replay.

Two of these helpers exist only on the live path and are deliberately absent
from replay: :class:`QuoteMerger` (replay logs already hold merged ticks) and
:class:`FillTracker` (replay logs already hold fill events).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from moomoo_pilot.models import Side
from moomoo_pilot.runtime.clock import Clock
from moomoo_pilot.runtime.events import FillEvent, OrderBookSnap, OrderUpdate, Tick

_US_PREFIX = "US."
_REALTIME = "REALTIME"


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


@dataclass(frozen=True, slots=True)
class LastPush:
    """A last-price update from the QUOTE or TICKER push.

    Neither push carries bid/ask, so this is not a :class:`Tick`; it is the
    half a tick that :class:`QuoteMerger` pairs with the ORDER_BOOK push.
    Fields are validated by the normalizers that build it.
    """

    symbol: str
    last: float
    arrive_ns: int
    volume: float | None = None
    turnover: float | None = None


def normalize_quote_push(row: Mapping[str, object], clock: Clock) -> LastPush:
    """Build a :class:`LastPush` from one QUOTE push row, stamping arrival time.

    The QUOTE push carries ``last_price`` but no bid/ask, which is why ticks
    need the ORDER_BOOK push as well.
    """
    symbol = normalize_symbol(row.get("code"))
    if "last_price" not in row:
        raise ValueError("quote row missing 'last_price'")
    last = _finite("last_price", row["last_price"])
    if last <= 0:
        raise ValueError("quote prices must be > 0")
    return LastPush(
        symbol=symbol,
        last=last,
        arrive_ns=clock.now_ns(),
        volume=_opt_finite("volume", row.get("volume")),
        turnover=_opt_finite("turnover", row.get("turnover")),
    )


def normalize_ticker_push(row: Mapping[str, object], clock: Clock) -> LastPush:
    """Build a :class:`LastPush` from one TICKER (trade print) row.

    Rows backfilled after a reconnect carry ``push_data_type`` BYDISCONN or
    CACHE. Those prints are historical, so they raise here and are dropped:
    using them as an exit trigger would act on a price from before the gap.
    """
    symbol = normalize_symbol(row.get("code"))
    push_type = row.get("push_data_type")
    if push_type is not None and str(push_type) != _REALTIME:
        raise ValueError(f"ticker push is not realtime: {push_type!r}")
    if "price" not in row:
        raise ValueError("ticker row missing 'price'")
    price = _finite("price", row["price"])
    if price <= 0:
        raise ValueError("ticker price must be > 0")
    return LastPush(
        symbol=symbol,
        last=price,
        arrive_ns=clock.now_ns(),
        volume=_opt_finite("volume", row.get("volume")),
        turnover=_opt_finite("turnover", row.get("turnover")),
    )


def normalize_side(value: object) -> Side:
    """Map an OpenD ``trd_side`` to :class:`Side`; anything but SELL raises."""
    text = str(value).upper()
    if text.startswith("BUY"):
        return Side.BUY
    if text.startswith("SELL"):
        return Side.SELL
    raise ValueError(f"unsupported trd_side: {value!r}")


class QuoteMerger:
    """Assemble Ticks from the last-price and order-book feeds.

    OpenD splits what the engine needs across two pushes: QUOTE/TICKER give a
    fresh last price with no bid/ask, ORDER_BOOK gives both sides with no last.
    A tick is emitted only once both halves exist for the symbol, and its
    ``arrive_ns`` is the newer of the two so the staleness gate keeps measuring
    thread-bridge latency rather than feed cadence. A silent feed is caught by
    the watchdog, not by per-field age checks.
    """

    def __init__(self) -> None:
        self._last: dict[str, LastPush] = {}
        self._book: dict[str, OrderBookSnap] = {}

    def on_last(self, push: LastPush) -> Tick | None:
        self._last[push.symbol] = push
        return self._merge(push.symbol)

    def on_book(self, snap: OrderBookSnap) -> Tick | None:
        self._book[snap.symbol] = snap
        return self._merge(snap.symbol)

    def _merge(self, symbol: str) -> Tick | None:
        push = self._last.get(symbol)
        book = self._book.get(symbol)
        if push is None or book is None:
            return None
        bid = book.bids[0][0]
        ask = book.asks[0][0]
        if ask < bid:
            # A crossed book is untradeable and spread_bps would raise on it,
            # which would take down the event pump mid-drain.
            return None
        return Tick(
            symbol=symbol,
            last=push.last,
            bid=bid,
            ask=ask,
            arrive_ns=max(push.arrive_ns, book.arrive_ns),
            volume=push.volume,
            turnover=push.turnover,
        )


class FillTracker:
    """Derive fills from order pushes, because SIMULATE sends no deal push.

    Moomoo documents deals pushes for real accounts only, so the incremental
    ``dealt_qty`` on each order push is the fill signal for the paper account.
    """

    def __init__(self) -> None:
        self._dealt: dict[str, float] = {}

    def on_update(self, update: OrderUpdate, side: Side, avg_price: float) -> FillEvent | None:
        """Return the newly dealt quantity for ``update``, or None if none."""
        previous = self._dealt.get(update.order_id, 0.0)
        delta = update.dealt_qty - previous
        self._dealt[update.order_id] = max(previous, update.dealt_qty)
        if delta <= 0 or avg_price <= 0:
            return None
        return FillEvent(
            order_id=update.order_id,
            symbol=update.symbol,
            side=side,
            qty=delta,
            avg_price=avg_price,
            ts_ns=update.ts_ns,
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
