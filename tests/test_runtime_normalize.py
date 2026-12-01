"""Tests for raw OpenD row normalization and ingestion filters."""

from __future__ import annotations

import pytest

from moomoo_pilot.models import Side
from moomoo_pilot.runtime.clock import ReplayClock
from moomoo_pilot.runtime.events import OrderUpdate
from moomoo_pilot.runtime.normalize import (
    FillTracker,
    QuoteMerger,
    is_stale,
    normalize_order_book,
    normalize_quote_push,
    normalize_side,
    normalize_symbol,
    normalize_ticker_push,
    spread_bps,
)


class FixedClock:
    def __init__(self, ns: int) -> None:
        self._ns = ns

    def now_ns(self) -> int:
        return self._ns


def test_normalize_symbol_strips_us_prefix() -> None:
    assert normalize_symbol("US.AAPL") == "AAPL"
    assert normalize_symbol("AAPL") == "AAPL"
    with pytest.raises(ValueError):
        normalize_symbol("US.aapl")
    with pytest.raises(ValueError):
        normalize_symbol("")


def test_normalize_quote_push_has_no_bid_ask() -> None:
    """The OpenD QUOTE push carries last price only; bid/ask come from the book."""
    clock = FixedClock(777)
    push = normalize_quote_push(
        {"code": "US.AAPL", "last_price": 190.2, "volume": 5, "turnover": 951.0}, clock
    )
    assert push.symbol == "AAPL"
    assert push.last == 190.2
    assert push.arrive_ns == 777
    assert push.volume == 5.0
    assert push.turnover == 951.0


def test_normalize_quote_push_requires_a_useful_last_price() -> None:
    clock = FixedClock(0)
    with pytest.raises(ValueError):
        normalize_quote_push({"code": "US.AAPL"}, clock)
    with pytest.raises(ValueError):
        normalize_quote_push({"code": "US.AAPL", "last_price": 0.0}, clock)
    with pytest.raises(ValueError):
        normalize_quote_push({"code": "US.aapl", "last_price": 1.0}, clock)


def test_normalize_ticker_push_accepts_realtime_prints() -> None:
    clock = FixedClock(42)
    push = normalize_ticker_push(
        {"code": "US.AAPL", "price": 190.3, "volume": 100, "push_data_type": "REALTIME"}, clock
    )
    assert push.last == 190.3
    assert push.arrive_ns == 42


def test_normalize_ticker_push_rejects_backfill_after_reconnect() -> None:
    """BYDISCONN/CACHE prints are historical; feeding them would trigger on old prices."""
    clock = FixedClock(0)
    for stale in ("BYDISCONN", "CACHE", "N/A"):
        with pytest.raises(ValueError):
            normalize_ticker_push(
                {"code": "US.AAPL", "price": 190.3, "push_data_type": stale}, clock
            )
    with pytest.raises(ValueError):
        row = {"code": "US.AAPL", "price": 0.0, "push_data_type": "REALTIME"}
        normalize_ticker_push(row, clock)


def test_normalize_side_maps_trd_side_strings() -> None:
    assert normalize_side("BUY") is Side.BUY
    assert normalize_side("SELL_SHORT") is Side.SELL
    with pytest.raises(ValueError):
        normalize_side("")


class SteppingClock:
    def __init__(self, start: int = 0, step: int = 1) -> None:
        self._ns = start
        self._step = step

    def now_ns(self) -> int:
        self._ns += self._step
        return self._ns


def _book(clock: SteppingClock, bid: float, ask: float) -> object:
    return normalize_order_book(
        {"code": "US.AAPL", "Bid": [(bid, 100, 1, {})], "Ask": [(ask, 50, 1, {})]}, clock
    )


def test_merger_waits_for_both_halves_of_a_quote() -> None:
    """No tick until a book and a last price exist; neither push alone is enough."""
    clock = SteppingClock()
    merger = QuoteMerger()
    push = normalize_quote_push({"code": "US.AAPL", "last_price": 190.2}, clock)
    assert merger.on_last(push) is None
    assert merger.on_book(_book(clock, 190.1, 190.3)) is not None


def test_merger_emits_a_tick_on_either_arrival_order() -> None:
    clock = SteppingClock()
    merger = QuoteMerger()
    assert merger.on_book(_book(clock, 190.1, 190.3)) is None
    tick = merger.on_last(normalize_quote_push({"code": "US.AAPL", "last_price": 190.25}, clock))
    assert tick is not None
    assert (tick.last, tick.bid, tick.ask) == (190.25, 190.1, 190.3)


def test_merger_arrive_ns_tracks_the_newer_half() -> None:
    clock = SteppingClock(start=1000, step=10)
    merger = QuoteMerger()
    push = normalize_quote_push({"code": "US.AAPL", "last_price": 190.2}, clock)  # 1010
    assert merger.on_last(push) is None
    tick = merger.on_book(_book(clock, 190.1, 190.3))  # 1020
    assert tick is not None
    assert tick.arrive_ns == 1020


