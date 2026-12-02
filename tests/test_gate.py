"""Tests for the invokable risk gate, including the two observed live defects."""

import io
import json
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from moomoo_pilot import config
from moomoo_pilot.gate import SUPPLIED_BUY_REASON, GateError, main, run_gate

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


def entry_quote(symbol: str, turnover: float, **overrides: Any) -> dict[str, Any]:
    """A quote that survives every selector predicate, for entry-pass tests.

    The defaults are deliberate: 8 bps spread, 1 s age, a $5+ price and an
    ``sma20`` below it, so the momentum gate promotes it.
    """
    values: dict[str, Any] = {
        "symbol": symbol,
        "market_state": "AFTERNOON",
        "suspended": False,
        "price": 120.0,
        "bid": 119.9,
        "spread_bps": 8.0,
        "quote_age_seconds": 1.0,
        "one_day_dollar_turnover": turnover,
        "sma20": 110.0,
    }
    values.update(overrides)
    return values


def request(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"account": account_row()}
    values.update(overrides)
    return values


def daily_rows(count: int = 28) -> list[list[Any]]:
    """Flat sessions, then a bearish bar and a two-session volume impulse."""
    rows: list[list[Any]] = [
        [20260901 + index, 100.0, 101.0, 99.0, 100.0, 1_000_000.0] for index in range(count)
    ]
    rows[25] = [20260926, 100.0, 100.5, 95.0, 96.0, 1_100_000.0]
    rows[26] = [20260927, 96.0, 103.0, 96.0, 102.0, 2_000_000.0]
    rows[27] = [20260928, 102.0, 108.0, 101.0, 107.0, 2_200_000.0]
    return rows


def bars_document(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "schema": 1,
        "as_of": "2026-12-02T00:00:00Z",
        "bars": {"NVDA": daily_rows()},
    }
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
    assert verdict["rejected"][0]["reason"] == SUPPLIED_BUY_REASON


def test_the_caps_apply_to_a_derived_entry_and_a_supplied_buy_is_rejected() -> None:
    """Screening moved into the gate, so the position cap now guards real entries."""
    verdict = run_gate(
        request(
            positions=[position_row(symbol=s) for s in TEN_SYMBOLS],
            quotes=[entry_quote("AMD", 9e9)],
            intents=[buy_row(symbol="PLTR")],
        )
    )
    assert verdict["universe_candidates"] == ["AMD"]
    assert verdict["approved"] == []
    reasons = {row["symbol"]: row["reason"] for row in verdict["rejected"]}
    assert reasons["AMD"] == "maximum concurrent positions reached"
    assert reasons["PLTR"] == SUPPLIED_BUY_REASON


def test_a_clean_snapshot_derives_a_sized_entry_from_its_quotes() -> None:
    verdict = run_gate(request(quotes=[entry_quote("NVDA", 9e9)]))
    (intent,) = verdict["approved"]
    assert intent["side"] == "BUY"
    assert intent["quantity"] == 8  # 1000 // 120, not a number the model chose
    assert intent["strategy_id"] == "turnover_top_v1"
    assert verdict["universe_candidates"] == ["NVDA"]
    assert verdict["universe_digest"]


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


def test_a_flat_position_row_does_not_consume_capacity() -> None:
    """The paper account keeps listing a closed symbol at quantity 0 and cost 0."""
    flat = position_row(symbol="AMD", quantity=0, average_cost=0.0, last_price=188.0)
    verdict = run_gate(
        request(
            positions=[position_row(symbol=s) for s in TEN_SYMBOLS] + [flat],
            quotes=[entry_quote("AMD", 9e9)],
        )
    )
    assert verdict["positions_held"] == 10
    reasons = {row["symbol"]: row["reason"] for row in verdict["rejected"]}
    assert reasons["AMD"] == "maximum concurrent positions reached"


def test_a_closed_symbol_does_not_block_an_entry() -> None:
    nine = [position_row(symbol=s) for s in TEN_SYMBOLS[:-1]]
    flat = position_row(symbol="NVDA", quantity=0, average_cost=0.0, last_price=120.0)
    verdict = run_gate(request(positions=nine + [flat], quotes=[entry_quote("NVDA", 9e9)]))
    assert verdict["positions_held"] == 9
    assert [intent["symbol"] for intent in verdict["approved"]] == ["NVDA"]


