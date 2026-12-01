"""Deterministic universe selector v1.

This module is a *pure* function: it never reads the clock, randomness, the
network, or a moomoo MCP endpoint. Given the same :class:`Quote` inputs it
always returns the same :class:`SelectionResult`.

Eligibility (every predicate must hold; filters are never relaxed):

* ``is_us_regular_session is True`` (US regular session only)
* ``security_type == config.ALLOWED_SECURITY_TYPE`` (``"STOCK"``)
* ``suspended is False``
* ``price >= config.UNIVERSE_MIN_PRICE_USD`` (5.0, boundary inclusive)
* ``spread_bps <= config.UNIVERSE_MAX_SPREAD_BPS`` (10.0, boundary inclusive)
* ``0.0 <= quote_age_seconds <= config.UNIVERSE_MAX_QUOTE_AGE_SECONDS``
  (30.0, boundary inclusive). A negative age denotes a quote stamped *after*
  the as-of instant (a future timestamp) and is rejected.

Ordering is turnover descending with a symbol-ascending tie-break, applied with
a single ``sorted(key=(-turnover, symbol))`` so ties are stable and
deterministic. The shortlist is the leading ``UNIVERSE_TOP_N_TURNOVER`` (25)
eligible quotes.

A momentum gate then filters the shortlist: a quote survives only when
``sma20`` is present and ``price >= sma20`` (boundary inclusive). A missing
``sma20`` rejects the quote — the gate fails closed. Candidates are the
leading ``UNIVERSE_MAX_CANDIDATES`` (10) of the gated shortlist; fewer are
returned when fewer survive, and the list is never padded.
"""

from __future__ import annotations

from collections.abc import Sequence

from moomoo_pilot import config
from moomoo_pilot.types import Quote, SelectionResult, compute_universe_digest

__all__ = ["UniverseSelectorV1"]


class UniverseSelectorV1:
    """Deterministic v1 selector over normalized local quotes."""

    def select(self, quotes: Sequence[Quote]) -> SelectionResult:
        """Reduce ``quotes`` to an ordered shortlist and candidate set."""
        eligible = [quote for quote in quotes if self._is_eligible(quote)]
        ranked = sorted(
            eligible,
            key=lambda quote: (-quote.one_day_dollar_turnover, quote.symbol),
        )
        shortlist = ranked[: config.UNIVERSE_TOP_N_TURNOVER]
        gated = [quote for quote in shortlist if self._passes_momentum_gate(quote)]
        candidates = gated[: config.UNIVERSE_MAX_CANDIDATES]
        return SelectionResult(
            shortlist=tuple(shortlist),
            candidates=tuple(candidates),
            digest=compute_universe_digest(candidates),
        )

    @staticmethod
    def _is_eligible(quote: Quote) -> bool:
        """Return True only when every v1 eligibility predicate holds."""
        return (
            quote.is_us_regular_session is True
            and quote.security_type == config.ALLOWED_SECURITY_TYPE
            and quote.suspended is False
            and quote.price >= config.UNIVERSE_MIN_PRICE_USD
            and quote.spread_bps <= config.UNIVERSE_MAX_SPREAD_BPS
            and quote.quote_age_seconds >= 0.0
            and quote.quote_age_seconds <= config.UNIVERSE_MAX_QUOTE_AGE_SECONDS
        )

    @staticmethod
    def _passes_momentum_gate(quote: Quote) -> bool:
        """Return True only when the quote trends above its 20-day SMA.

        A missing ``sma20`` fails closed: without trend data the quote is
        rejected, never promoted.
        """
        return quote.sma20 is not None and quote.price >= quote.sma20
