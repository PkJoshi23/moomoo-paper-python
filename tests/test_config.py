"""Tests for paper-mode configuration and the fail-closed guard."""

import pytest

from moomoo_pilot import config


def test_constants_have_exact_values() -> None:
    assert config.PAPER_TRADING_ONLY is True
    assert config.UNIVERSE_TOP_N_TURNOVER == 25
    assert config.UNIVERSE_MIN_PRICE_USD == 5.0
    assert config.UNIVERSE_MAX_SPREAD_BPS == 10.0
    assert config.UNIVERSE_MAX_QUOTE_AGE_SECONDS == 30.0
    assert config.UNIVERSE_MAX_CANDIDATES == 10
    assert config.ALLOWED_SECURITY_TYPE == "STOCK"
    assert config.MAX_CONCURRENT_POSITIONS == 10
    assert config.MAX_ORDER_NOTIONAL_USD == 1000.0
    assert config.MIN_TOTAL_ASSETS_USD == 999500.0
    assert config.MAX_TOTAL_ORDERS_PER_RUN == 3
    assert config.EXIT_STOP_LOSS_PCT == 5.0
    assert config.EXIT_TAKE_PROFIT_PCT == 10.0
    assert config.MAX_SELL_ORDERS_PER_RUN == 3
    assert config.EXIT_MAX_SLIPPAGE_PCT == 2.0
    assert config.EXIT_MAX_SPREAD_BPS == 50.0
    assert config.EXIT_MAX_QUOTE_AGE_SECONDS == 30.0
    assert config.NO_REBUY_AFTER_SELL_SAME_DAY is True
    assert config.PAPER_ACCOUNT_ID == "5829703"
    assert config.PAPER_MARKET_ID == 100


def test_assert_paper_only_passes_when_paper_enabled() -> None:
    config.assert_paper_only()


def test_assert_paper_only_blocks_live_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "PAPER_TRADING_ONLY", False)
    with pytest.raises(RuntimeError):
        config.assert_paper_only()