def test_merger_drops_a_crossed_book_instead_of_raising() -> None:
    """A crossed book would make spread_bps raise inside the engine and kill the pump."""
    clock = SteppingClock()
    merger = QuoteMerger()
    merger.on_last(normalize_quote_push({"code": "US.AAPL", "last_price": 190.2}, clock))
    assert merger.on_book(_book(clock, 190.5, 190.2)) is None


def test_merger_replaces_the_newest_last_price_per_symbol() -> None:
    clock = SteppingClock()
    merger = QuoteMerger()
    book = _book(clock, 190.1, 190.3)
    merger.on_last(normalize_quote_push({"code": "US.AAPL", "last_price": 190.2}, clock))
    merger.on_book(book)
    tick = merger.on_last(normalize_quote_push({"code": "US.AAPL", "last_price": 191.0}, clock))
    assert tick is not None
    assert tick.last == 191.0
    assert tick.bid == 190.1


def test_fill_tracker_derives_fills_from_order_pushes() -> None:
    """SIMULATE sends no deal push, so dealt_qty deltas are the only fill signal."""
    tracker = FillTracker()
    first = OrderUpdate(
        order_id="1", symbol="AAPL", status="SUBMITTED", qty=5, dealt_qty=0, price=190.2, ts_ns=1
    )
    assert tracker.on_update(first, Side.BUY, 0.0) is None
    partial = OrderUpdate(
        order_id="1", symbol="AAPL", status="PART FILLED", qty=5, dealt_qty=2, price=190.2, ts_ns=2
    )
    fill = tracker.on_update(partial, Side.BUY, 190.1)
    assert fill is not None
    assert (fill.qty, fill.avg_price, fill.side) == (2, 190.1, Side.BUY)
    more = OrderUpdate(
        order_id="1", symbol="AAPL", status="PART FILLED", qty=5, dealt_qty=5, price=190.2, ts_ns=3
    )
    assert tracker.on_update(more, Side.BUY, 190.15).qty == 3


def test_fill_tracker_ignores_replayed_and_degenerate_pushes() -> None:
    tracker = FillTracker()
    filled = OrderUpdate(
        order_id="1", symbol="AAPL", status="FILLED", qty=5, dealt_qty=5, price=190.2, ts_ns=2
    )
    assert tracker.on_update(filled, Side.SELL, 190.2).qty == 5
    assert tracker.on_update(filled, Side.SELL, 190.2) is None
    zero_price = OrderUpdate(
        order_id="2", symbol="MSFT", status="PART FILLED", qty=5, dealt_qty=1, price=190.2, ts_ns=2
    )
    assert tracker.on_update(zero_price, Side.BUY, 0.0) is None


def test_normalize_order_book_maps_levels() -> None:
    clock = FixedClock(5)
    data = {
        "code": "US.AAPL",
        "Bid": [(190.0, 100, 1, {}), (189.9, 200, 2, {})],
        "Ask": [(190.1, 50, 1, {})],
    }
    snap = normalize_order_book(data, clock)
    assert snap.symbol == "AAPL"
    assert snap.arrive_ns == 5
    assert snap.bids == ((190.0, 100.0), (189.9, 200.0))
    assert snap.asks == ((190.1, 50.0),)


def test_normalize_order_book_rejects_empty_side() -> None:
    clock = FixedClock(0)
    with pytest.raises(ValueError):
        normalize_order_book(
            {"code": "US.AAPL", "Bid": [], "Ask": [(190.1, 50, 1, {})]}, clock
        )


def test_spread_bps_math() -> None:
    assert spread_bps(100.0, 100.1) == pytest.approx(10.0)
    assert spread_bps(190.19, 190.21) == pytest.approx(1.0516, abs=1e-3)


def test_spread_bps_rejects_crossed_book() -> None:
    with pytest.raises(ValueError):
        spread_bps(100.0, 99.9)
    with pytest.raises(ValueError):
        spread_bps(0.0, 100.0)


def test_is_stale_boundary() -> None:
    assert is_stale(arrive_ns=0, now_ns=50_000_000, max_age_ms=50.0) is False
    assert is_stale(arrive_ns=0, now_ns=50_000_001, max_age_ms=50.0) is True
    with pytest.raises(ValueError):
        is_stale(arrive_ns=-1, now_ns=0, max_age_ms=50.0)


def test_replay_clock_drives_staleness_deterministically() -> None:
    clock = ReplayClock()
    clock.advance_to(1_000_000_000)
    fresh_arrival = clock.now_ns()
    clock.advance_to(1_000_060_000_000)  # +60s virtual
    assert is_stale(fresh_arrival, clock.now_ns(), 50.0) is True
