"""Tests for raw OpenD row normalization and ingestion filters."""

from __future__ import annotations

import pytest

from moomoo_pilot.runtime.clock import ReplayClock
from moomoo_pilot.runtime.normalize import (
    is_stale,
    normalize_order_book,
    normalize_quote_row,
    normalize_symbol,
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


def test_normalize_quote_row_stamps_arrival_and_maps_fields() -> None:
    clock = FixedClock(777)
    row = {
        "code": "US.AAPL",
        "last_price": 190.2,
        "bid_price": 190.19,
        "ask_price": 190.21,
        "volume": 5,
        "turnover": 951.0,
    }
    tick = normalize_quote_row(row, clock)
    assert tick.symbol == "AAPL"
    assert tick.last == 190.2
    assert tick.bid == 190.19
    assert tick.ask == 190.21
    assert tick.arrive_ns == 777
    assert tick.volume == 5.0
    assert tick.turnover == 951.0


def test_normalize_quote_row_requires_documented_fields() -> None:
    clock = FixedClock(0)
    with pytest.raises(ValueError):
        normalize_quote_row({"code": "US.AAPL", "last_price": 1.0, "bid_price": 1.0}, clock)
    with pytest.raises(ValueError):
        normalize_quote_row(
            {"code": "US.AAPL", "last_price": 0.0, "bid_price": 1.0, "ask_price": 1.0}, clock
        )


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
