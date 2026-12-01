"""Local event-driven paper daemon.

Usage::

    python -m moomoo_pilot.daemon run --universe AAPL,MSFT --meta meta.json
    python -m moomoo_pilot.daemon replay session.jsonl.gz --state state.json

``run`` requires a local Moomoo OpenD gateway (default 127.0.0.1:11111) with
the SIMULATE account available; it records the session to ``replays/`` for
later offline replay. ``replay`` runs entirely offline through the same bus
and engine. ``--entries`` runs one universe-refresh pass at the end of the
session. The meta file maps symbols to entry fundamentals::

    {"NVDA": {"security_type": "STOCK", "one_day_dollar_turnover": 9e9, "sma20": 100.0}}

The state file supplies replay/demo initial state::

    {"positions": {"AAPL": {"quantity": 7, "average_cost": 100.0}}, "sold_today": []}
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from moomoo_pilot import config
from moomoo_pilot.runtime.bus import Bus
from moomoo_pilot.runtime.clock import LiveClock, ReplayClock
from moomoo_pilot.runtime.engine import Engine, EventPump, RecordingSink, SymbolMeta
from moomoo_pilot.runtime.gateway import Gateway, GatewayError
from moomoo_pilot.runtime.recorder import Recorder, live_header
from moomoo_pilot.runtime.replay import replay_log
from moomoo_pilot.types import Position


def _load_meta(path: Path | None) -> dict[str, SymbolMeta]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"cannot read meta file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("meta file must be a JSON object keyed by symbol")
    meta: dict[str, SymbolMeta] = {}
    for symbol, fields in data.items():
        if not isinstance(symbol, str) or not isinstance(fields, dict):
            raise SystemExit("meta entries must map symbol strings to objects")
        sma20 = fields.get("sma20")
        meta[symbol] = SymbolMeta(
            security_type=str(fields.get("security_type", "STOCK")),
            one_day_dollar_turnover=float(fields.get("one_day_dollar_turnover", 0.0)),
            sma20=float(sma20) if sma20 is not None else None,
        )
    return meta


def _load_state(path: Path | None) -> tuple[dict[str, Position], tuple[str, ...]]:
    if path is None:
        return {}, ()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"cannot read state file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("state file must be a JSON object")
    raw_positions = data.get("positions", {})
    if not isinstance(raw_positions, dict):
        raise SystemExit("state 'positions' must be an object keyed by symbol")
    positions: dict[str, Position] = {}
    for symbol, fields in raw_positions.items():
        if not isinstance(symbol, str) or not isinstance(fields, dict):
            raise SystemExit("state positions must map symbol strings to objects")
        average_cost = float(fields["average_cost"])
        positions[symbol] = Position(
            symbol=symbol,
            quantity=int(fields["quantity"]),
            average_cost=average_cost,
            last_price=float(fields.get("last_price", average_cost)),
        )
    sold_value = data.get("sold_today", [])
    if not isinstance(sold_value, list) or any(not isinstance(s, str) for s in sold_value):
        raise SystemExit("state 'sold_today' must be a list of symbol strings")
    return positions, tuple(sold_value)


def _parse_universe(text: str) -> list[str]:
    symbols = [part.strip().upper() for part in text.split(",") if part.strip()]
    if not symbols:
        raise SystemExit("--universe must list at least one symbol")
    return symbols


async def _run_live(args: argparse.Namespace) -> int:
    config.assert_paper_only()
    universe = _parse_universe(args.universe)
    meta = _load_meta(args.meta)
    gateway = Gateway(host=args.host, port=args.port)
    try:
        gateway.confirm_simulate_account(config.PAPER_ACCOUNT_ID)
        positions = gateway.load_positions(config.PAPER_ACCOUNT_ID)
    except GatewayError as exc:
        print(f"gateway check failed: {exc}", file=sys.stderr)
        return 2
    bus = Bus()
    clock = LiveClock()
    header = live_header(
        universe=tuple(universe),
        config_digest="manual",
        commit=time.strftime("%Y%m%d-%H%M%S"),
    )
    recorder = Recorder(Path("replays") / f"{header.commit}.jsonl.gz", header)
    engine = Engine(
        bus=bus,
        clock=clock,
        sink=gateway,
        total_assets=args.total_assets,
        positions=positions,
        symbol_meta=meta,
    )
    await gateway.start(universe, bus, clock)
    pump = EventPump(bus, engine, recorder)
    pump_task = asyncio.create_task(pump.run_forever())
    record_task = asyncio.create_task(recorder.run())
    print(f"daemon running: {len(universe)} symbols, {len(positions)} positions")
    try:
        await asyncio.sleep(max(0.0, args.minutes * 60.0))
        if args.entries:
            await engine.refresh_universe()
    finally:
        pump_task.cancel()
        record_task.cancel()
        await asyncio.gather(pump_task, record_task, return_exceptions=True)
        await asyncio.to_thread(recorder.flush)
        gateway.close()
    snapshot = engine.latency_snapshot()
    print(
        f"orders placed: {engine.orders_this_run}; "
        f"latency p50={snapshot.p50_ms}ms p95={snapshot.p95_ms}ms p99={snapshot.p99_ms}ms"
    )
    print(f"replay log: {recorder.path}")
    return 0


async def _run_replay(args: argparse.Namespace) -> int:
    meta = _load_meta(args.meta)
    positions, sold_today = _load_state(args.state)
    bus = Bus()
    clock = ReplayClock()
    engine = Engine(
        bus=bus,
        clock=clock,
        sink=RecordingSink(),
        total_assets=args.total_assets,
        positions=positions,
        sold_today=sold_today,
        symbol_meta=meta,
    )
    count = await replay_log(args.log, bus, clock, engine)
    if args.entries:
        await engine.refresh_universe()
    sink = engine.sink
    if isinstance(sink, RecordingSink):
        for intent in sink.placed:
            print(json.dumps(intent.to_dict(), sort_keys=True))
    snapshot = engine.latency_snapshot()
    print(
        f"replayed {count} events; orders placed: {engine.orders_this_run}; "
        f"latency p50={snapshot.p50_ms}ms p95={snapshot.p95_ms}ms p99={snapshot.p99_ms}ms"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="moomoo_pilot.daemon")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="live paper session via local OpenD")
    run_parser.add_argument("--universe", required=True, help="comma-separated symbols")
    run_parser.add_argument("--meta", type=Path, help="entry fundamentals JSON")
    run_parser.add_argument("--host", default="127.0.0.1")
    run_parser.add_argument("--port", type=int, default=11111)
    run_parser.add_argument("--minutes", type=float, default=1.0)
    run_parser.add_argument("--total-assets", type=float, default=1_000_000.0)
    run_parser.add_argument("--entries", action="store_true", help="run one entry pass")

    replay_parser = subparsers.add_parser("replay", help="offline replay of a session log")
    replay_parser.add_argument("log", type=Path)
    replay_parser.add_argument("--meta", type=Path, help="entry fundamentals JSON")
    replay_parser.add_argument("--state", type=Path, help="initial state JSON")
    replay_parser.add_argument("--total-assets", type=float, default=1_000_000.0)
    replay_parser.add_argument("--entries", action="store_true", help="run one entry pass")

    args = parser.parse_args(argv)
    if args.command == "run":
        return asyncio.run(_run_live(args))
    return asyncio.run(_run_replay(args))


if __name__ == "__main__":
    raise SystemExit(main())
