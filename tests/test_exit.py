"""Tests for deterministic stop-loss and take-profit exit evaluation."""

from __future__ import annotations

from moomoo_pilot.exit import evaluate_exits
from moomoo_pilot.models import OrderType, Side
from moomoo_pilot.types import Position, Quote


def make_quote(symbol: str = "AAPL", price: float = 100.0, **overrides: object) -> Quote:
    values: dict[str, object] = {
        "symbol": symbol,
        "security_type": "STOCK",
        "is_us_regular_session": True,
        "suspended": False,
        "price": price,
        "one_day_dollar_turnover": 1e9,
        "spread_bps": 2.0,
        "quote_age_seconds": 5.0,
    }
    values.update(overrides)
    return Quote(**values)  # type: ignore[arg-type]


def make_position(
    symbol: str = "AAPL", average_cost: float = 100.0, **overrides: object
) -> Position:
    values: dict[str, object] = {
        "symbol": symbol,
        "quantity": 7,
        "average_cost": average_cost,
        "last_price": average_cost,
    }
    values.update(overrides)
    return Position(**values)  # type: ignore[arg-type]


def test_stop_loss_boundary_fires_with_full_quantity() -> None:
    (intent,) = evaluate_exits([make_position()], [make_quote(price=95.0)])
    assert intent.side is Side.SELL
    assert intent.order_type is OrderType.LIMIT
    assert intent.quantity == 7
    assert intent.limit_price == 95.0
    assert intent.reason.startswith("stop_loss pnl=-5.00%")
    assert intent.strategy_id == "exit_stop_take_v1"
    assert intent.paper_only is True
    assert intent.metrics == {
        "trigger": "stop_loss",
        "pnl_pct": -5.0,
        "average_cost": 100.0,
        "last_price": 95.0,
        "anchor": "last",
        "distance_below_last_pct": 0.0,
    }


def test_exit_metrics_anchor_at_bid() -> None:
    (intent,) = evaluate_exits([make_position()], [make_quote(price=95.0, bid=94.8)])
    assert intent.metrics["trigger"] == "stop_loss"
    assert intent.metrics["anchor"] == "bid"
    assert intent.metrics["distance_below_last_pct"] == round(0.2 / 95.0 * 100.0, 4)
    assert intent.metrics["average_cost"] == 100.0


def test_just_inside_stop_loss_does_not_fire() -> None:
    assert evaluate_exits([make_position()], [make_quote(price=95.01)]) == []


def test_take_profit_boundary_fires() -> None:
    (intent,) = evaluate_exits([make_position()], [make_quote(price=110.0)])
    assert intent.side is Side.SELL
    assert intent.reason.startswith("take_profit pnl=10.00%")


def test_just_below_take_profit_does_not_fire() -> None:
    assert evaluate_exits([make_position()], [make_quote(price=109.99)]) == []


def test_missing_stale_suspended_or_wide_quote_skips() -> None:
    position = make_position()
    assert evaluate_exits([position], []) == []
    assert evaluate_exits([position], [make_quote(price=90.0, quote_age_seconds=31.0)]) == []
    assert evaluate_exits([position], [make_quote(price=90.0, suspended=True)]) == []
    assert evaluate_exits([position], [make_quote(price=90.0, spread_bps=51.0)]) == []
    assert (
        evaluate_exits([position], [make_quote(price=90.0, is_us_regular_session=False)]) == []
    )


def test_limit_price_anchors_at_bid() -> None:
    (intent,) = evaluate_exits([make_position()], [make_quote(price=95.0, bid=94.8)])
    assert intent.limit_price == 94.8


def test_limit_price_is_floored_by_slippage_band() -> None:
    (intent,) = evaluate_exits([make_position()], [make_quote(price=95.0, bid=90.0)])
    assert intent.limit_price == 93.1  # 95.0 * 0.98


def test_limit_price_falls_back_to_last_without_bid() -> None:
    (intent,) = evaluate_exits([make_position()], [make_quote(price=95.0)])
    assert intent.limit_price == 95.0


def test_stops_precede_takes_and_rank_by_severity() -> None:
    positions = [
        make_position("AAPL", average_cost=100.0),
        make_position("MSFT", average_cost=100.0),
        make_position("NVDA", average_cost=100.0),
        make_position("TSLA", average_cost=100.0),
    ]
    quotes = [
        make_quote("AAPL", 94.0),  # -6%
        make_quote("MSFT", 90.0),  # -10%
        make_quote("NVDA", 120.0),  # +20%
        make_quote("TSLA", 115.0),  # +15%
    ]
    intents = evaluate_exits(positions, quotes, max_intents=3)
    assert [intent.symbol for intent in intents] == ["MSFT", "AAPL", "NVDA"]


def test_output_is_deterministic() -> None:
    positions = [make_position("AAPL"), make_position("MSFT")]
    quotes = [make_quote("AAPL", 90.0), make_quote("MSFT", 90.0)]
    first = [intent.to_dict() for intent in evaluate_exits(positions, quotes)]
    second = [intent.to_dict() for intent in evaluate_exits(positions, quotes)]
    assert first == second
