"""Typed order intents for the paper-trading pilot.

An :class:`OrderIntent` describes a *desired* order only. It is never sent to a
broker by this package: there is no execution path in the pilot and the broker
in :mod:`moomoo_pilot.broker` refuses to execute intents.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum


class Side(Enum):
    """Order side."""

    BUY = "BUY"
    SELL = "SELL"


class OrderType(Enum):
    """Order type."""

    MARKET = "MARKET"
    LIMIT = "LIMIT"


@dataclass(frozen=True)
class OrderIntent:
    """A validated, non-executable order intent.

    This is an *intent* only and is never sent to a broker by this package.
    Constructing one performs validation; attempting to execute it is
    impossible (see :mod:`moomoo_pilot.broker`).
    """

    symbol: str
    side: Side
    quantity: int
    order_type: OrderType
    limit_price: float | None = None
    reason: str = ""
    strategy_id: str = ""
    universe_digest: str = ""
    paper_only: bool = True
    metrics: dict[str, float | str | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.symbol or not self.symbol.isupper():
            raise ValueError("symbol must be non-empty and uppercase")
        if not isinstance(self.quantity, int) or isinstance(self.quantity, bool):
            raise ValueError("quantity must be an int")
        if self.quantity <= 0:
            raise ValueError("quantity must be > 0")
        if self.paper_only is not True:
            raise ValueError("paper_only must be True; live trading is prohibited")
        if not isinstance(self.metrics, dict) or any(
            not isinstance(key, str)
            or isinstance(value, bool)
            or (value is not None and not isinstance(value, (int, float, str)))
            for key, value in self.metrics.items()
        ):
            raise ValueError("metrics must map string keys to number, string, or null values")
        if self.order_type is OrderType.LIMIT:
            if self.limit_price is None:
                raise ValueError("LIMIT orders require a limit_price")
            if not math.isfinite(self.limit_price) or self.limit_price <= 0:
                raise ValueError("limit_price must be finite and > 0")
        elif self.order_type is OrderType.MARKET and self.limit_price is not None:
            raise ValueError("MARKET orders must not carry a limit_price")

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable mapping with enum values as strings."""
        return {
            "symbol": self.symbol,
            "side": self.side.value,
            "quantity": self.quantity,
            "order_type": self.order_type.value,
            "limit_price": self.limit_price,
            "reason": self.reason,
            "strategy_id": self.strategy_id,
            "universe_digest": self.universe_digest,
            "paper_only": self.paper_only,
            "metrics": dict(self.metrics),
        }
