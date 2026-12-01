"""Tests for deterministic paper-order risk checks."""

from pathlib import Path

import pytest

from moomoo_pilot import config
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.risk import (
    AccountSnapshot,
    append_journal,
    evaluate_order,
    idempotency_key,
)
from moomoo_pilot.types import Position

TEN_SYMBOLS = (
    "MSFT",
    "NVDA",
    "AAPL",
    "GOOGL",
    "AMZN",
    "META",
    "TSLA",
    "AVGO",
    "NFLX",
    "JPM",
)


def make_intent(**overrides: object) -> OrderIntent:
    values: dict[str, object] = {
        "symbol": "AAPL",
        "side": Side.BUY,
        "quantity": 5,
        "order_type": OrderType.LIMIT,
        "limit_price": 200.0,
        "strategy_id": "turnover_top_v1",
        "paper_only": True,
    }
    values.update(overrides)
    return OrderIntent(**values)  # type: ignore[arg-type]


def make_position(**overrides: object) -> Position:
    values: dict[str, object] = {
        "symbol": "AAPL",
        "quantity": 5,
        "average_cost": 200.0,
        "last_price": 200.0,
    }
    values.update(overrides)
    return Position(**values)  # type: ignore[arg-type]


def make_account(**overrides: object) -> AccountSnapshot:
    values: dict[str, object] = {
        "account_id": config.PAPER_ACCOUNT_ID,
        "market_id": config.PAPER_MARKET_ID,
        "total_assets": 1_000_000.0,
        "positions": (),
    }
    values.update(overrides)
    return AccountSnapshot(**values)  # type: ignore[arg-type]


def test_valid_order_is_approved() -> None:
    assert evaluate_order(make_intent(), make_account()).allowed is True


def test_account_and_market_mismatch_are_rejected() -> None:
    assert evaluate_order(make_intent(), make_account(account_id="other")).allowed is False
    assert evaluate_order(make_intent(), make_account(market_id=1)).allowed is False


def test_non_paper_order_is_rejected() -> None:
    with pytest.raises(ValueError, match="live trading is prohibited"):
        make_intent(paper_only=False)


def test_market_orders_are_rejected() -> None:
    assert (
        evaluate_order(
            make_intent(order_type=OrderType.MARKET, limit_price=None),
            make_account(),
        ).allowed
        is False
    )


def test_notional_cap_is_enforced() -> None:
    intent = make_intent(quantity=6, limit_price=200.0)
    assert evaluate_order(intent, make_account()).allowed is False


def test_asset_and_position_limits_are_enforced() -> None:
    assert (
        evaluate_order(make_intent(), make_account(total_assets=999_499.0)).allowed is False
    )
    account = make_account(positions=tuple(make_position(symbol=s) for s in TEN_SYMBOLS))
    assert evaluate_order(make_intent(symbol="AMD"), account).allowed is False


def test_held_and_submitted_symbols_are_rejected() -> None:
    held = make_account(positions=(make_position(symbol="AAPL"),))
    assert evaluate_order(make_intent(), held).allowed is False
    assert evaluate_order(make_intent(), make_account(), ("AAPL",)).allowed is False


def test_per_run_order_limit_is_enforced() -> None:
    assert evaluate_order(make_intent(), make_account(), orders_this_run=3).allowed is False
    sell = make_intent(side=Side.SELL, quantity=5, limit_price=200.0)
    held = make_account(positions=(make_position(),))
    assert evaluate_order(sell, held, orders_this_run=3).allowed is False


def test_buy_is_blocked_after_same_day_sell() -> None:
    assert evaluate_order(make_intent(), make_account(), sold_today=("AAPL",)).allowed is False


def test_valid_sell_is_approved() -> None:
    sell = make_intent(side=Side.SELL, quantity=5, limit_price=199.5)
    account = make_account(positions=(make_position(last_price=200.0),))
    assert evaluate_order(sell, account).allowed is True


def test_sell_requires_held_symbol() -> None:
    sell = make_intent(side=Side.SELL, quantity=5, limit_price=200.0)
    assert evaluate_order(sell, make_account()).allowed is False


def test_sell_quantity_must_equal_held_quantity() -> None:
    sell = make_intent(side=Side.SELL, quantity=4, limit_price=200.0)
    account = make_account(positions=(make_position(quantity=5, last_price=200.0),))
    assert evaluate_order(sell, account).allowed is False


def test_sell_limit_band_is_enforced() -> None:
    account = make_account(positions=(make_position(last_price=200.0),))

    def allowed(limit: float) -> bool:
        sell = make_intent(side=Side.SELL, quantity=5, limit_price=limit)
        return evaluate_order(sell, account).allowed

    assert allowed(200.0) is True  # at last
    assert allowed(200.01) is False  # above last is not marketable
    assert allowed(196.0) is True  # exactly 2% below last
    assert allowed(195.9) is False  # beyond the slippage floor


def test_sell_skips_asset_floor_and_position_cap() -> None:
    positions = tuple(make_position(symbol=s) for s in TEN_SYMBOLS)
    account = make_account(total_assets=1.0, positions=positions)
    sell = make_intent(side=Side.SELL, quantity=5, limit_price=200.0)
    assert evaluate_order(sell, account).allowed is True


def test_sell_already_submitted_today_is_rejected() -> None:
    account = make_account(positions=(make_position(),))
    sell = make_intent(side=Side.SELL, quantity=5, limit_price=200.0)
    assert evaluate_order(sell, account, sold_today=("AAPL",)).allowed is False


def test_duplicate_position_symbols_are_rejected() -> None:
    with pytest.raises(ValueError, match="unique"):
        make_account(positions=(make_position(), make_position()))


def test_idempotency_key_is_stable_and_symbol_sensitive() -> None:
    first = idempotency_key("2026-11-30", "5829703", "turnover_top_v1", "AAPL", Side.BUY)
    second = idempotency_key("2026-11-30", "5829703", "turnover_top_v1", "AAPL", Side.BUY)
    other = idempotency_key("2026-11-30", "5829703", "turnover_top_v1", "MSFT", Side.BUY)
    sell = idempotency_key("2026-11-30", "5829703", "turnover_top_v1", "AAPL", Side.SELL)
    assert first == second
    assert first != other
    assert first != sell


def test_journal_appends_json_lines(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    append_journal(path, "intended", symbol="AAPL")
    append_journal(path, "submitted", symbol="AAPL", order_id="123")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert '"event":"intended"' in lines[0]
    assert '"order_id":"123"' in lines[1]


@pytest.mark.parametrize("total_assets", [float("nan"), float("inf"), -1.0])
def test_invalid_account_assets_are_rejected(total_assets: float) -> None:
    with pytest.raises(ValueError):
        make_account(total_assets=total_assets)
