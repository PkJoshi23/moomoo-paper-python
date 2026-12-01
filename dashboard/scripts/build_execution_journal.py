from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
DATA = ROOT / "data"
OUTPUT = DATA / "execution-journal.json"
SNAPSHOT = DATA / "snapshot.json"
ET = ZoneInfo("America/New_York")
MOOMOO = shutil.which("moomoo.cmd") or shutil.which("moomoo")
if not MOOMOO:
    raise RuntimeError("Moomoo CLI is not installed or is not on PATH")


def run_json(*args: str) -> dict[str, Any]:
    result = subprocess.run(
        [MOOMOO, *args, "--format", "json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"moomoo {' '.join(args[:3])} failed: {result.stderr.strip()[:180]}")
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise RuntimeError(f"moomoo {' '.join(args[:3])} returned an invalid response")
    return payload


def finite_number(value: object) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def first_value(record: dict[str, Any], *keys: str) -> object:
    for key in keys:
        if record.get(key) not in (None, ""):
            return record[key]
    return None


def required_list(payload: dict[str, Any], *keys: str) -> list[Any]:
    bodies = [payload]
    nested = payload.get("data")
    if isinstance(nested, dict):
        bodies.append(nested)
    for body in bodies:
        for key in keys:
            value = body.get(key)
            if isinstance(value, list):
                return value
    raise RuntimeError(f"Moomoo response is missing a {'/'.join(keys)} list")


def order_side(order: dict[str, Any]) -> str:
    raw = str(first_value(order, "side", "order_side") or "").upper()
    if raw in {"1", "BUY"}:
        return "BUY"
    if raw in {"2", "SELL"}:
        return "SELL"
    match = re.search(r"-(BUY|SELL)\b", str(order.get("text") or ""), re.IGNORECASE)
    return match.group(1).upper() if match else (raw or "—")


def order_status(order: dict[str, Any], filled: float, quantity: float) -> str:
    if quantity > 0 and filled >= quantity:
        return "FILLED"
    if filled > 0:
        return "PARTIAL"
    raw = first_value(order, "order_status", "status", "status_name")
    return "SUBMITTED" if raw in (1, "1") else str(raw or "UNKNOWN")


def timestamp(value: object) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return value
    else:
        number = finite_number(value)
    if number is None or not math.isfinite(number):
        return None
    if number > 1e15:
        number /= 1_000_000
    elif number > 1e12:
        number /= 1_000
    return datetime.fromtimestamp(number, UTC).isoformat()


def symbol_name(value: object) -> str:
    return str(value or "").removeprefix("US.").removeprefix("HK.")


def order_run_id(order: dict[str, Any]) -> str | None:
    match = re.search(r"sess_[A-Za-z0-9_-]+", json.dumps(order, sort_keys=True))
    return match.group(0) if match else None


def order_entry(order: dict[str, Any]) -> dict[str, Any]:
    filled_quantity = (
        finite_number(
            first_value(order, "cum_qty", "filled_qty", "filled_quantity", "deal_qty", "qty_deal")
        )
        or 0
    )
    quantity = finite_number(first_value(order, "qty", "order_qty", "quantity")) or 0
    price = finite_number(
        first_value(order, "avg_fill_price", "filled_avg_price", "avg_price", "price")
    )
    event_quantity = filled_quantity if filled_quantity > 0 else quantity
    notional = event_quantity * price if price is not None else None
    order_id = first_value(order, "order_id", "id")
    symbol = symbol_name(first_value(order, "code", "symbol"))
    status = order_status(order, filled_quantity, quantity)
    if filled_quantity > 0:
        details = f"Moomoo order {order_id or 'record'} · {filled_quantity:g} filled"
        if price is not None:
            details += f" at ${price:,.2f}"
    else:
        details = f"Moomoo order {order_id or 'record'} · {status}"
    return {
        "id": str(order_id or f"order-{status}-{symbol}"),
        "occurred_at": timestamp(
            first_value(order, "fill_time", "deal_time", "update_time", "create_time", "time")
        ),
        "event": "fill" if filled_quantity > 0 else "order",
        "status": status,
        "symbol": symbol,
        "side": order_side(order),
        "order_type": str(first_value(order, "order_type", "type") or "—"),
        "quantity": event_quantity,
        "price": price,
        "notional": notional,
        "pnl": finite_number(
            first_value(order, "realized_profit", "realized_pnl", "profit", "pnl")
        ),
        "run_id": order_run_id(order),
        "details": details,
        "source": "Moomoo simulated order history",
    }


def position_record(position: dict[str, Any]) -> dict[str, Any]:
    quantity = finite_number(first_value(position, "qty", "quantity")) or 0
    price = finite_number(
        first_value(position, "last_price", "current_price", "cur_price", "market_price")
    )
    return {
        "symbol": symbol_name(first_value(position, "code", "symbol")),
        "name": first_value(position, "stock_name", "name"),
        "quantity": quantity,
        "average_cost": finite_number(
            first_value(position, "average_cost", "buy_avg_price", "cost_price", "avg_cost")
        ),
        "last_price": price,
        "market_value": finite_number(first_value(position, "market_value", "mv")),
        "unrealized_pnl": finite_number(
            first_value(position, "profit", "unrealized_profit", "unrealized_pnl", "pl", "pnl")
        ),
    }


def market_record() -> dict[str, Any]:
    now = datetime.now(UTC)
    try:
        states = required_list(run_json("market-state", "US.AAPL"), "market_state_list")
    except RuntimeError:
        states = []
    item = next((state for state in states if isinstance(state, dict)), {})
    raw = str(item.get("market_state") or "UNKNOWN")

    calendar: dict[str, dict[str, Any]] = {}
    start = datetime.now(ET).date()
    try:
        days = required_list(
            run_json(
                "trading-days",
                "--market",
                "US",
                "--start",
                start.isoformat(),
                "--end",
                (start + timedelta(days=400)).isoformat(),
            ),
            "trading_days",
        )
    except RuntimeError:
        days = []
    for day in days:
        if not isinstance(day, dict):
            continue
        date = str(day.get("time") or "")
        seconds = finite_number(day.get("trade_second"))
        if date and seconds:
            calendar[date] = {
                "session": str(day.get("trade_date_type") or "WHOLE"),
                "trade_seconds": int(seconds),
            }

    return {
        "state": raw,
        "is_open": raw in {"MORNING", "AFTERNOON"},
        "session": "US regular session",
        "as_of": now.isoformat(),
        "quote_symbol": "US.AAPL",
        "traded_seconds": finite_number(item.get("traded_seconds")),
        "total_seconds": finite_number(item.get("total_seconds")),
        "calendar": {
            "market": "US",
            "timezone": "America/New_York",
            "open": "09:30",
            "days": calendar,
        },
    }


def main() -> None:
    snapshot = json.loads((DATA / "snapshot.json").read_text(encoding="utf-8"))
    funds = run_json("sim", "account", "funds", "-a", snapshot["account"]["account_id"])
    history = run_json(
        "sim",
        "order",
        "history",
        "-a",
        snapshot["account"]["account_id"],
        "-m",
        "US",
        "--page-size",
        "100",
    )
    positions_payload = run_json(
        "sim", "position", "-a", snapshot["account"]["account_id"], "-m", "US"
    )

    raw_orders = required_list(history, "orders")
    orders = [order_entry(order) for order in raw_orders if isinstance(order, dict)]
    raw_positions = required_list(positions_payload, "positions", "position_list")
    positions = [
        position_record(position) for position in raw_positions if isinstance(position, dict)
    ]

    latest_run = snapshot["latest_run"]
    runs = snapshot.get("runs") or [latest_run]
    decisions = []
    for candidate in snapshot.get("candidates", []):
        decision = str(candidate.get("decision") or "UNKNOWN").upper()
        decisions.append(
            {
                "id": f"decision-{latest_run['session_id']}-{candidate['symbol']}",
                "occurred_at": latest_run.get("finished_at"),
                "event": "decision",
                "status": "REJECTED" if decision in {"BLOCKED", "REJECTED"} else decision,
                "symbol": candidate["symbol"],
                "side": candidate.get("side"),
                "order_type": candidate.get("order_type"),
                "quantity": finite_number(candidate.get("quantity")),
                "price": finite_number(candidate.get("limit_price")),
                "notional": finite_number(candidate.get("notional")),
                "pnl": None,
                "run_id": latest_run["session_id"],
                "details": candidate.get("reason") or "No reason recorded",
                "source": "Verified pilot snapshot",
            }
        )

    entries = sorted(
        [*decisions, *orders],
        key=lambda entry: entry.get("occurred_at") or "",
        reverse=True,
    )
    realized_pnl = finite_number(first_value(funds, "realized_profit", "realized_pnl"))
    unrealized_pnl = finite_number(first_value(funds, "unrealized_profit", "unrealized_pnl"))
    if unrealized_pnl is None and positions:
        values = [position["unrealized_pnl"] for position in positions]
        if all(value is not None for value in values):
            unrealized_pnl = sum(value for value in values if value is not None)

    now = datetime.now(UTC)
    account = snapshot["account"]
    total_assets = finite_number(funds.get("total_asset"))
    starting_assets = finite_number(account.get("starting_assets"))
    if starting_assets is None:
        if not account.get("positions_count"):
            starting_assets = finite_number(account.get("total_assets"))
        elif total_assets is not None:
            starting_assets = total_assets
    equity_pnl = (
        total_assets - starting_assets
        if total_assets is not None and starting_assets is not None
        else None
    )
    today = now.astimezone(ET).date()
    today_orders = [
        order
        for order in orders
        if order["occurred_at"]
        and datetime.fromisoformat(order["occurred_at"]).astimezone(ET).date() == today
    ]

    account.update(
        {
            "as_of": now.isoformat(),
            "source": "Moomoo simulated account funds, positions, and order history",
            "starting_assets": starting_assets,
            "cash": finite_number(funds.get("balance")),
            "total_assets": total_assets,
            "buying_power": finite_number(funds.get("max_power_long")),
            "long_market_value": finite_number(funds.get("long_mv")),
            "positions_count": len(positions),
        }
    )
    performance = snapshot.setdefault("performance", {})
    performance.update(
        {
            "day_pnl": equity_pnl,
            "day_pnl_percent": (
                round(equity_pnl / starting_assets * 100, 4)
                if equity_pnl is not None and starting_assets
                else None
            ),
            "open_positions": len(positions),
            "orders_today": len(today_orders),
            "closed_trades": sum(
                order["event"] == "fill" and order["side"] == "SELL" for order in today_orders
            ),
        }
    )
    snapshot["positions"] = positions
    snapshot["market"] = market_record()
    snapshot["as_of"] = now.isoformat()

    result = {
        "as_of": now.isoformat(),
        "account": {
            "id": account["account_id"],
            "market_id": account["market_id"],
            "mode": "Paper Trading",
            "currency": account["currency"],
            "cash": account["cash"],
            "total_assets": total_assets,
            "starting_assets": starting_assets,
            "buying_power": account["buying_power"],
        },
        "summary": {
            "rejected_intents": sum(entry["status"] == "REJECTED" for entry in entries),
            "orders": len(orders),
            "fills": sum(entry["event"] == "fill" for entry in entries),
            "day_pnl": equity_pnl,
            "realized_pnl": realized_pnl,
            "unrealized_pnl": unrealized_pnl,
        },
        "runs": runs,
        "entries": entries,
        "positions": positions,
        "linkage_note": (
            "Orders link to an agent run only when Moomoo returns a session ID in the order record."
        ),
    }
    for path, payload in ((OUTPUT, result), (SNAPSHOT, snapshot)):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(path)
    print(
        f"Wrote {OUTPUT} and {SNAPSHOT} with {len(decisions)} decisions, "
        f"{len(orders)} order records, and {len(positions)} positions",
        flush=True,
    )


if __name__ == "__main__":
    main()
