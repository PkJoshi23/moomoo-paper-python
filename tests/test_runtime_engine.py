"""Tests for the event-driven engine: exits, guardrails, fills, entries."""

from __future__ import annotations

import asyncio

import pytest

from moomoo_pilot.models import Side
from moomoo_pilot.runtime.bus import Bus
from moomoo_pilot.runtime.clock import ReplayClock
from moomoo_pilot.runtime.engine import Engine, RecordingSink, SymbolMeta
from moomoo_pilot.runtime.events import FillEvent, Tick
from moomoo_pilot.types import Position


def build_engine(
    clock: ReplayClock,
    sink: RecordingSink,
    *,
    positions: dict[str, Position] | None = None,
    max_orders_per_run: int = 3,
    symbol_meta: dict[str, SymbolMeta] | None = None,
    sold_today: tuple[str, ...] = (),
) -> Engine:
    return Engine(
        bus=Bus(),
        clock=clock,
        sink=sink,
        total_assets=1_000_000.0,
        positions=positions or {},
        sold_today=sold_today,
        symbol_meta=symbol_meta or {},
        max_orders_per_run=max_orders_per_run,
    )


def aapl_position() -> Position:
    return Position(symbol="AAPL", quantity=7, average_cost=100.0, last_price=100.0)


def advance_tick(
    engine: Engine,
    clock: ReplayClock,
    sink: RecordingSink,
    *,
    symbol: str = "AAPL",
    last: float,
    bid: float,
    ask: float,
) -> None:
    clock.advance_to(clock.now_ns() + 1_000_000)
    tick = Tick(symbol=symbol, last=last, bid=bid, ask=ask, arrive_ns=clock.now_ns())
    asyncio.run(engine.handle(tick))


def test_stop_loss_fires_on_boundary_tick() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=95.0, bid=94.98, ask=95.02)
    assert len(sink.placed) == 1
    intent = sink.placed[0]
    assert intent.side is Side.SELL
    assert intent.quantity == 7
    assert intent.limit_price == 94.98
    assert engine.orders_this_run == 1


def test_untriggered_tick_places_nothing() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=99.0, bid=98.98, ask=99.02)
    assert sink.placed == []


def test_wide_spread_tick_is_ignored() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=90.0, bid=89.5, ask=90.5)  # ~111 bps
    assert sink.placed == []


def test_crossed_book_is_ignored() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=90.0, bid=90.5, ask=90.4)
    assert sink.placed == []


def test_order_budget_caps_placements() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    positions = {
        "AAPL": Position(symbol="AAPL", quantity=7, average_cost=100.0, last_price=100.0),
        "MSFT": Position(symbol="MSFT", quantity=7, average_cost=100.0, last_price=100.0),
    }
    engine = build_engine(clock, sink, positions=positions, max_orders_per_run=1)
    advance_tick(engine, clock, sink, symbol="AAPL", last=95.0, bid=94.98, ask=95.02)
    advance_tick(engine, clock, sink, symbol="MSFT", last=90.0, bid=89.98, ask=90.02)
    assert len(sink.placed) == 1


def test_submitted_symbol_is_not_refired() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=95.0, bid=94.98, ask=95.02)
    advance_tick(engine, clock, sink, last=94.0, bid=93.98, ask=94.02)
    assert len(sink.placed) == 1


def test_sell_fill_removes_position() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=95.0, bid=94.98, ask=95.02)
    clock.advance_to(clock.now_ns() + 1_000_000)
    fill = FillEvent(
        order_id=sink.order_ids[0],
        symbol="AAPL",
        side=Side.SELL,
        qty=7.0,
        avg_price=94.98,
        ts_ns=clock.now_ns(),
    )
    asyncio.run(engine.handle(fill))
    assert "AAPL" not in engine.positions


def test_partial_sell_fill_reduces_quantity() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
    )
    advance_tick(engine, clock, sink, last=95.0, bid=94.98, ask=95.02)
    fill = FillEvent(
        order_id=sink.order_ids[0],
        symbol="AAPL",
        side=Side.SELL,
        qty=3.0,
        avg_price=94.98,
        ts_ns=clock.now_ns() + 5,
    )
    asyncio.run(engine.handle(fill))
    assert engine.positions["AAPL"].quantity == 4