def test_a_negative_position_row_still_names_the_offending_entry() -> None:
    with pytest.raises(GateError, match=r"positions\[1\]: quantity must be > 0"):
        run_gate(request(positions=[position_row(), position_row(symbol="AMD", quantity=-2)]))


def test_entry_capacity_counts_the_cap_the_floor_and_the_budget() -> None:
    """The runner may skip selection reads only on a number the gate reports."""
    nine = [position_row(symbol=s) for s in TEN_SYMBOLS[:-1]]
    ten = [position_row(symbol=s) for s in TEN_SYMBOLS]
    assert run_gate(request(positions=nine))["entry_capacity"] == 1
    assert run_gate(request(positions=ten))["entry_capacity"] == 0
    poor = account_row(total_assets=999_499.0)
    assert run_gate(request(positions=nine, account=poor))["entry_capacity"] == 0
    assert run_gate(request(orders_this_run=2))["entry_capacity"] == 1
    assert run_gate(request(orders_this_run=3))["entry_capacity"] == 0


def test_zero_entry_capacity_still_reports_an_exit() -> None:
    positions = [position_row(symbol=s) for s in TEN_SYMBOLS]
    positions.append(position_row("AMD", average_cost=200.0, last_price=180.0))
    verdict = run_gate(
        request(positions=positions, quotes=[quote_row("AMD", price=180.0, bid=179.9)])
    )
    assert verdict["entry_capacity"] == 0
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AMD"]


def test_a_three_order_budget_cannot_turn_nine_positions_into_twelve() -> None:
    """Each approved buy consumes capacity the next candidate is checked against."""
    nine = [position_row(symbol=s) for s in TEN_SYMBOLS[:-1]]
    verdict = run_gate(
        request(
            positions=nine,
            quotes=[
                entry_quote("AMD", 9e9),
                entry_quote("PLTR", 8e9),
                entry_quote("COIN", 7e9),
            ],
        )
    )
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AMD"]
    reasons = {row["symbol"]: row["reason"] for row in verdict["rejected"]}
    assert reasons["PLTR"] == "maximum concurrent positions reached"
    assert reasons["COIN"] == "maximum concurrent positions reached"


def test_supplied_buys_share_the_same_capacity() -> None:
    """The quote-less path counts approved buys the same way."""
    nine = [position_row(symbol=s) for s in TEN_SYMBOLS[:-1]]
    verdict = run_gate(
        request(
            positions=nine,
            intents=[buy_row(symbol="AMD"), buy_row(symbol="PLTR"), buy_row(symbol="COIN")],
        )
    )
    assert [intent["symbol"] for intent in verdict["approved"]] == ["AMD"]


def test_a_same_run_exit_does_not_open_a_buy_slot() -> None:
    """An exit that has not filled cannot be spent as capacity for new risk."""
    nine = [position_row(symbol=s) for s in TEN_SYMBOLS[:-1]]
    verdict = run_gate(
        request(
            positions=nine,
            quotes=[
                quote_row(symbol="MSFT", price=188.0),
                entry_quote("AMD", 9e9),
                entry_quote("PLTR", 8e9),
            ],
        )
    )
    approved = [intent["symbol"] for intent in verdict["approved"]]
    assert approved == ["MSFT", "AMD"]
    assert verdict["rejected"][0]["symbol"] == "PLTR"


def test_notional_cap_is_enforced() -> None:
    verdict = run_gate(request(intents=[buy_row(symbol="AMD", limit_price=201.0)]))
    assert verdict["approved"] == []
    assert verdict["rejected"][0]["reason"] == "order notional exceeds 1000 USD"


