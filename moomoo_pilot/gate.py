"""Invokable risk gate: a JSON snapshot in, an ordered verdict out.

The numeric caps live in :mod:`moomoo_pilot.risk`, which a caller outside this
process cannot reach. This module exposes the same checks as a command so an
unattended run decides with code instead of prose.

Exit intents are evaluated before any capacity test and never consume the
position cap, because that cap gates new risk and must not block de-risking. A
full book therefore still produces SELL intents, and an over-cap book cannot be
used as a reason to skip the exit pass. Each approved BUY spends one slot of the
cap for the rest of the batch, so the per-run order budget cannot turn nine held
positions into twelve; an exit that has not filled does not open a slot.

Entry intents are derived the same way the local engine derives them: the
snapshot's quote rows pass through :class:`~moomoo_pilot.universe.UniverseSelectorV1`
and :func:`moomoo_pilot.strategy.evaluate`, so the turnover rank, the price,
spread and age filters, the sma20 momentum gate, and the whole-share clamp are
code in both paths rather than arithmetic in a prompt. A supplied BUY is
rejected while ``quotes`` are present, because honouring it would let a model
promote an entry the selector rejected. A quote with no ``sma20`` can never
become an entry: the momentum gate fails closed, so a snapshot that omits the
field approves no buys instead of guessing.

Exit codes: ``0`` means the verdict approved at least one intent, ``1`` means it
approved none, and ``2`` means the snapshot was unusable. Nothing may be
submitted on a non-zero code, so a shell ``&&`` chain cannot place an order the
gate did not approve.

Each cycle also measures the daily bars the collector publishes into the
repository and records ATR, relative volume, and the current order block per
symbol under ``bar_metrics``. That block is instrumentation for replay and for the
dashboard, never an input: it is computed after the caps are decided, cannot
change an approval or an exit code, and reports its own status so a stale or
missing bars file reads as a data problem rather than as a market one.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from moomoo_pilot import config
from moomoo_pilot.bars import BarError, bar_metrics, parse_bars
from moomoo_pilot.exit import evaluate_exits
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.risk import AccountSnapshot, evaluate_order
from moomoo_pilot.strategy import evaluate as evaluate_entries
from moomoo_pilot.types import Position, Quote, SelectionResult
from moomoo_pilot.universe import UniverseSelectorV1

SCHEMA_VERSION = 2

#: Daily bars the collector publishes into the repository, read-only for the cycle.
BARS_FILE = Path(__file__).resolve().parents[1] / "data" / "bars.json"

SUPPLIED_BUY_REASON = "entries are derived from snapshot quotes, so a supplied BUY is not used"

__all__ = [
    "BARS_FILE",
    "SCHEMA_VERSION",
    "SUPPLIED_BUY_REASON",
    "GateError",
    "is_regular_session",
    "main",
    "run_gate",
]


class GateError(ValueError):
    """Raised when the snapshot cannot be used; the gate fails closed."""


def is_regular_session(state: object) -> bool:
    """Return True only for a market-state string listed as US regular hours."""
    return isinstance(state, str) and state in config.US_REGULAR_SESSION_STATES


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GateError(f"{name} must be a JSON object")
    return cast("dict[str, Any]", value)


def _array(value: object, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise GateError(f"{name} must be a JSON array")
    return value


def _field(row: dict[str, Any], key: str, name: str) -> Any:
    if key not in row:
        raise GateError(f"{name} is missing '{key}'")
    return row[key]


def _integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise GateError(f"{name} must be an integer")
    return value


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GateError(f"{name} must be a number")
    return float(value)


def parse_positions(rows: object) -> tuple[Position, ...]:
    """Build validated positions from the snapshot's ``positions`` array.

    A flat row is dropped rather than rejected, because the paper account keeps
    listing a closed symbol with quantity 0 and cost 0 while :class:`Position`
    needs both to be positive. Counting such a row would trip the position cap and
    report the symbol as still held, so a book with free room could not enter.
    """
    parsed: list[Position] = []
    for index, raw in enumerate(_array(rows, "positions")):
        name = f"positions[{index}]"
        row = _object(raw, name)
        try:
            quantity = _integer(_field(row, "quantity", name), f"{name} quantity")
            if quantity == 0:
                continue
            parsed.append(
                Position(
                    symbol=str(_field(row, "symbol", name)),
                    quantity=quantity,
                    average_cost=_number(_field(row, "average_cost", name), f"{name} cost"),
                    last_price=_number(_field(row, "last_price", name), f"{name} last price"),
                )
            )
        except ValueError as exc:
            raise GateError(f"{name}: {exc}") from exc
    return tuple(parsed)


def parse_quotes(rows: object) -> tuple[Quote, ...]:
    """Build exit-eligibility quotes from the snapshot's ``quotes`` array.

    Each row carries either ``market_state`` from the feed or an already
    resolved ``is_us_regular_session``; a row with neither fails closed.
    ``sma20`` is optional and drives the momentum gate: a row without it stays
    eligible for an exit but can never be promoted to an entry.
    """
    parsed: list[Quote] = []
    for index, raw in enumerate(_array(rows, "quotes")):
        name = f"quotes[{index}]"
        row = _object(raw, name)
        session = row.get("is_us_regular_session")
        if session is None:
            session = is_regular_session(_field(row, "market_state", name))
        elif not isinstance(session, bool):
            raise GateError(f"{name} is_us_regular_session must be a boolean")
        bid = row.get("bid")
        sma_raw = row.get("sma20")
        try:
            parsed.append(
                Quote(
                    symbol=str(_field(row, "symbol", name)),
                    security_type=str(row.get("security_type", config.ALLOWED_SECURITY_TYPE)),
                    is_us_regular_session=session,
                    suspended=bool(_field(row, "suspended", name)),
                    price=_number(_field(row, "price", name), f"{name} price"),
                    one_day_dollar_turnover=_number(
                        row.get("one_day_dollar_turnover", 0.0), f"{name} turnover"
                    ),
                    spread_bps=_number(_field(row, "spread_bps", name), f"{name} spread_bps"),
                    quote_age_seconds=_number(
                        _field(row, "quote_age_seconds", name), f"{name} quote_age_seconds"
                    ),
                    bid=None if bid is None else _number(bid, f"{name} bid"),
                    sma20=None if sma_raw is None else _number(sma_raw, f"{name} sma20"),
                )
            )

        except ValueError as exc:
            raise GateError(f"{name}: {exc}") from exc
    return tuple(parsed)


def parse_intent(row: object, name: str) -> OrderIntent:
    """Build a candidate intent from one entry of the ``intents`` array."""
    data = _object(row, name)
    limit_price = data.get("limit_price")
    try:
        return OrderIntent(
            symbol=str(_field(data, "symbol", name)),
            side=Side(str(_field(data, "side", name)).upper()),
            quantity=_integer(_field(data, "quantity", name), f"{name} quantity"),
            order_type=OrderType(str(_field(data, "order_type", name)).upper()),
            limit_price=None if limit_price is None else _number(limit_price, f"{name} price"),
            reason=str(data.get("reason", "")),
            strategy_id=str(data.get("strategy_id", "")),
        )
    except ValueError as exc:
        raise GateError(f"{name}: {exc}") from exc


def _reprice(
    positions: Sequence[Position],
    quotes: Sequence[Quote],
) -> tuple[Position, ...]:
    """Point each position's reference price at the quote that triggers it.

    :func:`moomoo_pilot.exit.evaluate_exits` anchors the sell limit to the quote
    price and :func:`moomoo_pilot.risk._evaluate_sell` bands it against
    ``position.last_price``. If those two disagree the exit is rejected as out of
    band, which reproduces the skip this gate exists to prevent.
    """
    price_by_symbol = {quote.symbol: quote.price for quote in quotes}
    return tuple(
        replace(position, last_price=price_by_symbol[position.symbol])
        if position.symbol in price_by_symbol
        else position
        for position in positions
    )


def _detail(source: str, intent: OrderIntent) -> dict[str, object]:
    """Render one candidate the way approved and rejected rows both report it."""
    return {
        "source": source,
        "symbol": intent.symbol,
        "side": intent.side.value,
        "quantity": intent.quantity,
        "limit_price": intent.limit_price,
    }


def _bare_symbol(symbol: str) -> str:
    """Strip a ``US.`` style market prefix so quote rows match the bars file keys."""
    _, sep, tail = symbol.partition(".")
    return (tail if sep and tail else symbol).upper()


def _shadow_bars(symbols: Sequence[str], bars: object) -> dict[str, object]:
    """Measure the cycle's symbols against the published daily bars.

    Diagnostics are read-only in the strongest sense available here: they cannot
    raise into the verdict, because a missing or malformed bars file must not turn
    a tradeable cycle into exit code ``2`` and block orders the caps already
    approved. Whatever goes wrong is reported as a status instead.
    """
    if bars is None:
        return {"status": "absent", "symbols": {}}
    if not isinstance(bars, Mapping):
        return {"status": "error", "detail": "bars payload is not a JSON object", "symbols": {}}
    load_error = bars.get("load_error")
    if isinstance(load_error, str):
        return {"status": "error", "detail": load_error, "symbols": {}}
    try:
        parsed = parse_bars(bars)
    except BarError as exc:
        return {"status": "error", "detail": str(exc), "symbols": {}}

    readings: dict[str, object] = {}
    missing: list[str] = []
    for symbol in sorted({_bare_symbol(item) for item in symbols}):
        rows = parsed.get(symbol)
        if rows is None:
            missing.append(symbol)
            continue
        readings[symbol] = bar_metrics(rows)
    as_of = bars.get("as_of")
    return {
        "status": "ok",
        "as_of": as_of if isinstance(as_of, str) else None,
        "symbols": readings,
        "without_history": missing,
    }


def _entry_capacity(account: AccountSnapshot, budget: int) -> int:
    """How many more BUY rows a later snapshot could still approve.

    Counts only the three account-level tests, in code rather than prose: the
    position cap, the asset floor, and the per-run budget the sells just consumed.
    It ignores every per-name screen, so ``0`` means the entry pass cannot approve
    anything and the caller may skip the selection reads, while ``1`` or more only
    means an entry remains possible.
    """
    if account.total_assets < config.MIN_TOTAL_ASSETS_USD:
        return 0
    slots = config.MAX_CONCURRENT_POSITIONS - len(account.positions)
    return max(0, min(slots, config.MAX_TOTAL_ORDERS_PER_RUN - budget))


def run_gate(request: object, *, bars: object = None) -> dict[str, object]:
    """Apply the deterministic caps to a snapshot and return the verdict.

    ``bars`` is the collector's daily-bar document. It is measured and reported
    under ``bar_metrics`` only: no cap, intent, or exit code reads it.
    """
    payload = _object(request, "request")
    account_row = _object(_field(payload, "account", "request"), "account")
    quote_rows = payload.get("quotes")
    exits_evaluated = quote_rows is not None
    quotes = parse_quotes(quote_rows)
    positions = _reprice(parse_positions(payload.get("positions")), quotes)
    try:
        account = AccountSnapshot(
            account_id=str(_field(account_row, "account_id", "account")),
            market_id=_integer(_field(account_row, "market_id", "account"), "account market_id"),
            total_assets=_number(_field(account_row, "total_assets", "account"), "total_assets"),
            positions=positions,
        )
    except ValueError as exc:
        raise GateError(f"account: {exc}") from exc

    submitted = tuple(str(item) for item in _array(payload.get("submitted_today"), "submitted"))
    sold = tuple(str(item) for item in _array(payload.get("sold_today"), "sold"))
    budget = _integer(payload.get("orders_this_run", 0), "orders_this_run")

    candidates: list[tuple[str, OrderIntent]] = []
    selection: SelectionResult | None = None
    approved: list[dict[str, object]] = []
    rejected: list[dict[str, object]] = []
    if exits_evaluated:
        candidates.extend(("exit", intent) for intent in evaluate_exits(account.positions, quotes))
        selection = UniverseSelectorV1().select(quotes)
        candidates.extend(("entry", intent) for intent in evaluate_entries(selection))
    for index, raw in enumerate(_array(payload.get("intents"), "intents")):
        intent = parse_intent(raw, f"intents[{index}]")
        if exits_evaluated and intent.side is Side.BUY:
            rejected.append({**_detail("supplied", intent), "reason": SUPPLIED_BUY_REASON})
            continue
        candidates.append(("supplied", intent))

    decided: set[tuple[str, Side]] = set()
    pending_buys = 0
    for source, intent in candidates:
        pair = (intent.symbol, intent.side)
        if pair in decided:
            rejected.append(
                {**_detail(source, intent), "reason": "duplicate symbol and side in this run"}
            )
            continue
        decision = evaluate_order(intent, account, submitted, sold, budget, pending_buys)
        if decision.allowed:
            decided.add(pair)
            budget += 1
            if intent.side is Side.BUY:
                pending_buys += 1
            approved.append(intent.to_dict())
        else:
            rejected.append({**_detail(source, intent), "reason": decision.reason})

    watched = [position.symbol for position in account.positions]
    if selection is not None:
        watched.extend(quote.symbol for quote in selection.candidates)

    return {
        "schema": SCHEMA_VERSION,
        "exits_evaluated": exits_evaluated,
        "positions_held": len(account.positions),
        "position_cap": config.MAX_CONCURRENT_POSITIONS,
        "max_orders_per_run": config.MAX_TOTAL_ORDERS_PER_RUN,
        "orders_this_run": budget,
        "entry_capacity": _entry_capacity(account, budget),
        "bar_metrics": _shadow_bars(watched, bars),
        "universe_candidates": (
            [] if selection is None else [quote.symbol for quote in selection.candidates]
        ),
        "universe_digest": None if selection is None else selection.digest,
        "any_approved": bool(approved),
        "approved": approved,
        "rejected": rejected,
    }


def _read_bars(path: Path) -> object:
    """Load the daily-bar document, or describe why it could not be loaded.

    A file that is simply absent is the normal case for a checkout without the
    collector's commit, so it is reported as ``absent`` rather than an error. A file
    that exists but cannot be read or parsed is a real fault worth naming.
    """
    try:
        text = path.read_text("utf-8")
    except OSError:
        return None
    try:
        return json.loads(text)
    except ValueError as exc:
        return {"load_error": f"{path.name}: {exc}"}


def main(argv: Sequence[str] | None = None) -> int:
    """Read a snapshot, print the verdict, and return the gate's exit code."""
    parser = argparse.ArgumentParser(
        prog="moomoo_pilot.gate",
        description="Decide paper-order intents against the deterministic caps.",
    )
    parser.add_argument(
        "--input",
        default="-",
        help="Path to the snapshot JSON, or '-' to read stdin (default).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Write the verdict to this path; omit to print to stdout.",
    )
    parser.add_argument(
        "--bars",
        default=str(BARS_FILE),
        help="Daily-bar JSON to record as diagnostics; it cannot affect the decision.",
    )
    args = parser.parse_args(argv)

    verdict: dict[str, object]
    try:
        text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text("utf-8")
        verdict = run_gate(json.loads(text), bars=_read_bars(Path(args.bars)))
        code = 0 if verdict["any_approved"] is True else 1
    except (OSError, ValueError, GateError) as exc:
        verdict = {
            "schema": SCHEMA_VERSION,
            "any_approved": False,
            "approved": [],
            "rejected": [],
            "error": str(exc),
        }
        code = 2

    rendered = json.dumps(verdict, sort_keys=True, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
