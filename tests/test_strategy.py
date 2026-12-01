"""Tests for the deterministic, intent-only strategy."""

from __future__ import annotations

import pytest

from moomoo_pilot.broker import ExecutionBlocked, NonExecutingPaperBroker
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.strategy import evaluate
from moomoo_pilot.types import Quote, SelectionResult

DIGEST = "a" * 64


def make_quote(symbol: str, price: float, turnover: float = 1e9) -> Quote:
    return Quote(
        symbol=symbol,
        security_type="STOCK",
        is_us_regular_session=True,
        suspended=False,
        price=price,
        one_day_dollar_turnover=turnover,
        spread_bps=2.0,
        quote_age_seconds=5.0,
    )


def make_selection(quotes: list[Quote], digest: str = DIGEST) -> SelectionResult:
    return SelectionResult(shortlist=tuple(quotes), candidates=tuple(quotes), digest=digest)


def test_empty_candidates_yields_no_intents() -> None:
    assert evaluate(SelectionResult(shortlist=(), candidates=(), digest="")) == []


def test_sizing_limit_price_and_metadata() -> None:
    selection = make_selection([make_quote("NVDA", 120.5)])
    (intent,) = evaluate(selection)

    assert isinstance(intent, OrderIntent)
    # int(1000 // 120.5) == int(8.298...) == 8, within [1, 100].
    assert intent.quantity == 8
    assert intent.limit_price == 120.5
    assert intent.side is Side.BUY
    assert intent.order_type is OrderType.LIMIT
    assert intent.universe_digest == DIGEST
    assert intent.strategy_id == "turnover_top_v1"
    assert intent.paper_only is True
    assert intent.reason.startswith("rank 1 turnover=")
    assert intent.metrics == {
        "turnover_rank": 1,
        "one_day_dollar_turnover": 1e9,
        "spread_bps": 2.0,
        "quote_age_seconds": 5.0,
        "price": 120.5,
        "notional_usd": 1000.0,
    }


def test_quantity_clamps_high_for_cheap_price() -> None:
    (intent,) = evaluate(make_selection([make_quote("F", 10.0)]))
    assert intent.quantity == 100  # 1000 // 10 == 100, capped at 100


def test_quantity_floors_at_one_for_expensive_price() -> None:
    (intent,) = evaluate(make_selection([make_quote("BRKA", 5000.0)]))
    assert intent.quantity == 1  # 1000 // 5000 == 0 -> max(1, 0)


def test_sizing_respects_notional_parameter() -> None:
    (intent,) = evaluate(make_selection([make_quote("X", 10.0)]), notional_usd=350.0)
    assert intent.quantity == 35


def test_max_intents_caps_and_preserves_selector_order() -> None:
    quotes = [make_quote("AAA", 10.0), make_quote("BBB", 20.0), make_quote("CCC", 30.0)]
    intents = evaluate(make_selection(quotes), max_intents=2)
    assert [intent.symbol for intent in intents] == ["AAA", "BBB"]


def test_default_max_intents_is_three() -> None:
    quotes = [make_quote(sym, 10.0) for sym in ("AAA", "BBB", "CCC", "DDD", "EEE")]
    intents = evaluate(make_selection(quotes))
    assert [intent.symbol for intent in intents] == ["AAA", "BBB", "CCC"]


def test_evaluation_is_deterministic() -> None:
    selection = make_selection([make_quote("AAA", 50.0), make_quote("BBB", 25.0)])
    first = [intent.to_dict() for intent in evaluate(selection)]
    second = [intent.to_dict() for intent in evaluate(selection)]
    assert first == second


def test_custom_strategy_id_propagates() -> None:
    (intent,) = evaluate(make_selection([make_quote("AAA", 10.0)]), strategy_id="custom_v9")
    assert intent.strategy_id == "custom_v9"


def test_intents_are_never_executable() -> None:
    broker = NonExecutingPaperBroker()
    for intent in evaluate(make_selection([make_quote("AAA", 10.0), make_quote("BBB", 20.0)])):
        # Dry run only inspects; placing the same intent must raise.
        assert broker.dry_run(intent) == intent.to_dict()
        with pytest.raises(ExecutionBlocked):
            broker.place_order(intent)
