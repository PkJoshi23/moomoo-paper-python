"""Deterministic stop-loss and take-profit exit intents.

Given held positions and fresh quotes this module returns SELL-limit
:class:`~moomoo_pilot.models.OrderIntent` objects, worst loss first. Like the
entry strategy it is pure data: it reads no clock, network, or broker, and the
returned intents are never executed by this package.

Exit eligibility mirrors the entry selector with the wider exit spread
tolerance: US regular session, not suspended, quote no older than
``EXIT_MAX_QUOTE_AGE_SECONDS``, spread at most ``EXIT_MAX_SPREAD_BPS``. A stale
or missing quote skips the position; the trigger re-fires on the next run.

A position is sold in full when its last-price P&L crosses either threshold
(boundaries inclusive): ``pnl <= -EXIT_STOP_LOSS_PCT`` or
``pnl >= EXIT_TAKE_PROFIT_PCT``. The limit price is anchored at the bid (or the
last price when no bid is supplied), never above last, and floored at
``last * (1 - EXIT_MAX_SLIPPAGE_PCT/100)``. Stop-losses are ranked by loss
severity; take-profits by gain size; only the leading ``max_intents`` are kept.
"""

from __future__ import annotations

from collections.abc import Sequence

from moomoo_pilot import config
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.types import Position, Quote

__all__ = ["STRATEGY_ID", "evaluate_exits"]

STRATEGY_ID = "exit_stop_take_v1"


def _quote_is_usable(quote: Quote) -> bool:
    return (
        quote.is_us_regular_session is True
        and quote.suspended is False
        and quote.spread_bps <= config.EXIT_MAX_SPREAD_BPS
        and quote.quote_age_seconds >= 0.0
        and quote.quote_age_seconds <= config.EXIT_MAX_QUOTE_AGE_SECONDS
    )


def _limit_price(quote: Quote, max_slippage_pct: float) -> float:
    anchor = quote.bid if quote.bid is not None else quote.price
    floor = quote.price * (1.0 - max_slippage_pct / 100.0)
    return round(max(min(anchor, quote.price), floor), 2)


def evaluate_exits(
    positions: Sequence[Position],
    quotes: Sequence[Quote],
    *,
    stop_loss_pct: float = config.EXIT_STOP_LOSS_PCT,
    take_profit_pct: float = config.EXIT_TAKE_PROFIT_PCT,
    max_slippage_pct: float = config.EXIT_MAX_SLIPPAGE_PCT,
    max_intents: int = config.MAX_SELL_ORDERS_PER_RUN,
    strategy_id: str = STRATEGY_ID,
) -> list[OrderIntent]:
    """Return full-quantity SELL-limit intents for triggered positions.

    Args:
        positions: Held positions with quantity, average cost, and last price.
        quotes: Normalized quotes for the held symbols (extra symbols ignored).
        stop_loss_pct: Loss trigger in percent, boundary inclusive.
        take_profit_pct: Gain trigger in percent, boundary inclusive.
        max_slippage_pct: Maximum distance below last for the sell limit.
        max_intents: Upper bound on sell intents returned.
        strategy_id: Tag recorded on every intent.

    Returns:
        Ordered intents: stop-losses by loss severity, then take-profits by gain
        size, truncated to ``max_intents``. Empty input yields ``[]``.
    """
    by_symbol = {quote.symbol: quote for quote in quotes}
    stops: list[tuple[float, OrderIntent]] = []
    takes: list[tuple[float, OrderIntent]] = []

    for position in positions:
        quote = by_symbol.get(position.symbol)
        if quote is None or not _quote_is_usable(quote):
            continue
        pnl_pct = (quote.price - position.average_cost) / position.average_cost * 100.0
        if pnl_pct <= -stop_loss_pct:
            bucket = stops
            trigger = "stop_loss"
            reason = f"stop_loss pnl={pnl_pct:.2f}%"
        elif pnl_pct >= take_profit_pct:
            bucket = takes
            trigger = "take_profit"
            reason = f"take_profit pnl={pnl_pct:.2f}%"
        else:
            continue
        limit = _limit_price(quote, max_slippage_pct)
        bucket.append(
            (
                pnl_pct,
                OrderIntent(
                    symbol=position.symbol,
                    side=Side.SELL,
                    quantity=position.quantity,
                    order_type=OrderType.LIMIT,
                    limit_price=limit,
                    reason=reason,
                    strategy_id=strategy_id,
                    metrics={
                        "trigger": trigger,
                        "pnl_pct": round(pnl_pct, 4),
                        "average_cost": position.average_cost,
                        "last_price": quote.price,
                        "anchor": "bid" if quote.bid is not None else "last",
                        "distance_below_last_pct": round(
                            (quote.price - limit) / quote.price * 100.0, 4
                        ),
                    },
                ),
            )
        )

    stops.sort(key=lambda pair: (pair[0], pair[1].symbol))
    takes.sort(key=lambda pair: (-pair[0], pair[1].symbol))
    ranked = [intent for _, intent in stops] + [intent for _, intent in takes]
    return ranked[:max_intents]
