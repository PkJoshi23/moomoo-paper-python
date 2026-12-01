"""Universe data contracts and digest helper (no selection algorithm).

This module defines the shared shapes the universe selector produces and the
deterministic digest used to fingerprint a candidate set. Candidate *selection*
is intentionally not implemented here; it belongs to the strategy engineer.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


def _require_finite(name: str, value: object) -> None:
    """Raise ValueError unless ``value`` is a finite, non-boolean number."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")


@dataclass(frozen=True)
class Quote:
    """A point-in-time market quote used as selector input."""

    symbol: str
    security_type: str
    is_us_regular_session: bool
    suspended: bool
    price: float
    one_day_dollar_turnover: float
    spread_bps: float
    quote_age_seconds: float
    bid: float | None = None
    sma20: float | None = None

    def __post_init__(self) -> None:
        if not self.symbol or not self.symbol.isupper():
            raise ValueError("symbol must be non-empty and uppercase")
        _require_finite("price", self.price)
        _require_finite("one_day_dollar_turnover", self.one_day_dollar_turnover)
        _require_finite("spread_bps", self.spread_bps)
        _require_finite("quote_age_seconds", self.quote_age_seconds)
        if self.bid is not None:
            _require_finite("bid", self.bid)
            if self.bid <= 0:
                raise ValueError("bid must be > 0")
        if self.sma20 is not None:
            _require_finite("sma20", self.sma20)
            if self.sma20 <= 0:
                raise ValueError("sma20 must be > 0")


@dataclass(frozen=True)
class Position:
    """A held paper-account position used by the exit evaluator and risk checks."""

    symbol: str
    quantity: int
    average_cost: float
    last_price: float

    def __post_init__(self) -> None:
        if not self.symbol or not self.symbol.isupper():
            raise ValueError("symbol must be non-empty and uppercase")
        if not isinstance(self.quantity, int) or isinstance(self.quantity, bool):
            raise ValueError("quantity must be an int")
        if self.quantity <= 0:
            raise ValueError("quantity must be > 0")
        _require_finite("average_cost", self.average_cost)
        if self.average_cost <= 0:
            raise ValueError("average_cost must be > 0")
        _require_finite("last_price", self.last_price)
        if self.last_price <= 0:
            raise ValueError("last_price must be > 0")


@dataclass(frozen=True)
class SelectionResult:
    """Output of a universe selector.

    ``shortlist`` is the ordered top-N (<= 25) quotes; ``candidates`` is the
    ordered prefix (<= 10) drawn from the shortlist; ``digest`` is the value
    produced by :func:`compute_universe_digest` over ``candidates``.
    """

    shortlist: tuple[Quote, ...]
    candidates: tuple[Quote, ...]
    digest: str


def compute_universe_digest(candidates: Sequence[Quote]) -> str:
    """Return a sha256 hex digest over a canonical JSON form of ``candidates``.

    Each candidate contributes a dict with exactly the keys ``symbol``,
    ``one_day_dollar_turnover``, ``price``, ``spread_bps``, and
    ``quote_age_seconds``. The serialized list preserves order; only the keys
    are sorted, so this is deterministic and pure.
    """
    payload = [
        {
            "symbol": quote.symbol,
            "one_day_dollar_turnover": quote.one_day_dollar_turnover,
            "price": quote.price,
            "spread_bps": quote.spread_bps,
            "quote_age_seconds": quote.quote_age_seconds,
        }
        for quote in candidates
    ]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class UniverseSelector(Protocol):
    """Contract for a universe selector; implemented by the strategy engineer."""

    def select(self, quotes: Sequence[Quote]) -> SelectionResult:
        """Reduce ``quotes`` to a :class:`SelectionResult`."""
        ...
