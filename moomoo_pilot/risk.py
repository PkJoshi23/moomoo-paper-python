"""Deterministic paper-order risk checks and execution journal helpers.

Buys and sells share the account/market/LIMIT guards. Buys add the entry-side
limits (notional cap, asset floor, position cap, duplicate-symbol rules) and the
same-day no-rebuy rule after an exit. Sells enforce exact position quantity and
a limit band around the position's last price; they deliberately skip the asset
floor and position cap because those gate new risk, not de-risking trades. The
position cap also counts ``pending_buys``, because a batch that decides several
intents against one snapshot cannot see the positions it just created.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

from moomoo_pilot import config
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.types import Position


@dataclass(frozen=True)
class AccountSnapshot:
    account_id: str
    market_id: int
    total_assets: float
    positions: tuple[Position, ...] = ()

    def __post_init__(self) -> None:
        if not self.account_id:
            raise ValueError("account_id must be non-empty")
        if not math.isfinite(self.total_assets) or self.total_assets < 0:
            raise ValueError("total_assets must be finite and >= 0")
        symbols = [position.symbol for position in self.positions]
        if len(set(symbols)) != len(symbols):
            raise ValueError("position symbols must be unique")

    @property
    def position_symbols(self) -> tuple[str, ...]:
        return tuple(position.symbol for position in self.positions)


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: str


def idempotency_key(
    trade_date: str,
    account_id: str,
    strategy_id: str,
    symbol: str,
    side: Side,
) -> str:
    payload = "|".join((trade_date, account_id, strategy_id, symbol, side.value))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def evaluate_order(
    intent: OrderIntent,
    account: AccountSnapshot,
    submitted_symbols: tuple[str, ...] = (),
    sold_today: tuple[str, ...] = (),
    orders_this_run: int = 0,
    pending_buys: int = 0,
) -> RiskDecision:
    if intent.paper_only is not True:
        return RiskDecision(False, "paper_only must be True")
    if account.account_id != config.PAPER_ACCOUNT_ID:
        return RiskDecision(False, "account mismatch")
    if account.market_id != config.PAPER_MARKET_ID:
        return RiskDecision(False, "market mismatch")
    if intent.order_type is not OrderType.LIMIT or intent.limit_price is None:
        return RiskDecision(False, "only LIMIT orders are allowed")
    if orders_this_run >= config.MAX_TOTAL_ORDERS_PER_RUN:
        return RiskDecision(False, "per-run order limit reached")
    if intent.side is Side.SELL:
        return _evaluate_sell(intent, account, sold_today)
    if intent.side is not Side.BUY:
        return RiskDecision(False, "unsupported order side")

    notional = intent.quantity * intent.limit_price
    if notional > config.MAX_ORDER_NOTIONAL_USD:
        return RiskDecision(False, "order notional exceeds 1000 USD")
    if account.total_assets < config.MIN_TOTAL_ASSETS_USD:
        return RiskDecision(False, "total assets below 999500 USD")
    if len(account.positions) + pending_buys >= config.MAX_CONCURRENT_POSITIONS:
        return RiskDecision(False, "maximum concurrent positions reached")
    if intent.symbol in account.position_symbols:
        return RiskDecision(False, "symbol already held")
    if intent.symbol in submitted_symbols:
        return RiskDecision(False, "symbol already submitted")
    if config.NO_REBUY_AFTER_SELL_SAME_DAY and intent.symbol in sold_today:
        return RiskDecision(False, "symbol sold today; no same-day rebuy")
    return RiskDecision(True, "approved")


def _evaluate_sell(
    intent: OrderIntent,
    account: AccountSnapshot,
    sold_today: tuple[str, ...],
) -> RiskDecision:
    if intent.symbol in sold_today:
        return RiskDecision(False, "sell already submitted today")
    position = next(
        (held for held in account.positions if held.symbol == intent.symbol),
        None,
    )
    if position is None:
        return RiskDecision(False, "symbol not held; short selling is not allowed")
    if intent.quantity != position.quantity:
        return RiskDecision(False, "sell quantity must equal held quantity")
    last = position.last_price
    floor = last * (1.0 - config.EXIT_MAX_SLIPPAGE_PCT / 100.0)
    if intent.limit_price is None or intent.limit_price > last or intent.limit_price < floor:
        return RiskDecision(False, "sell limit outside allowed band")
    return RiskDecision(True, "approved")


def append_journal(path: Path, event: str, **fields: object) -> None:
    payload = {"event": event, **fields}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
