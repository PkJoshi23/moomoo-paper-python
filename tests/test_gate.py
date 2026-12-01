"""Tests for the invokable risk gate, including the two observed live defects."""

import io
import json
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from moomoo_pilot import config
from moomoo_pilot.gate import GateError, main, run_gate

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


def account_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "account_id": config.PAPER_ACCOUNT_ID,
        "market_id": config.PAPER_MARKET_ID,
        "total_assets": 1_000_000.0,
    }
    values.update(overrides)
    return values


def position_row(symbol: str = "AAPL", **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "symbol": symbol,
        "quantity": 5,
        "average_cost": 200.0,
        "last_price": 200.0,
    }
    values.update(overrides)
    return values


def quote_row(symbol: str = "AAPL", **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "symbol": symbol,
        "market_state": "AFTERNOON",
        "suspended": False,
        "price": 188.0,
        "bid": 187.9,
        "spread_bps": 20.0,
        "quote_age_seconds": 1.0,
    }
    values.update(overrides)
    return values


def buy_row(symbol: str = "AMD", **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "symbol": symbol,
        "side": "BUY",
        "quantity": 5,
        "order_type": "LIMIT",
        "limit_price": 200.0,
    }
    values.update(overrides)
    return values


def request(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"account": account_row()}
    values.update(overrides)
    return values


def test_clean_buy_is_approved() -> None:
    verdict = run_gate(request(intents=[buy_row(symbol="AMD")]))
    assert verdict["any_approved"] is True
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AMD"]
    assert verdict["rejected"] == []


def test_exits_are_not_skipped_when_over_the_position_cap() -> None:
    """The 11th position must never suppress the exit pass."""
    positions = [position_row(symbol=s) for s in TEN_SYMBOLS]
    positions.append(position_row(symbol="AMD"))
    verdict = run_gate(
        request(
            positions=positions,
            quotes=[quote_row(symbol="AMD"), quote_row(symbol="MSFT", price=200.0)],
            intents=[buy_row(symbol="PLTR")],
        )
    )
    assert verdict["positions_held"] == 11
    assert verdict["position_cap"] == config.MAX_CONCURRENT_POSITIONS
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AMD"]
    assert verdict["approved"][0]["strategy_id"] == "exit_stop_take_v1"
    assert verdict["rejected"][0]["reason"] == "maximum concurrent positions reached"


def test_full_book_blocks_a_new_position() -> None:
    verdict = run_gate(
        request(
            positions=[position_row(symbol=s) for s in TEN_SYMBOLS],
            intents=[buy_row(symbol="AMD")],
        )
    )
    assert verdict["any_approved"] is False
    assert verdict["approved"] == []
    assert verdict["rejected"][0]["reason"] == "maximum concurrent positions reached"


def test_notional_cap_is_enforced() -> None:
    verdict = run_gate(request(intents=[buy_row(symbol="AMD", limit_price=201.0)]))
    assert verdict["approved"] == []
    assert verdict["rejected"][0]["reason"] == "order notional exceeds 1000 USD"


def test_run_budget_is_shared_between_exits_and_entries() -> None:
    verdict = run_gate(
        request(
            positions=[position_row(symbol="AAPL"), position_row(symbol="MSFT")],
            quotes=[quote_row(symbol="AAPL"), quote_row(symbol="MSFT")],
            intents=[buy_row(symbol="AMD")],
            orders_this_run=1,
        )
    )
    assert [intent["side"] for intent in verdict["approved"]] == ["SELL", "SELL"]
    assert verdict["orders_this_run"] == config.MAX_TOTAL_ORDERS_PER_RUN
    assert verdict["rejected"][0]["symbol"] == "AMD"


def test_missing_quotes_key_skips_the_exit_pass() -> None:
    verdict = run_gate(request(positions=[position_row()], intents=[buy_row()]))
    assert verdict["exits_evaluated"] is False
    assert [intent["side"] for intent in verdict["approved"]] == ["BUY"]


def test_empty_quote_list_still_counts_as_evaluated() -> None:
    verdict = run_gate(request(positions=[position_row()], quotes=[]))
    assert verdict["exits_evaluated"] is True
    assert verdict["approved"] == []


def test_afternoon_is_the_regular_session() -> None:
    verdict = run_gate(request(positions=[position_row()], quotes=[quote_row()]))
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AAPL"]


