"""Project one paper cycle's own files into the dashboard's live payload.

The hosted panel used to depend on ``dashboard/scripts/collect_live.py`` writing
Sites Storage from a laptop, so it froze whenever that machine was closed during
US market hours. The cloud runner already writes ``snapshot.json`` and
``verdict.json`` in its sandbox, so the cycle can publish the same facts itself:
this module renders one compact JSON block, the runner pastes that block into its
final message, and the Sites Function reads it back out of the session
transcript with the read-only Cloud Agents client.

Nothing here decides anything. Positions and quotes are parsed with the same
helpers :mod:`moomoo_pilot.gate` uses, every displayed number is either copied
from those two files or an arithmetic projection of them, and a snapshot the gate
could not read cannot be emitted either. Exit code ``0`` means a block went to
stdout, ``2`` means the inputs were unusable and nothing was printed.

Output is capped so a run cannot bury the transcript: arrays shrink in a fixed
order until the rendered block fits, and ``truncated`` records that they did.

The block also carries the cycle's ``bar_metrics`` under ``bars``, shrunk to the
fewest fields a shadow study needs. Without that section the readings live only
in the sandbox's ``/tmp/verdict.json``, which is gone when the session ends, so
the pass would measure nothing anyone could later compare. Each row is stamped
with the cycle id, which lets the Function union one row per symbol per cycle.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from moomoo_pilot.gate import GateError, is_regular_session, parse_positions, parse_quotes

BLOCK_VERSION = 1
MAX_BYTES = 24_576
RUN_TITLE = "Moomoo paper cycle - every 10 minutes"
CYCLE_MINUTES = 10

#: Bar rows are the newest section and the least essential, so they stay bounded.
#: A wider book reports how many rows were left out rather than silently losing them.
BARS_ROW_LIMIT = 10
BARS_MISSING_LIMIT = 12

#: Copied straight through when the run's snapshot carries them.
ACCOUNT_KEYS = (
    "name",
    "mode",
    "account_id",
    "market_id",
    "currency",
    "cash",
    "total_assets",
    "buying_power",
    "starting_assets",
    "long_market_value",
)

__all__ = [
    "ACCOUNT_KEYS",
    "BARS_ROW_LIMIT",
    "BLOCK_VERSION",
    "CYCLE_MINUTES",
    "LiveEmitError",
    "MAX_BYTES",
    "build_block",
    "main",
    "render_block",
]


class LiveEmitError(ValueError):
    """Raised when the cycle's files cannot produce a trustworthy block."""


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LiveEmitError(f"{name} must be a JSON object")
    return cast("dict[str, Any]", value)


