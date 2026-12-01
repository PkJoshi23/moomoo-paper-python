"""Tests for the replay log format, recorder round-trip, and determinism."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from moomoo_pilot.runtime.bus import Bus
from moomoo_pilot.runtime.clock import ReplayClock
from moomoo_pilot.runtime.engine import Engine, RecordingSink, SessionGate, SymbolMeta
from moomoo_pilot.runtime.events import OrderUpdate, Tick
from moomoo_pilot.runtime.recorder import Recorder
from moomoo_pilot.runtime.replay import ReplayHeader, load_log, replay_log
from moomoo_pilot.types import Position

FIXTURE = Path(__file__).with_name("replays") / "stop_session.jsonl"


def test_load_log_parses_header_and_events() -> None:
    header, events = load_log(FIXTURE)
    assert header.version == 1
    assert header.universe == ("AAPL", "MSFT")
    assert header.config_digest == "test-fixture"
    kinds = [type(event).__name__ for event in events]
    assert kinds.count("Tick") == 6
    assert "OrderUpdate" in kinds
    assert "FillEvent" in kinds
    assert len(events) == 8  # the unknown future_event_v2 line is skipped


def test_load_log_requires_header(tmp_path: Path) -> None:
    path = tmp_path / "no_header.jsonl"
    path.write_text(
        '{"type": "tick", "ts_ns": 0, "symbol": "AAPL", "last": 1.0, "bid": 1.0, "ask": 1.0}\n'
    )
    with pytest.raises(ValueError, match="missing header"):
        load_log(path)


def test_load_log_rejects_malformed_lines(tmp_path: Path) -> None:
    bad_json = tmp_path / "bad_json.jsonl"
    bad_json.write_text("not json\n")
    with pytest.raises(ValueError, match="invalid JSON"):
        load_log(bad_json)

    bad_tick = tmp_path / "bad_tick.jsonl"
    bad_tick.write_text(
        '{"type": "header", "version": 1, "created_wall_ns": 0, "universe": [], '
        '"config_digest": "d", "commit": "c"}\n'
        '{"type": "tick", "ts_ns": 0, "symbol": "AAPL", "last": 1.0, "bid": 1.0}\n'
    )
    with pytest.raises(ValueError, match="ask"):
        load_log(bad_tick)


def test_recorder_round_trips_events(tmp_path: Path) -> None:
    header = ReplayHeader(
        version=1,
        created_wall_ns=123,
        universe=("AAPL",),
        config_digest="digest",
        commit="commit",
    )
    recorder = Recorder(tmp_path / "out.jsonl", header)
    tick = Tick(symbol="AAPL", last=100.0, bid=99.98, ask=100.02, arrive_ns=42, volume=5.0)
    recorder.record(tick)
    recorder.flush()

    loaded_header, events = load_log(tmp_path / "out.jsonl")
    assert loaded_header == header
    assert events == [tick]


def test_recorder_skips_unknown_and_writes_gzip(tmp_path: Path) -> None:
    header = ReplayHeader(1, 1, ("AAPL",), "d", "c")
    recorder = Recorder(tmp_path / "out.jsonl.gz", header)
    recorder.record(
        OrderUpdate(
            order_id="9",
            symbol="AAPL",
            status="SUBMITTED",
            qty=1.0,
            dealt_qty=0.0,
            price=1.0,
            ts_ns=7,
        )
    )
    recorder.flush()
    _, events = load_log(tmp_path / "out.jsonl.gz")
    assert len(events) == 1
    assert isinstance(events[0], OrderUpdate)


def test_recorder_drops_oldest_when_full(tmp_path: Path) -> None:
    header = ReplayHeader(1, 1, (), "d", "c")
    recorder = Recorder(tmp_path / "out.jsonl", header, max_pending=2)
    for i in range(4):
        recorder.record(
            Tick(symbol="AAPL", last=100.0 + i, bid=99.0, ask=101.0, arrive_ns=i)
        )
    assert recorder.dropped == 2
    recorder.flush()
    _, events = load_log(tmp_path / "out.jsonl")
    assert [event.arrive_ns for event in events if isinstance(event, Tick)] == [2, 3]


def _build_replay_engine() -> tuple[Bus, ReplayClock, RecordingSink, Engine]:
    bus = Bus()
    clock = ReplayClock()
    sink = RecordingSink()
    engine = Engine(
        bus=bus,
        clock=clock,
        sink=sink,
        session=SessionGate(lambda: "AFTERNOON", clock, max_age_ns=0),
        total_assets=1_000_000.0,
        positions={
            "AAPL": Position(symbol="AAPL", quantity=7, average_cost=100.0, last_price=100.0),
            "MSFT": Position(symbol="MSFT", quantity=7, average_cost=100.0, last_price=100.0),
        },
        symbol_meta={
            "NVDA": SymbolMeta(one_day_dollar_turnover=9e9, sma20=100.0),
            "TSLA": SymbolMeta(one_day_dollar_turnover=8e9, sma20=200.0),
        },
    )
    return bus, clock, sink, engine


def test_replay_log_reproduces_identical_intents() -> None:
    async def run_once() -> list[dict[str, object]]:
        bus, clock, sink, engine = _build_replay_engine()
        await replay_log(FIXTURE, bus, clock, engine)
        await engine.refresh_universe()
        return [intent.to_dict() for intent in sink.placed]

    first = asyncio.run(run_once())
    second = asyncio.run(run_once())
    assert first == second
    assert [intent["symbol"] for intent in first] == ["AAPL", "MSFT", "NVDA"]
    assert [intent["side"] for intent in first] == ["SELL", "SELL", "BUY"]
    assert first[0]["limit_price"] == 94.98
    assert first[1]["limit_price"] == 109.98
    assert first[2]["limit_price"] == 120.0
    assert first[2]["quantity"] == 8


def test_bursty_duplicate_ticks_replay_to_a_single_intent(tmp_path: Path) -> None:
    header = ReplayHeader(1, 1, ("AAPL",), "d", "c")
    recorder = Recorder(tmp_path / "burst.jsonl", header)
    for _ in range(4):  # OpenD re-sends on burst; the log keeps every copy
        recorder.record(
            Tick(symbol="AAPL", last=95.0, bid=94.98, ask=95.02, arrive_ns=10)
        )
    recorder.flush()

    bus, clock, sink, engine = _build_replay_engine()

    async def run() -> None:
        await replay_log(tmp_path / "burst.jsonl", bus, clock, engine)

    asyncio.run(run())
    assert len(sink.placed) == 1
    assert sink.placed[0].side.value == "SELL"


def test_fill_events_update_engine_state() -> None:
    bus, clock, sink, engine = _build_replay_engine()

    async def run() -> None:
        await replay_log(FIXTURE, bus, clock, engine)

    asyncio.run(run())
    assert "AAPL" not in engine.positions  # filled sell removed the position
    assert "MSFT" in engine.positions  # no fill event for MSFT; still held
    assert engine.orders_this_run == 2
    assert len(sink.order_ids) == 2
