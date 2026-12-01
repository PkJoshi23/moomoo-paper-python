"""Tests for runtime event validation and memory shape."""

from __future__ import annotations

import math

import pytest

from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.runtime.events import (
    FillEvent,
    IntentEvent,
    OrderBookSnap,
    OrderUpdate,
    Tick,
)


def make_tick(**overrides: object) -> Tick:
    values: dict[str, object] = {
        "symbol": "AAPL",
        "last": 100.0,
        "bid": 99.98,
        "ask": 100.02,
        "arrive_ns": 0,
    }
    values.update(overrides)
    return Tick(**values)  # type: ignore[arg-type]


def test_tick_validates_symbol() -> None:
    with pytest.raises(ValueError):
        make_tick(symbol="aapl")
    with pytest.raises(ValueError):
        make_tick(symbol="")


@pytest.mark.parametrize("field", ["last", "bid", "ask"])
def test_tick_rejects_nonpositive_or_nonfinite_prices(field: str) -> None:
    for bad in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(ValueError):
            make_tick(**{field: bad})


def test_tick_rejects_bool_arrive_ns() -> None:
    with pytest.raises(ValueError):
        make_tick(arrive_ns=True)  # type: ignore[arg-type]


def test_tick_rejects_negative_volume() -> None:
    with pytest.raises(ValueError):
        make_tick(volume=-1.0)


def test_events_are_slots_only() -> None:
    tick = make_tick()
    assert not hasattr(tick, "__dict__")


def test_events_are_immutable() -> None:
    tick = make_tick()
    with pytest.raises(AttributeError):
        tick.last = 101.0  # type: ignore[misc]


def test_order_book_requires_nonempty_level_tuples() -> None:
    book = OrderBookSnap(
        symbol="AAPL",
        arrive_ns=0,
        bids=((99.98, 100.0),),
        asks=((100.02, 50.0),),
    )
    assert book.bids[0] == (99.98, 100.0)
    with pytest.raises(ValueError):
        OrderBookSnap(symbol="AAPL", arrive_ns=0, bids=(), asks=((100.02, 50.0),))
    with pytest.raises(ValueError):
        OrderBookSnap(
            symbol="AAPL",
            arrive_ns=0,
            bids=((99.98, 100.0),),
            asks=((100.02, -1.0),),
        )


def test_order_update_requires_positive_ts() -> None:
    with pytest.raises(ValueError):
        OrderUpdate(
            order_id="1",
            symbol="AAPL",
            status="SUBMITTED",
            qty=1.0,
            dealt_qty=0.0,
            price=1.0,
            ts_ns=-1,
        )


def test_fill_requires_side_enum_and_positive_price() -> None:
    with pytest.raises(ValueError):
        FillEvent(
            order_id="1", symbol="AAPL", side="SELL", qty=1.0, avg_price=100.0, ts_ns=0
        )  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        FillEvent(order_id="1", symbol="AAPL", side=Side.SELL, qty=1.0, avg_price=0.0, ts_ns=0)


def test_intent_event_requires_order_intent() -> None:
    intent = OrderIntent(
        symbol="AAPL",
        side=Side.BUY,
        quantity=1,
        order_type=OrderType.LIMIT,
        limit_price=100.0,
    )
    event = IntentEvent(intent=intent, tick_arrive_ns=1, decided_ns=2)
    assert event.intent is intent
    with pytest.raises(ValueError):
        IntentEvent(intent="nope", tick_arrive_ns=1, decided_ns=2)  # type: ignore[arg-type]