def _array(value: object, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise LiveEmitError(f"{name} must be a JSON array")
    return value


def _text(value: object, fallback: str = "") -> str:
    return value if isinstance(value, str) and value else fallback


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _notional(quantity: float | None, price: float | None) -> float | None:
    if quantity is None or price is None:
        return None
    return _rounded(quantity * price)


def _bare(symbol: str) -> str:
    """Drop a ``US.`` style market prefix so the panel shows one symbol style."""
    head, sep, tail = symbol.partition(".")
    return tail if sep and tail and len(head) == 2 and head.isalpha() else symbol


def _plural(count: int) -> str:
    return "" if count == 1 else "s"


def _cycle_id(moment: datetime) -> str:
    """Name the cycle by its scheduled start, the same bucket the collector used.

    A run that finishes at 14:31 belongs to the 14:30 cycle, and the panel keys the
    journal on that id, so an unfloored stamp would split one cycle into two rows.
    """
    floored = moment.replace(
        minute=moment.minute - (moment.minute % CYCLE_MINUTES),
        second=0,
        microsecond=0,
    )
    return floored.strftime("cyc-%Y%m%dT%H%MZ")


def _account(snapshot: dict[str, Any], held: int, as_of: str) -> dict[str, Any]:
    row = _object(snapshot.get("account") or {}, "account")
    account: dict[str, Any] = {}
    for key in ACCOUNT_KEYS:
        if key not in row:
            continue
        value = row[key]
        if isinstance(value, str):
            if value:
                account[key] = value
        elif _number(value) is not None:
            account[key] = value
    account["positions_count"] = held
    account["as_of"] = as_of
    account["source"] = "cloud paper cycle"
    return account


def _market(snapshot: dict[str, Any], session_flags: Sequence[bool], as_of: str) -> dict[str, Any]:
    """Report the state the run observed, never one it inferred."""
    state = _text(snapshot.get("market_state"), "UNKNOWN")
    is_open = any(session_flags) if state == "UNKNOWN" else is_regular_session(state)
    return {
        "state": state,
        "is_open": is_open,
        "session": "US regular session",
        "as_of": as_of,
        "source": "cloud paper cycle",
    }


def _positions(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for position in parse_positions(snapshot.get("positions")):
        rows.append(
            {
                "symbol": _bare(position.symbol),
                "quantity": position.quantity,
                "average_cost": _rounded(position.average_cost),
                "last_price": _rounded(position.last_price),
                "market_value": _rounded(position.quantity * position.last_price),
                "unrealized_pnl": _rounded(
                    (position.last_price - position.average_cost) * position.quantity
                ),
            }
        )
    return rows


def _orders(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for index, raw in enumerate(_array(snapshot.get("orders"), "orders")):
        row = _object(raw, f"orders[{index}]")
        symbol = _bare(_text(row.get("symbol")))
        if not symbol:
            raise LiveEmitError(f"orders[{index}] is missing 'symbol'")
        quantity = _number(row.get("quantity"))
        limit_price = _number(row.get("limit_price"))
        fill_price = _number(row.get("avg_fill_price"))
        reference = fill_price if fill_price is not None else limit_price
        rows.append(
            {
                "symbol": symbol,
                "name": _text(row.get("name")),
                "order_id": _text(row.get("order_id")) or None,
                "side": _text(row.get("side"), "BUY").upper(),
                "order_type": _text(row.get("order_type"), "LIMIT").upper(),
                "quantity": quantity,
                "limit_price": _rounded(limit_price),
                "avg_fill_price": _rounded(fill_price),
                "notional": _notional(quantity, reference),
                "status": _text(row.get("status"), "UNKNOWN").upper(),
                "submitted_at": _text(row.get("submitted_at")) or None,
                "filled_at": _text(row.get("filled_at")) or None,
            }
        )
    return rows


def _candidates(verdict: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for key, decision in (("approved", "Approved"), ("rejected", "Rejected")):
        default_type = "LIMIT" if decision == "Approved" else ""
        for raw in _array(verdict.get(key), key):
            row = _object(raw, key)
            notional = _notional(_number(row.get("quantity")), _number(row.get("limit_price")))
            rows.append(
                {
                    "symbol": _bare(_text(row.get("symbol"))),
                    "decision": decision,
                    "side": _text(row.get("side")).upper(),
                    "order_type": _text(row.get("order_type"), default_type).upper(),
                    "notional": notional,
                    "reason": _text(row.get("reason"), f"{decision.lower()} by the risk gate"),
                }
            )
    return rows


def _entries(
    orders: Sequence[dict[str, Any]],
    verdict: dict[str, Any],
    run_id: str,
) -> list[dict[str, Any]]:
    entries = []
    for order in orders:
        filled = order["status"] == "FILLED"
        price = order["avg_fill_price"] if filled else order["limit_price"]
        when = (order["filled_at"] if filled else order["submitted_at"]) or ""
        label = "?" if order["quantity"] is None else f"{order['quantity']:g}"
        verb = " filled" if filled else " placed"
        amount = "" if price is None else f" at ${price:.2f}"
        identifier = order["order_id"] or "no id"
        entries.append(
            {
                "id": identifier,
                "occurred_at": when,
                "event": "fill" if filled else "order",
                "status": order["status"],
                "symbol": order["symbol"],
                "side": order["side"],
                "order_type": order["order_type"],
                "quantity": order["quantity"],
                "price": price,
                "notional": order["notional"],
                "pnl": None,
                "run_id": run_id,
                "details": f"Moomoo order {identifier} · {label}{verb}{amount}",
                "source": "Moomoo simulated order history read by the cloud cycle",
            }
        )
    for raw in _array(verdict.get("rejected"), "rejected"):
        row = _object(raw, "rejected")
        side = _text(row.get("side"), "BUY").upper()
        entries.append(
            {
                "id": f"{_bare(_text(row.get('symbol')))}-{side}-rejected",
                "occurred_at": "",
                "event": "decision",
                "status": "REJECTED",
                "symbol": _bare(_text(row.get("symbol"))),
                "side": side,
                "order_type": "",
                "quantity": _number(row.get("quantity")),
                "price": _rounded(_number(row.get("limit_price"))),
                "notional": None,
                "pnl": None,
                "run_id": run_id,
                "details": _text(row.get("reason"), "rejected by the risk gate"),
                "source": "moomoo_pilot.gate verdict",
            }
        )
    return entries


def _rows(verdict: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [_object(item, key) for item in _array(verdict.get(key), key)]


def _activity(
    as_of: str,
    verdict: dict[str, Any],
    approved: int,
    rejected: int,
) -> list[dict[str, str]]:
    approved_rows = _rows(verdict, "approved")
    rejected_rows = _rows(verdict, "rejected")
    rows = []
    if approved:
        rows.append(
            {
                "time": as_of,
                "type": "review",
                "title": f"{approved} intent{_plural(approved)} approved",
                "detail": ", ".join(_bare(_text(row.get("symbol"))) for row in approved_rows[:4]),
            }
        )
    if rejected:
        rows.append(
            {
                "time": as_of,
                "type": "blocked",
                "title": f"{rejected} intent{_plural(rejected)} rejected",
                "detail": _text(rejected_rows[0].get("reason"), "See the verdict for each reason."),
            }
        )
    if verdict.get("exits_evaluated") is not True:
        rows.append(
            {
                "time": as_of,
                "type": "universe",
                "title": "Exits not evaluated",
                "detail": "No quote rows in the snapshot, so only the capacity tests ran.",
            }
        )
    if not rows:
        rows.append(
            {
                "time": as_of,
                "type": "review",
                "title": "NO_TRADE",
                "detail": "The gate approved nothing this cycle.",
            }
        )
    return rows[:4]


def _run(
    run_id: str,
    session_id: str,
    started_at: str,
    finished_at: str,
    verdict: dict[str, Any],
    approved: int,
    rejected: int,
) -> dict[str, Any]:
    universe = [
        _bare(_text(symbol))
        for symbol in _array(verdict.get("universe_candidates"), "universe_candidates")
        if isinstance(symbol, str)
    ]
    return {
        "id": run_id,
        "session_id": session_id or None,
        "title": RUN_TITLE,
        "status": "idle",
        "result": "TRADE" if approved else "NO_TRADE",
        "reason": (
            f"gate exit {0 if approved else 1}: {approved} approved, {rejected} rejected, "
            f"exits_evaluated={verdict.get('exits_evaluated') is True}"
        ),
        "started_at": started_at,
        "finished_at": finished_at,
        "reviewer": "N/A",
        "credits": None,
        "active_seconds": None,
        "selected_universe": universe,
        "universe_digest": _text(verdict.get("universe_digest")) or None,
        "orders_submitted": approved,
    }


def _bar_row(symbol: str, reading: object) -> dict[str, Any] | None:
    """Compact one gate reading down to what a shadow comparison actually uses.

    ``zone`` collapses the order block to ``[low, high, gap_pct]``. A row with no
    usable close is skipped instead of raising: these numbers are instrumentation,
    and a malformed one must not cost the panel the whole cycle's block.
    """
    if not isinstance(reading, dict):
        return None
    close = _number(reading.get("close"))
    if close is None:
        return None
    session = reading.get("last_session")
    zone = reading.get("order_block")
    low = _number(zone.get("low")) if isinstance(zone, dict) else None
    high = _number(zone.get("high")) if isinstance(zone, dict) else None
    gap = _number(zone.get("zone_to_close_pct")) if isinstance(zone, dict) else None
    return {
        "symbol": _bare(symbol),
        "session": session if isinstance(session, int) and not isinstance(session, bool) else None,
        "close": close,
        "atr_pct": _number(reading.get("atr_pct")),
        "rvol": _number(reading.get("rvol")),
        "zone": None if low is None or high is None else [low, high, gap],
    }


def _bars_section(verdict: dict[str, Any], cycle: str) -> dict[str, Any]:
    """Project ``verdict.bar_metrics`` into the block, keeping the zones in view."""
    source = verdict.get("bar_metrics")
    if not isinstance(source, dict):
        return {"status": "absent", "cycle": cycle, "rows": []}
    rows: list[dict[str, Any]] = []
    symbols = source.get("symbols")
    if isinstance(symbols, dict):
        for symbol, reading in symbols.items():
            row = _bar_row(str(symbol), reading)
            if row is not None:
                rows.append(row)
    rows.sort(key=lambda row: (row["zone"] is None, row["symbol"]))
    section: dict[str, Any] = {
        "status": _text(source.get("status"), "absent"),
        "cycle": cycle,
        "as_of": _text(source.get("as_of")) or None,
        "rows": rows[:BARS_ROW_LIMIT],
    }
    if isinstance(source.get("detail"), str):
        section["detail"] = source["detail"][:160]
    missing = source.get("without_history")
    if isinstance(missing, list):
        section["missing"] = [_bare(str(item)) for item in missing][:BARS_MISSING_LIMIT]
    if len(rows) > BARS_ROW_LIMIT:
        section["dropped"] = len(rows) - BARS_ROW_LIMIT
    return section


def build_block(
    snapshot: object,
    verdict: object,
    *,
    run_id: str | None = None,
    session_id: str | None = None,
    started_at: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return the panel payload for one cycle, or raise :class:`LiveEmitError`."""
    snap = _object(snapshot, "snapshot")
    result = _object(verdict, "verdict")
    if "approved" not in result or "rejected" not in result:
        raise LiveEmitError("verdict is missing 'approved' or 'rejected'")

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    as_of = moment.isoformat()
    this_run = _text(run_id, _cycle_id(moment))
    # An unknown start stays empty so the Function can use the session's own created_at.
    started = _text(started_at)

    positions = _positions(snap)
    quotes = parse_quotes(snap.get("quotes"))
    orders = _orders(snap)
    acct = _object(snap.get("account") or {}, "account")
    approved_rows = _array(result.get("approved"), "approved")
    rejected_rows = _array(result.get("rejected"), "rejected")
    latest_run = _run(
        this_run,
        _text(session_id),
        started,
        as_of,
        result,
        len(approved_rows),
        len(rejected_rows),
    )
    return {
        "v": BLOCK_VERSION,
        "as_of": as_of,
        "run": latest_run,
        "bars": _bars_section(result, this_run),
        "snapshot": {
            "as_of": as_of,
            "account": _account(snap, len(positions), as_of),
            "market": _market(snap, [quote.is_us_regular_session for quote in quotes], as_of),
            "positions": positions,
            "orders": orders,
            "candidates": _candidates(result),
            "activity": _activity(as_of, result, len(approved_rows), len(rejected_rows)),
            "performance": {
                "day_pnl": None,
                "day_pnl_percent": None,
                "open_positions": len(positions),
                "orders_today": len(orders),
                "closed_trades": None,
            },
            "latest_run": latest_run,
            "live_source": "cloud_paper_cycle",
        },
        "journal": {
            "as_of": as_of,
            "account": {
                "id": _text(acct.get("account_id")),
                "market_id": _number(acct.get("market_id")),
                "mode": _text(acct.get("mode"), "Paper Trading"),
                "currency": _text(acct.get("currency"), "USD"),
                "cash": _rounded(_number(acct.get("cash"))),
                "total_assets": _rounded(_number(acct.get("total_assets"))),
                "starting_assets": _rounded(_number(acct.get("starting_assets"))),
                "buying_power": _rounded(_number(acct.get("buying_power"))),
            },
            "summary": {
                "rejected_intents": len(rejected_rows),
                "orders": len(orders),
                "fills": sum(1 for row in orders if row["status"] == "FILLED"),
                "day_pnl": None,
                "realized_pnl": None,
                "unrealized_pnl": _rounded(sum(row["unrealized_pnl"] or 0.0 for row in positions)),
            },
            "entries": _entries(orders, result, this_run),
            "positions": positions,
            "linkage_note": (
                "Entries come from the paper order rows and the gate verdict this cycle read, "
                "so they need no separate collector run."
            ),
        },
    }


def render_block(block: dict[str, Any], limit: int = MAX_BYTES) -> str:
    """Render one line of JSON, shrinking the largest arrays until it fits."""
    payload = json.dumps(block, sort_keys=True, separators=(",", ":"))
    if len(payload.encode()) <= limit:
        return payload
    trimmed = cast("dict[str, Any]", json.loads(payload))
    snapshot = _object(trimmed.get("snapshot"), "snapshot")
    journal = _object(trimmed.get("journal"), "journal")
    bars = _object(trimmed.get("bars") or {}, "bars")
    plan = (
        ("orders", snapshot, 5),
        ("entries", journal, 5),
        ("positions", snapshot, 5),
        ("candidates", snapshot, 3),
        ("rows", bars, 3),
        ("entries", journal, 0),
        ("orders", snapshot, 0),
    )
    for key, container, floor in plan:
        rows = _array(container.get(key), key)
        before = len(rows)
        while len(rows) > floor and len(payload.encode()) > limit:
            rows.pop()
            payload = json.dumps(trimmed, sort_keys=True, separators=(",", ":"))
        if len(rows) < before:
            trimmed["truncated"] = True
            payload = json.dumps(trimmed, sort_keys=True, separators=(",", ":"))
        if len(payload.encode()) <= limit:
            return payload
    raise LiveEmitError("block still exceeds the byte budget after trimming")


def main(argv: Sequence[str] | None = None) -> int:
    """Read a cycle's snapshot and verdict, then print one JSON block."""
    parser = argparse.ArgumentParser(
        prog="moomoo_pilot.live_emit",
        description="Render the dashboard live block from a paper cycle's files.",
    )
    parser.add_argument("--snapshot", required=True, help="Snapshot JSON the gate read.")
    parser.add_argument("--verdict", required=True, help="Verdict JSON the gate wrote.")
    parser.add_argument("--output", default=None, help="Write the block here instead of stdout.")
    parser.add_argument("--run-id", default=None, help="Cycle id; defaults to the UTC minute.")
    parser.add_argument("--session-id", default=None, help="Cloud Agents session id.")
    parser.add_argument("--started-at", default=None, help="RFC 3339 cycle start time.")
    args = parser.parse_args(argv)

    try:
        snapshot = json.loads(Path(args.snapshot).read_text("utf-8"))
        verdict = json.loads(Path(args.verdict).read_text("utf-8"))
        payload = render_block(
            build_block(
                snapshot,
                verdict,
                run_id=args.run_id,
                session_id=args.session_id,
                started_at=args.started_at,
            )
        )
    except (OSError, ValueError, GateError, LiveEmitError) as exc:
        sys.stderr.write(f"live_emit unavailable: {exc}\n")
        return 2

    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    else:
        sys.stdout.write(payload + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