def test_run_budget_is_shared_between_exits_and_entries() -> None:
    verdict = run_gate(
        request(
            positions=[position_row(symbol="AAPL"), position_row(symbol="MSFT")],
            quotes=[
                quote_row(symbol="AAPL"),
                quote_row(symbol="MSFT"),
                entry_quote("NVDA", 9e9),
            ],
            orders_this_run=1,
        )
    )
    assert [intent["side"] for intent in verdict["approved"]] == ["SELL", "SELL"]
    assert verdict["orders_this_run"] == config.MAX_TOTAL_ORDERS_PER_RUN
    assert verdict["rejected"][0]["symbol"] == "NVDA"
    assert verdict["rejected"][0]["reason"] == "per-run order limit reached"


def test_a_quote_without_sma20_can_never_become_an_entry() -> None:
    """The momentum gate fails closed, so a snapshot missing the trend buys nothing."""
    verdict = run_gate(request(quotes=[entry_quote("NVDA", 9e9, sma20=None)]))
    assert verdict["universe_candidates"] == []
    assert verdict["approved"] == []


def test_a_quote_below_its_sma20_is_not_promoted() -> None:
    verdict = run_gate(request(quotes=[entry_quote("NVDA", 9e9, sma20=121.0)]))
    assert verdict["universe_candidates"] == []
    assert verdict["approved"] == []


def test_a_wide_spread_quote_is_not_promoted_even_at_the_top_of_the_book() -> None:
    """Turnover alone must not buy anything; the spread filter is code now."""
    verdict = run_gate(request(quotes=[entry_quote("NVDA", 9e9, spread_bps=10.5)]))
    assert verdict["universe_candidates"] == []
    assert verdict["approved"] == []


def test_a_derived_entry_is_still_checked_against_notional() -> None:
    """Sizing floors at one share, so a $1,500 name must fail the notional cap."""
    verdict = run_gate(request(quotes=[entry_quote("BRKB", 9e9, price=1500.0, bid=1499.0)]))
    assert verdict["universe_candidates"] == ["BRKB"]
    assert verdict["approved"] == []
    assert verdict["rejected"][0]["reason"] == "order notional exceeds 1000 USD"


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
        {"account": account_row(), "quotes": [quote_row(sma20="110")]},
        {"account": account_row(), "quotes": [quote_row(sma20=False)]},
    ],
)
def test_unusable_snapshots_raise_the_gate_error(bad: dict[str, Any]) -> None:
    with pytest.raises(GateError):
        run_gate(bad)


def test_malformed_position_row_names_the_offending_entry() -> None:
    with pytest.raises(GateError, match="positions\\[1\\]"):
        held = position_row(symbol="AAPL")
        bad = position_row("MSFT", quantity="5")
        run_gate(request(positions=[held, bad]))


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
        "entry_capacity",
        "universe_candidates",
        "universe_digest",
        "any_approved",
        "approved",
        "rejected",
        "bar_metrics",
    }
    assert verdict["schema"] == 2
    assert verdict["entry_capacity"] == 3  # an empty book is budget-bound, not cap-bound
    assert verdict["universe_candidates"] == []
    assert verdict["universe_digest"] is None
    assert verdict["bar_metrics"] == {"status": "absent", "symbols": {}}


def test_bars_are_measured_for_the_symbols_the_cycle_looked_at() -> None:
    verdict = run_gate(
        request(
            positions=[position_row(symbol="US.AMD")],
            quotes=[entry_quote("US.NVDA", 9e9)],
        ),
        bars=bars_document(),
    )
    metrics = verdict["bar_metrics"]
    assert metrics["status"] == "ok"
    assert metrics["as_of"] == "2026-12-02T00:00:00Z"
    # Snapshot rows carry the market prefix; the bars file keys do not.
    assert list(metrics["symbols"]) == ["NVDA"]
    assert metrics["without_history"] == ["AMD"]
    reading = metrics["symbols"]["NVDA"]
    assert reading["sessions"] == 28
    assert reading["last_session"] == 20260928
    assert reading["atr14"] == pytest.approx(2.96)
    assert reading["order_block"]["formed_on"] == 20260926
    assert reading["order_block"]["low"] == 95.0


