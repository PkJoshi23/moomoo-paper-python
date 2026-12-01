"""Deterministic, fixture-based, intent-only strategy.

Given a :class:`~moomoo_pilot.types.SelectionResult` this builds at most a few
BUY-limit :class:`~moomoo_pilot.models.OrderIntent` objects for the selected
candidates, in selector order. It never calls the selector, never invents
symbols, and never touches a broker: **the returned intents are data only and
are never executed** by this package.
"""

from __future__ import annotations

from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.types import SelectionResult

__all__ = ["STRATEGY_ID", "evaluate"]

STRATEGY_ID = "turnover_top_v1"


def _quantity(price: float, notional_usd: float) -> int:
    """Whole-share count for ``notional_usd`` at ``price``, clamped to [1, 100]."""
    return min(100, max(1, int(notional_usd // price)))


def evaluate(
    selection: SelectionResult,
    *,
    notional_usd: float = 1000.0,
    max_intents: int = 3,
    strategy_id: str = STRATEGY_ID,
) -> list[OrderIntent]:
    """Return deterministic, non-executable intents for the selected universe.

    Args:
        selection: Output of the universe selector. Only ``candidates`` (in
            selector order) and ``digest`` are read.
        notional_usd: Target notional per intent, used to size quantity.
        max_intents: Upper bound on the number of intents produced.
        strategy_id: Tag recorded on every intent.

    Returns:
        A list of :class:`OrderIntent` objects (possibly empty). An empty
        ``candidates`` tuple yields ``[]`` with no selector call and no invented
        symbols. These intents are never executed.
    """
    intents: list[OrderIntent] = []
    for index, quote in enumerate(selection.candidates[:max_intents]):
        intents.append(
            OrderIntent(
                symbol=quote.symbol,
                side=Side.BUY,
                quantity=_quantity(quote.price, notional_usd),
                order_type=OrderType.LIMIT,
                limit_price=round(quote.price, 2),
                reason=f"rank {index + 1} turnover={quote.one_day_dollar_turnover}",
                strategy_id=strategy_id,
                universe_digest=selection.digest,
                paper_only=True,
                metrics={
                    "turnover_rank": index + 1,
                    "one_day_dollar_turnover": quote.one_day_dollar_turnover,
                    "spread_bps": quote.spread_bps,
                    "quote_age_seconds": quote.quote_age_seconds,
                    "price": quote.price,
                    "notional_usd": notional_usd,
                },
            )
        )
    return intents