def test_buy_fill_opens_position_with_fill_price() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(clock, sink)
    fill = FillEvent(
        order_id="x", symbol="AAPL", side=Side.BUY, qty=5.0, avg_price=100.0, ts_ns=5
    )
    asyncio.run(engine.handle(fill))
    position = engine.positions["AAPL"]
    assert position.quantity == 5
    assert position.average_cost == 100.0


def test_sold_today_blocks_same_day_rebuy_via_entries() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    meta = {"AAPL": SymbolMeta(one_day_dollar_turnover=9e9, sma20=90.0)}
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
        symbol_meta=meta,
        sold_today=("AAPL",),
    )
    advance_tick(engine, clock, sink, last=120.0, bid=119.98, ask=120.02)
    placed = asyncio.run(engine.refresh_universe())
    assert placed == []


def test_entry_pass_gates_below_sma20_and_respects_budget() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    meta = {
        "AAPL": SymbolMeta(one_day_dollar_turnover=9e9, sma20=90.0),
        "MSFT": SymbolMeta(one_day_dollar_turnover=8e9, sma20=200.0),
    }
    engine = build_engine(
        clock,
        sink,
        positions={"AAPL": aapl_position()},
        symbol_meta=meta,
        max_orders_per_run=1,
    )
    # AAPL triggers a stop-loss first, consuming the single-order budget.
    advance_tick(engine, clock, sink, symbol="AAPL", last=95.0, bid=94.98, ask=95.02)
    advance_tick(engine, clock, sink, symbol="MSFT", last=120.0, bid=119.98, ask=120.02)
    placed = asyncio.run(engine.refresh_universe())
    assert placed == []
    assert engine.orders_this_run == 1


def test_burst_of_duplicate_ticks_places_single_order() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(clock, sink, positions={"AAPL": aapl_position()})
    for _ in range(5):
        advance_tick(engine, clock, sink, last=95.0, bid=94.98, ask=95.02)
    assert len(sink.placed) == 1
    assert engine.orders_this_run == 1


def test_stale_tick_after_stream_stall_places_nothing() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(clock, sink, positions={"AAPL": aapl_position()})
    clock.advance_to(1_000_000)  # establish the replay origin before stamping
    tick = Tick(symbol="AAPL", last=95.0, bid=94.98, ask=95.02, arrive_ns=clock.now_ns())
    clock.advance_to(61_000_000)  # 60 ms silent stall; gate is 50 ms
    asyncio.run(engine.handle(tick))
    assert sink.placed == []
    # The stall must not order, but mark-to-market still updates the position.
    assert engine.positions["AAPL"].last_price == 95.0


def test_out_of_order_sell_fill_cannot_resurrect_position() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(clock, sink, positions={"AAPL": aapl_position()})
    full = FillEvent(
        order_id="o1", symbol="AAPL", side=Side.SELL, qty=7.0, avg_price=94.98, ts_ns=30
    )
    asyncio.run(engine.handle(full))
    assert "AAPL" not in engine.positions
    delayed = FillEvent(
        order_id="o1", symbol="AAPL", side=Side.SELL, qty=3.0, avg_price=94.98, ts_ns=10
    )
    asyncio.run(engine.handle(delayed))
    assert "AAPL" not in engine.positions


def test_out_of_order_buy_fill_cannot_double_count() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    engine = build_engine(clock, sink)
    first = FillEvent(
        order_id="o9", symbol="AAPL", side=Side.BUY, qty=5.0, avg_price=100.0, ts_ns=20
    )
    asyncio.run(engine.handle(first))
    delayed = FillEvent(
        order_id="o9", symbol="AAPL", side=Side.BUY, qty=2.0, avg_price=100.0, ts_ns=15
    )
    asyncio.run(engine.handle(delayed))
    assert engine.positions["AAPL"].quantity == 5


def test_engine_rejects_wrong_account() -> None:
    clock = ReplayClock()
    sink = RecordingSink()
    with pytest.raises(ValueError, match="paper account"):
        Engine(
            bus=Bus(),
            clock=clock,
            sink=sink,
            total_assets=1_000_000.0,
            account_id="123",
        )
