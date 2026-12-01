"""Tests for order-intent validation, serialization, and quote contracts."""

import json

import pytest

from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.types import Quote, compute_universe_digest


def make_intent(order_type: OrderType, **overrides: object) -> OrderIntent:
    params: dict[str, object] = {
        "symbol": "AAPL",
        "side": Side.BUY,
        "quantity": 10,
        "order_type": order_type,
    }
    params.update(overrides)
    return OrderIntent(**params)  # type: ignore[arg-type]


def make_quote(price: float = 100.0, spread_bps: float = 3.0) -> Quote:
    return Quote(
        symbol="AAPL",
        security_type="STOCK",
        is_us_regular_session=True,
        suspended=False,
        price=price,
        one_day_dollar_turnover=1e9,
        spread_bps=spread_bps,
        quote_age_seconds=5.0,
    )


def test_valid_market_intent() -> None:
    intent = make_intent(OrderType.MARKET)
    assert intent.limit_price is None
    assert intent.paper_only is True


def test_valid_limit_intent() -> None:
    intent = make_intent(OrderType.LIMIT, limit_price=101.5)
    assert intent.limit_price == 101.5


@pytest.mark.parametrize(
    "overrides",
    [
        {"quantity": 0},
        {"quantity": -5},
        {"symbol": ""},
        {"symbol": "aapl"},
        {"paper_only": False},
    ],
)
def test_invalid_intent_fields_raise(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        make_intent(OrderType.MARKET, **overrides)


def test_limit_requires_price() -> None:
    with pytest.raises(ValueError):
        make_intent(OrderType.LIMIT, limit_price=None)


def test_limit_rejects_non_positive_price() -> None:
    with pytest.raises(ValueError):
        make_intent(OrderType.LIMIT, limit_price=0.0)


def test_market_rejects_limit_price() -> None:
    with pytest.raises(ValueError):
        make_intent(OrderType.MARKET, limit_price=100.0)


def test_to_dict_json_round_trip() -> None:
    intent = make_intent(
        OrderType.LIMIT,
        limit_price=101.5,
        reason="momentum",
        strategy_id="s1",
        universe_digest="abc",
    )
    as_dict = intent.to_dict()
    assert as_dict["side"] == "BUY"
    assert as_dict["order_type"] == "LIMIT"
    assert json.loads(json.dumps(as_dict)) == as_dict


def test_metrics_default_empty_and_serialized() -> None:
    intent = make_intent(OrderType.MARKET)
    assert intent.metrics == {}
    assert intent.to_dict()["metrics"] == {}


def test_metrics_round_trip() -> None:
    intent = make_intent(
        OrderType.LIMIT,
        limit_price=101.5,
        metrics={"trigger": "stop_loss", "pnl_pct": -5.0, "note": None},
    )
    as_dict = intent.to_dict()
    assert as_dict["metrics"] == {"trigger": "stop_loss", "pnl_pct": -5.0, "note": None}
    assert json.loads(json.dumps(as_dict))["metrics"] == as_dict["metrics"]


@pytest.mark.parametrize(
    "metrics",
    [["not", "a", "dict"], {1: "bad key"}, {"bad value": object()}, {"bad bool": True}],
)
def test_invalid_metrics_raise(metrics: object) -> None:
    with pytest.raises(ValueError):
        make_intent(OrderType.MARKET, metrics=metrics)  # type: ignore[arg-type]


def test_quote_valid() -> None:
    quote = make_quote()
    assert quote.symbol == "AAPL"


@pytest.mark.parametrize("bad_price", [float("nan"), float("inf"), float("-inf")])
def test_quote_rejects_non_finite_price(bad_price: float) -> None:
    with pytest.raises(ValueError):
        make_quote(price=bad_price)


@pytest.mark.parametrize("bad_sma20", [float("nan"), float("inf"), 0.0, -1.0])
def test_quote_rejects_invalid_sma20(bad_sma20: float) -> None:
    with pytest.raises(ValueError):
        Quote(
            symbol="AAPL",
            security_type="STOCK",
            is_us_regular_session=True,
            suspended=False,
            price=100.0,
            one_day_dollar_turnover=1e9,
            spread_bps=3.0,
            quote_age_seconds=5.0,
            sma20=bad_sma20,
        )


def test_quote_rejects_lowercase_symbol() -> None:
    with pytest.raises(ValueError):
        Quote(
            symbol="aapl",
            security_type="STOCK",
            is_us_regular_session=True,
            suspended=False,
            price=100.0,
            one_day_dollar_turnover=1e9,
            spread_bps=3.0,
            quote_age_seconds=5.0,
        )


def test_digest_is_deterministic_and_order_sensitive() -> None:
    a = make_quote()
    b = Quote(
        symbol="MSFT",
        security_type="STOCK",
        is_us_regular_session=True,
        suspended=False,
        price=300.0,
        one_day_dollar_turnover=2e9,
        spread_bps=2.0,
        quote_age_seconds=4.0,
    )
    digest_ab = compute_universe_digest((a, b))
    assert digest_ab == compute_universe_digest((a, b))
    assert len(digest_ab) == 64
    assert digest_ab != compute_universe_digest((b, a))