@pytest.mark.parametrize("state", ["TRADING", "PRE_MARKET_BEGIN", "AFTER_HOURS_END"])
def test_non_regular_states_skip_the_exit(state: str) -> None:
    """TRADING is never emitted by the feed, so it must not be treated as open."""
    verdict = run_gate(request(positions=[position_row()], quotes=[quote_row(market_state=state)]))
    assert verdict["approved"] == []
    assert verdict["rejected"] == []


def test_explicit_session_flag_overrides_the_state_string() -> None:
    verdict = run_gate(
        request(
            positions=[position_row()],
            quotes=[quote_row(market_state="TRADING", is_us_regular_session=True)],
        )
    )
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AAPL"]


def test_sold_symbols_block_a_rebuy() -> None:
    verdict = run_gate(request(intents=[buy_row(symbol="AMD")], sold_today=["AMD"]))
    assert verdict["approved"] == []


def test_duplicate_symbol_and_side_in_one_run_is_rejected() -> None:
    verdict = run_gate(request(intents=[buy_row(symbol="AMD"), buy_row(symbol="AMD")]))
    assert len(verdict["approved"]) == 1
    assert verdict["rejected"][0]["reason"] == "duplicate symbol and side in this run"


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"account": {"account_id": config.PAPER_ACCOUNT_ID, "total_assets": 1_000_000.0}},
        {"account": account_row(total_assets="1000000")},
        {"account": account_row(), "intents": "AMD"},
        {"account": account_row(), "intents": [buy_row(quantity=9.5)]},
        {"account": account_row(), "intents": [{"symbol": "amd", "side": "BUY"}]},
        {"account": account_row(), "intents": [{"symbol": "AMD", "side": "STOP"}]},
        {"account": account_row(), "positions": [{"symbol": "AAPL"}]},
        {"account": account_row(), "quotes": [{"symbol": "AAPL", "price": 188.0}]},
    ],
)
def test_unusable_snapshots_raise_the_gate_error(bad: dict[str, Any]) -> None:
    with pytest.raises(GateError):
        run_gate(bad)


def test_malformed_position_row_names_the_offending_entry() -> None:
    with pytest.raises(GateError, match="positions\\[1\\]"):
        run_gate(request(positions=[position_row(symbol="AAPL"), position_row("MSFT", quantity=0)]))


def snapshot_path(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def read_verdict(path: Path) -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads(path.read_text("utf-8")))


def test_cli_exits_zero_when_an_intent_is_approved(tmp_path: Path) -> None:
    snapshot = snapshot_path(tmp_path, request(intents=[buy_row(symbol="AMD")]))
    out = tmp_path / "verdict.json"
    assert main(["--input", str(snapshot), "--output", str(out)]) == 0
    assert read_verdict(out)["any_approved"] is True


def test_cli_exits_one_when_nothing_is_approved(tmp_path: Path) -> None:
    snapshot = snapshot_path(
        tmp_path,
        request(
            positions=[position_row(symbol=s) for s in TEN_SYMBOLS],
            intents=[buy_row(symbol="AMD")],
        ),
    )
    out = tmp_path / "verdict.json"
    assert main(["--input", str(snapshot), "--output", str(out)]) == 1
    assert read_verdict(out)["any_approved"] is False


def test_cli_exits_two_on_unusable_input(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text("{not json", encoding="utf-8")
    out = tmp_path / "verdict.json"
    assert main(["--input", str(snapshot), "--output", str(out)]) == 2
    verdict = read_verdict(out)
    assert verdict["any_approved"] is False
    assert verdict["approved"] == []
    assert "error" in verdict


def test_cli_reads_stdin_when_input_is_dash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = request(intents=[buy_row(symbol="AMD")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out = tmp_path / "verdict.json"
    assert main(["--output", str(out)]) == 0
    assert read_verdict(out)["approved"][0]["symbol"] == "AMD"


def test_cli_is_deterministic(tmp_path: Path) -> None:
    snapshot = snapshot_path(
        tmp_path,
        request(
            positions=[position_row()],
            quotes=[quote_row()],
            intents=[buy_row(symbol="AMD")],
        ),
    )
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    assert main(["--input", str(snapshot), "--output", str(first)]) == 0
    assert main(["--input", str(snapshot), "--output", str(second)]) == 0
    assert first.read_text("utf-8") == second.read_text("utf-8")


def test_verdict_keys_are_stable() -> None:
    verdict = run_gate(request())
    assert set(verdict) == {
        "schema",
        "exits_evaluated",
        "positions_held",
        "position_cap",
        "max_orders_per_run",
        "orders_this_run",
        "any_approved",
        "approved",
        "rejected",
    }
