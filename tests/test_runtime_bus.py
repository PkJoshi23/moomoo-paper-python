"""Tests for the in-process event bus."""

from __future__ import annotations

import asyncio

import pytest

from moomoo_pilot.models import Side
from moomoo_pilot.runtime.bus import Bus, Topic, topic_of
from moomoo_pilot.runtime.events import FillEvent, OrderBookSnap, OrderUpdate, Tick


def make_tick(last: float = 100.0, arrive_ns: int = 0) -> Tick:
    return Tick(symbol="AAPL", last=last, bid=99.98, ask=100.02, arrive_ns=arrive_ns)


def test_publish_preserves_fifo_order() -> None:
    bus = Bus(max_queue=8)
    queue = bus.subscribe(Topic.TICK)
    ticks = [make_tick(last=100.0 + i, arrive_ns=i) for i in range(3)]
    for tick in ticks:
        bus.publish(Topic.TICK, tick)
    received = [queue.get_nowait() for _ in range(3)]
    assert received == ticks


def test_topics_are_isolated() -> None:
    bus = Bus()
    tick_queue = bus.subscribe(Topic.TICK)
    fill_queue = bus.subscribe(Topic.FILL)
    bus.publish(Topic.TICK, make_tick())
    assert fill_queue.empty()
    assert tick_queue.get_nowait().symbol == "AAPL"
    with pytest.raises(asyncio.QueueEmpty):
        fill_queue.get_nowait()


def test_full_queue_drops_oldest() -> None:
    bus = Bus(max_queue=2)
    queue = bus.subscribe(Topic.TICK)
    for i in range(3):
        bus.publish(Topic.TICK, make_tick(last=1.0 + i, arrive_ns=i))
    remaining = [queue.get_nowait(), queue.get_nowait()]
    assert [tick.last for tick in remaining] == [2.0, 3.0]
    assert queue.empty()


def test_publish_rejects_non_event_objects() -> None:
    bus = Bus()
    with pytest.raises(TypeError):
        bus.publish(Topic.TICK, {"not": "an event"})  # type: ignore[arg-type]


def test_subscriber_count_tracks_queues() -> None:
    bus = Bus()
    assert bus.subscriber_count(Topic.TICK) == 0
    bus.subscribe(Topic.TICK)
    bus.subscribe(Topic.TICK)
    assert bus.subscriber_count(Topic.TICK) == 2


def test_topic_of_maps_each_input_type() -> None:
    assert topic_of(make_tick()) is Topic.TICK
    book = OrderBookSnap(symbol="AAPL", arrive_ns=0, bids=((99.98, 100.0),), asks=((100.02, 50.0),))
    assert topic_of(book) is Topic.ORDER_BOOK
    update = OrderUpdate(
        order_id="1",
        symbol="AAPL",
        status="SUBMITTED",
        qty=1.0,
        dealt_qty=0.0,
        price=100.0,
        ts_ns=0,
    )
    assert topic_of(update) is Topic.ORDER_UPDATE
    fill = FillEvent(order_id="1", symbol="AAPL", side=Side.SELL, qty=1.0, avg_price=100.0, ts_ns=0)
    assert topic_of(fill) is Topic.FILL
    with pytest.raises(TypeError):
        topic_of("nope")  # type: ignore[arg-type]
