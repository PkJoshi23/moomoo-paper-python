"""Rebuild live/snapshot.json and live/execution-journal.json from the Moomoo paper account.

Reads only: simulated account funds, positions, order history, market state, and the
US trading calendar. Never places, modifies, or cancels anything.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
DIST_DATA = ROOT / "dist" / "data"
SNAPSHOT = DATA / "snapshot.json"
JOURNAL = DATA / "execution-journal.json"
ET = ZoneInfo("America/New_York")
ACCOUNT = "5829703"
MARKET = "US"
STARTING_ASSETS = 1_000_000.0
CYCLE_SECONDS = 600
CYCLE_ID = "cyc-%s"
OPEN_STATES = {"TRADING", "MORNING", "AFTERNOON"}
ORDER_STATUS = {1: "INITIAL", 2: "SUBMITTING", 3: "SUBMITTED", 4: "FILLED", 5: "CANCELED", 6: "FAILED", 7: "DISABLED", 8: "DELETED"}
MOOMOO = shutil.which("moomoo.cmd") or shutil.which("moomoo")
if not MOOMOO:
    raise RuntimeError("Moomoo CLI is not installed or is not on PATH")


def run_json(*args: str) -> dict | list:
    command = [MOOMOO, *args, "--format", "json"]
    for attempt in range(4):
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=90)
        if result.returncode:
            message = result.stderr.strip() or result.stdout.strip()
            retry = re.search(r"retry after (\d+)s", message)
            if attempt == 3:
                raise RuntimeError(f"{' '.join(args[:3])} failed: {message[:200]}")
            time.sleep(int(retry.group(1)) + 1 if retry else 5 * (attempt + 1))
            continue
        return json.loads(result.stdout)
    raise RuntimeError(f"{' '.join(args[:3])} failed")


def iso_from_us(value: str | int) -> str:
    return datetime.fromtimestamp(int(value) / 1_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cycle_id_from_us(value: str | int) -> str:
    start = int(int(value) / 1_000_000) // CYCLE_SECONDS * CYCLE_SECONDS
    return CYCLE_ID % datetime.fromtimestamp(start, UTC).strftime("%Y%m%dT%H%MZ")


def floor_cycle(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0, tzinfo=UTC) - timedelta(minutes=now.minute % 10)


def next_run(now: datetime) -> str:
    candidate = now.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(10 * 24 * 60):
        if candidate.weekday() < 5 and 13 <= candidate.hour <= 20 and candidate.minute % 10 == 0:
            return candidate.strftime("%Y-%m-%dT%H:%M:%SZ")
        candidate += timedelta(minutes=1)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def cycle_record(orders: list[dict]) -> dict:
    symbols = []
    for order in orders:
        symbol = order["symbol"]
        if symbol not in symbols:
            symbols.append(symbol)
    return {
        "id": cycle_id_from_us(orders[-1]["create_time"]),
        "title": "Moomoo paper cycle - every 10 minutes",
        "status": "idle",
        "result": "TRADE",
        "reason": "Reconstructed from Moomoo paper order history; agent-side evaluation is shown live in the Agents view",
        "started_at": iso_from_us(orders[-1]["create_time"]),
        "finished_at": iso_from_us(max(int(order["update_time"]) for order in orders)),
        "reviewer": "N/A",
        "credits": None,
        "active_seconds": None,
        "selected_universe": symbols,
        "universe_digest": "Derived from executed paper orders",
        "orders_submitted": len(orders),
    }


RISK_LIMITS = {
    "max_order_usd": 1000,
    "max_positions": 10,
    "min_assets_usd": 999500,
    "max_spread_bps": 10,
    "max_quote_age_seconds": 30,
    "max_orders_per_run": 3,
    "allowed_side": "BUY / SELL full exit",
    "allowed_order_type": "LIMIT",
    "live_trading": False,
    "exit_stop_loss_pct": 5,
    "exit_take_profit_pct": 10,
    "max_sell_orders_per_run": 3,
    "no_rebuy_same_day": True,
}


def load_static() -> dict:
    try:
        previous = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    return {
        "agents": previous.get("agents", []),
        "risk_limits": RISK_LIMITS,
        "deployment": previous.get("deployment", {}),
    }


def main() -> None:
    now = datetime.now(UTC)
    today_et = now.astimezone(ET).date()
    start_us = int(datetime.combine(today_et, datetime.min.time(), ET).timestamp() * 1_000_000)
    end_us = int(now.timestamp() * 1_000_000)

    funds = run_json("sim", "account", "funds", "-a", ACCOUNT)
    positions = run_json("sim", "position", "-a", ACCOUNT, "-m", MARKET).get("positions", [])
    history = run_json(
        "sim", "order", "history", "-a", ACCOUNT, "-m", MARKET,
        "--start", str(start_us), "--end", str(end_us), "--page-size", "200",
    )
    orders = list(history.get("data", {}).get("orders", [])) if isinstance(history, dict) else list(history)
    orders.sort(key=lambda order: int(order["create_time"]))
    market = run_json("market-state", "US.AAPL").get("market_state_list", [{}])[0]
    calendar = run_json(
        "trading-days", "--market", "US",
        "--start", today_et.isoformat(),
        "--end", (today_et + timedelta(days=35)).isoformat(),
    ).get("trading_days", [])

    cash = float(funds["balance"])
    total_assets = float(funds["total_asset"])
    long_mv = float(funds["long_mv"])
    buying_power = float(funds["max_power_long"])

    state = market.get("market_state", "CLOSED")
    is_open = state in OPEN_STATES and int(market.get("traded_seconds") or 0) > 0

    position_rows = [
        {
            "symbol": row["symbol"],
            "name": row.get("stock_name") or row["symbol"],
            "quantity": float(row["qty"]),
            "average_cost": float(row["cost_price"]),
            "last_price": float(row["cur_price"]),
            "market_value": float(row["mv"]),
            "unrealized_pnl": float(row["profit"]),
        }
        for row in positions
        # The paper account keeps closed symbols as quantity-0 rows, and the gate
        # drops them before counting the book, so the panel must not list them either.
        if float(row["qty"]) > 0
    ]

    order_rows = [
        {
            "symbol": order["symbol"],
            "name": order.get("stock_name") or order["symbol"],
            "order_id": order["order_id"],
            "side": "BUY" if int(order["side"]) == 1 else "SELL",
            "order_type": "LIMIT" if int(order["order_type"]) == 1 else "MARKET",
            "quantity": float(order["qty"]),
            "limit_price": float(order["price"]),
            "avg_fill_price": float(order["avg_fill_price"]) if order.get("avg_fill_price") else None,
            "notional": round(float(order["cum_qty"]) * float(order["avg_fill_price"]), 2) if order.get("avg_fill_price") else 0,
            "status": ORDER_STATUS.get(int(order["status"]), str(order["status"])),
            "submitted_at": iso_from_us(order["create_time"]),
            "filled_at": iso_from_us(order["update_time"]) if int(order["status"]) == 4 else None,
        }
        for order in reversed(orders)
    ]
    orders_today = len(orders)

    cycles: dict[str, list[dict]] = {}
    for order in orders:
        cycles.setdefault(cycle_id_from_us(order["create_time"]), []).append(order)
    ordered_cycles = sorted(cycles.values(), key=lambda items: int(items[-1]["create_time"]), reverse=True)

    latest = ordered_cycles[0] if ordered_cycles else []
    if latest and int(latest[-1]["create_time"]) >= int((now - timedelta(minutes=60)).timestamp() * 1_000_000):
        latest_run = cycle_record(latest)
    else:
        latest_run = {
            "id": None,
            "title": "Moomoo paper cycle - every 10 minutes",
            "status": "idle",
            "result": "NO_TRADE",
            "reason": "No Moomoo paper orders recorded in the last 60 minutes",
            "started_at": floor_cycle(now).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "reviewer": "N/A",
            "credits": None,
            "active_seconds": None,
            "selected_universe": [],
            "universe_digest": "Derived from executed paper orders",
            "orders_submitted": 0,
        }

    candidate_orders = latest if latest_run["result"] == "TRADE" else []
    candidates = [
        {
            "symbol": order["symbol"],
            "decision": "Filled" if int(order["status"]) == 4 else ORDER_STATUS.get(int(order["status"]), "Ordered"),
            "reason": f"Filled at ${float(order['avg_fill_price']):,.2f}" if int(order["status"]) == 4 and order.get("avg_fill_price") else "Order recorded",
            "side": "BUY" if int(order["side"]) == 1 else "SELL",
            "order_type": "LIMIT" if int(order["order_type"]) == 1 else "MARKET",
            "quantity": float(order["qty"]),
            "limit_price": float(order["price"]),
            "notional": round(float(order["cum_qty"]) * float(order["avg_fill_price"]), 2) if order.get("avg_fill_price") else 0,
            "risk_codes": [],
            "quote_age_seconds": None,
        }
        for order in candidate_orders
    ]

    activity = []
    for items in ordered_cycles[:6]:
        fills = [order for order in items if int(order["status"]) == 4]
        if not fills:
            continue
        detail = ", ".join(
            f"{order['symbol']} {float(order['cum_qty']):g} @ ${float(order['avg_fill_price']):,.2f}"
            for order in fills
        )
        when = iso_from_us(max(int(order["update_time"]) for order in fills))
        activity.append(
            {
                "time": when,
                "type": "trade",
                "title": f"{len(fills)} paper order{'s' if len(fills) > 1 else ''} filled",
                "detail": detail + ".",
            }
        )

    static = load_static()
    deployment = dict(static["deployment"])
    deployment["next_run"] = next_run(now)

    day_pnl = round(total_assets - STARTING_ASSETS, 2)
    unrealized = round(sum(row["unrealized_pnl"] for row in position_rows), 2)
    filled_orders = [order for order in orders if int(order["status"]) == 4]

    snapshot = {
        "as_of": now.isoformat(),
        "account": {
            "name": "US Margin Account",
            "mode": "Paper Trading",
            "account_id": ACCOUNT,
            "market_id": 100,
            "currency": "USD",
            "cash": cash,
            "total_assets": total_assets,
            "buying_power": buying_power,
            "positions_count": len(position_rows),
            "as_of": now.isoformat(),
            "source": "Moomoo simulated account funds, positions, and order history",
            "starting_assets": STARTING_ASSETS,
            "long_market_value": long_mv,
        },
        "performance": {
            "day_pnl": day_pnl,
            "day_pnl_percent": round(day_pnl / STARTING_ASSETS * 100, 3),
            "open_positions": len(position_rows),
            "orders_today": orders_today,
            "closed_trades": 0,
        },
        "market": {
            "state": state,
            "is_open": is_open,
            "session": "US regular session",
            "as_of": now.isoformat(),
            "quote_symbol": "US.AAPL",
            "traded_seconds": float(market.get("traded_seconds") or 0),
            "total_seconds": float(market.get("total_seconds") or 0),
            "calendar": {
                "market": "US",
                "timezone": "America/New_York",
                "open": "09:30",
                "days": {
                    day["time"]: {"session": day["trade_date_type"], "trade_seconds": day["trade_second"]}
                    for day in calendar
                },
            },
        },
        "positions": position_rows,
        "candidates": candidates,
        "orders": order_rows,
        "activity": activity,
        "latest_run": latest_run,
        "agents": static["agents"],
        "deployment": deployment,
        "risk_limits": static["risk_limits"],
    }

    journal_runs = [cycle_record(items) for items in ordered_cycles[:12]]
    journal_entries = [
        {
            "id": order["order_id"],
            "occurred_at": iso_from_us(order["update_time"]),
            "event": "fill" if int(order["status"]) == 4 else "order",
            "status": ORDER_STATUS.get(int(order["status"]), str(order["status"])),
            "symbol": order["symbol"],
            "side": "BUY" if int(order["side"]) == 1 else "SELL",
            "order_type": str(order["order_type"]),
            "quantity": float(order["qty"]),
            "price": float(order["avg_fill_price"]) if order.get("avg_fill_price") else float(order["price"]),
            "notional": round(float(order["cum_qty"]) * float(order["avg_fill_price"]), 2) if order.get("avg_fill_price") else 0,
            "pnl": None,
            "run_id": cycle_id_from_us(order["create_time"]),
            "details": f"Moomoo order {order['order_id']}"
            + (f" · {float(order['cum_qty']):g} filled at ${float(order['avg_fill_price']):,.2f}" if order.get("avg_fill_price") else ""),
            "source": "Moomoo simulated order history",
        }
        for order in reversed(orders)
    ]
    journal = {
        "as_of": now.isoformat(),
        "account": {
            "id": ACCOUNT,
            "market_id": 100,
            "mode": "Paper Trading",
            "currency": "USD",
            "cash": cash,
            "total_assets": total_assets,
            "starting_assets": STARTING_ASSETS,
            "buying_power": buying_power,
        },
        "summary": {
            "rejected_intents": None,
            "orders": orders_today,
            "fills": len(filled_orders),
            "day_pnl": day_pnl,
            "realized_pnl": None,
            "unrealized_pnl": unrealized,
        },
        "runs": journal_runs,
        "entries": journal_entries,
        "positions": position_rows,
        "linkage_note": "Cycles are reconstructed from Moomoo paper order timestamps; agent sessions are not returned with orders.",
    }

    for folder in (DATA, DIST_DATA):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "snapshot.json").write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (folder / "execution-journal.json").write_text(json.dumps(journal, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        f"Collected {len(position_rows)} positions, {orders_today} orders today, "
        f"{len(filled_orders)} fills, market {state} at {now.strftime('%H:%M:%SZ')}",
        flush=True,
    )


if __name__ == "__main__":
    main()