def test_a_measured_zone_reports_how_far_price_is_from_it() -> None:
    rows = daily_rows()
    rows[27][4] = 140.0  # the newest close runs well above the block
    rows[27][2] = 141.0
    verdict = run_gate(
        request(quotes=[entry_quote("NVDA", 9e9)]),
        bars=bars_document(bars={"NVDA": rows}),
    )
    block = verdict["bar_metrics"]["symbols"]["NVDA"]["order_block"]
    assert block["high"] == 100.5
    assert block["zone_to_close_pct"] == pytest.approx(39.3)


def test_bar_metrics_cannot_change_a_decision() -> None:
    payload = request(
        positions=[position_row(symbol="AMD")],
        quotes=[entry_quote("NVDA", 9e9), entry_quote("AMD", 8e9)],
        intents=[buy_row(symbol="AAPL")],
    )
    documented = bars_document()["bars"] | {"AMD": daily_rows()}
    without = run_gate(payload)
    with_bars = run_gate(payload, bars=bars_document(bars=documented))
    for key in (
        "approved",
        "rejected",
        "any_approved",
        "entry_capacity",
        "universe_candidates",
        "universe_digest",
        "orders_this_run",
    ):
        assert without[key] == with_bars[key], key
    assert with_bars["bar_metrics"]["symbols"]["AMD"]["order_block"] is not None


def test_a_broken_bars_file_is_reported_instead_of_failing_the_cycle() -> None:
    payloads = {
        "not an object": [],
        "unparseable": {"load_error": "bars.json: Expecting value"},
        "short history": bars_document(bars={"NVDA": daily_rows()[:5]}),
        "malformed row": bars_document(bars={"NVDA": [[20260901, 1, 2, 3]] * 20}),
    }
    base = run_gate(request(quotes=[entry_quote("NVDA", 9e9)], intents=[buy_row(symbol="AAPL")]))
    for name, bars in payloads.items():
        verdict = run_gate(
            request(quotes=[entry_quote("NVDA", 9e9)], intents=[buy_row(symbol="AAPL")]),
            bars=bars,
        )
        assert verdict["bar_metrics"]["status"] == "error", name
        assert verdict["bar_metrics"]["symbols"] == {}
        assert verdict["approved"] == base["approved"]
        assert verdict["rejected"] == base["rejected"]


def test_cli_records_readings_from_a_bars_file(tmp_path: Path) -> None:
    snapshot = snapshot_path(tmp_path, request(quotes=[entry_quote("NVDA", 9e9)]))
    bars = tmp_path / "bars.json"
    bars.write_text(json.dumps(bars_document()), encoding="utf-8")
    out = tmp_path / "verdict.json"
    code = main(["--input", str(snapshot), "--bars", str(bars), "--output", str(out)])
    verdict = read_verdict(out)
    # The promoted NVDA quote still produces an approved entry, bars or no bars.
    assert code == 0
    assert verdict["any_approved"] is True
    metrics = verdict["bar_metrics"]
    assert metrics["status"] == "ok"
    assert metrics["symbols"]["NVDA"]["close"] == 107.0


def test_cli_exit_code_is_unchanged_when_the_bars_file_is_missing(tmp_path: Path) -> None:
    snapshot = snapshot_path(tmp_path, request(intents=[buy_row(symbol="AMD")]))
    out = tmp_path / "verdict.json"
    absent = str(tmp_path / "absent.json")
    assert main(["--input", str(snapshot), "--bars", absent, "--output", str(out)]) == 0
    verdict = read_verdict(out)
    assert verdict["any_approved"] is True
    assert verdict["bar_metrics"]["status"] == "absent"


def test_cli_reports_a_bars_file_it_cannot_parse(tmp_path: Path) -> None:
    snapshot = snapshot_path(tmp_path, request(intents=[buy_row(symbol="AMD")]))
    bars = tmp_path / "bars.json"
    bars.write_text("{not json", encoding="utf-8")
    out = tmp_path / "verdict.json"
    assert main(["--input", str(snapshot), "--bars", str(bars), "--output", str(out)]) == 0
    metrics = read_verdict(out)["bar_metrics"]
    assert metrics["status"] == "error"
    assert "bars.json" in metrics["detail"]
