"""Paper-only pilot pipeline: selector first, then strategy, then JSON data.

``run_pilot`` is deterministic: the same fixture always yields a byte-identical
``json.dumps(..., sort_keys=True)`` payload (no timestamps, ids, or randomness).

Order of operations is fixed and load-bearing: the fail-closed paper guard runs,
the fixture is loaded, the **universe selector runs first**, and the strategy is
only evaluated when the selector returned at least one candidate. No order is
ever placed; intents are returned as plain data.
"""

from __future__ import annotations

from moomoo_pilot import config
from moomoo_pilot.fixtures import load_quotes
from moomoo_pilot.strategy import evaluate
from moomoo_pilot.types import UniverseSelector
from moomoo_pilot.universe import UniverseSelectorV1

__all__ = ["NO_CANDIDATES_REASON", "run_pilot"]

NO_CANDIDATES_REASON = "universe selector returned no candidates"


def run_pilot(
    fixture_name: str = "main",
    *,
    selector: UniverseSelector | None = None,
) -> dict[str, object]:
    """Run the selector then (only if non-empty) the strategy over a fixture.

    Args:
        fixture_name: Fixture stem, e.g. ``"main"`` or ``"empty"``.
        selector: Optional selector override (defaults to
            :class:`~moomoo_pilot.universe.UniverseSelectorV1`). Injection exists
            so tests can observe that selection precedes strategy evaluation.

    Returns:
        A JSON-serializable dict with ``paper_only``, ``fixture``,
        ``selected_universe``, ``intents``, ``no_trade`` and ``no_trade_reason``.
    """
    config.assert_paper_only()

    quotes = load_quotes(fixture_name)

    # The selector MUST run before any strategy evaluation.
    selector_impl: UniverseSelector = selector if selector is not None else UniverseSelectorV1()
    selection = selector_impl.select(quotes)

    selected_universe: dict[str, object] = {
        "digest": selection.digest,
        "shortlist_size": len(selection.shortlist),
        "candidate_count": len(selection.candidates),
        "candidates": [quote.symbol for quote in selection.candidates],
    }

    no_trade_reason: str | None
    intents_dicts: list[dict[str, object]]
    if selection.candidates:
        intents = evaluate(selection)
        intents_dicts = [intent.to_dict() for intent in intents]
        no_trade = False
        no_trade_reason = None
    else:
        intents_dicts = []
        no_trade = True
        no_trade_reason = NO_CANDIDATES_REASON

    return {
        "paper_only": True,
        "fixture": fixture_name,
        "selected_universe": selected_universe,
        "intents": intents_dicts,
        "no_trade": no_trade,
        "no_trade_reason": no_trade_reason,
    }
