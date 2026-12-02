"""Tests for the live panel block a paper cycle emits about itself."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from moomoo_pilot import config
from moomoo_pilot.gate import GateError
from moomoo_pilot.live_emit import (
    BARS_ROW_LIMIT,
    BLOCK_VERSION,
    LiveEmitError,
    build_block,
    main,
    render_block,
)

NOW = datetime(2026, 12, 1, 14, 31, 5, tzinfo=UTC)


def snapshot(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": 2,
        "market_state": "AFTERNOON",
        "account": {
            "account_id": config.PAPER_ACCOUNT_ID,
            "market_id": config.PAPER_MARKET_ID,
            "total_assets": 1_000_121.755,
            "cash": 990_940.105,
            "currency": "USD",
        },
        "positions": [
            {"symbol": "US.AAPL", "quantity": 2, "average_cost": 354.84, "last_price": 354.73},
            {"symbol": "US.META", "quantity": 1, "average_cost": 628.385, "last_price": 633.47},
        ],
        "quotes": [
            {
                "symbol": "US.AAPL",
                "market_state": "AFTERNOON",
                "suspended": False,
                "price": 354.73,
                "bid": 354.7,
                "spread_bps": 1.0,
                "quote_age_seconds": 2.0,
                "one_day_dollar_turnover": 9_000_000_000.0,
                "sma20": 350.0,
            }
        ],
        "orders": [
            {
                "symbol": "US.AAPL",
                "order_id": "3129005",
                "side": "BUY",
                "order_type": "LIMIT",
                "quantity": 2,
                "limit_price": 354.84,
                "avg_fill_price": 354.73,
                "status": "FILLED",
                "submitted_at": "2026-11-30T18:10:31Z",
                "filled_at": "2026-11-30T18:11:00Z",
            }
        ],
        "submitted_today": ["AAPL"],
        "sold_today": [],
        "orders_this_run": 0,
        "intents": [],
    }
    base.update(overrides)
    return base


def verdict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema": 2,
        "exits_evaluated": True,
        "positions_held": 2,
        "position_cap": config.MAX_CONCURRENT_POSITIONS,
        "max_orders_per_run": config.MAX_TOTAL_ORDERS_PER_RUN,
        "orders_this_run": 1,
        "universe_candidates": ["US.AAPL", "US.MSFT"],
        "universe_digest": "sha256:abc",
        "any_approved": True,
        "approved": [
            {
                "symbol": "US.MSFT",
                "side": "BUY",
                "quantity": 3,
                "order_type": "LIMIT",
                "limit_price": 410.0,
                "reason": "momentum",
                "strategy_id": "sma20-momentum",
            }
        ],
        "rejected": [
            {
                "source": "entry",
                "symbol": "US.TSLA",
                "side": "BUY",
                "quantity": 1,
                "limit_price": 400.0,
                "reason": "position cap reached",
            }
        ],
    }
    base.update(overrides)
    return base


def test_block_carries_the_panel_contract() -> None:
    block = build_block(snapshot(), verdict(), now=NOW)
    assert block["v"] == BLOCK_VERSION
    snap = block["snapshot"]
    assert snap["live_source"] == "cloud_paper_cycle"
    assert snap["market"] == {
        "state": "AFTERNOON",
        "is_open": True,
        "session": "US regular session",
        "as_of": block["as_of"],
        "source": "cloud paper cycle",
    }
    assert [row["symbol"] for row in snap["positions"]] == ["AAPL", "META"]
    assert snap["positions"][0]["market_value"] == 709.46
    assert snap["positions"][0]["unrealized_pnl"] == -0.22
    assert snap["account"]["positions_count"] == 2
    assert snap["account"]["cash"] == 990_940.105
    assert snap["performance"]["open_positions"] == 2
    assert block["journal"]["summary"] == {
        "rejected_intents": 1,
        "orders": 1,
        "fills": 1,
        "day_pnl": None,
        "realized_pnl": None,
        "unrealized_pnl": 4.87,
    }


def test_run_row_reports_the_gate_rather_than_the_prose() -> None:
    block = build_block(snapshot(), verdict(), run_id="cyc-x", session_id="sess_1", now=NOW)
    run = block["run"]
    assert run["id"] == "cyc-x"
    assert run["session_id"] == "sess_1"
    assert run["result"] == "TRADE"
    assert run["reason"] == "gate exit 0: 1 approved, 1 rejected, exits_evaluated=True"
    assert run["selected_universe"] == ["AAPL", "MSFT"]
    assert run["universe_digest"] == "sha256:abc"
    assert run == block["snapshot"]["latest_run"]


def test_missing_run_id_falls_back_to_the_scheduled_cycle_bucket() -> None:
    run = build_block(snapshot(), verdict(), now=NOW)["run"]
    assert run["id"] == "cyc-20261201T1430Z"
    assert run["started_at"] == ""


def test_no_approved_intent_reports_no_trade() -> None:
    quiet = verdict(any_approved=False, approved=[])
    block = build_block(snapshot(), quiet, now=NOW)
    assert block["run"]["result"] == "NO_TRADE"
    assert block["snapshot"]["candidates"] == [
        {
            "symbol": "TSLA",
            "decision": "Rejected",
            "side": "BUY",
            "order_type": "",
            "notional": 400.0,
            "reason": "position cap reached",
        }
    ]


def test_halted_run_still_reports_what_was_skipped() -> None:
    halted = verdict(
        exits_evaluated=False,
        any_approved=False,
        approved=[],
        rejected=[],
        universe_candidates=[],
        universe_digest=None,
    )
    block = build_block(snapshot(market_state="PRE_MARKET_BEGIN", quotes=None), halted, now=NOW)
    assert block["snapshot"]["market"]["state"] == "PRE_MARKET_BEGIN"
    assert block["snapshot"]["market"]["is_open"] is False
    assert block["run"]["result"] == "NO_TRADE"
    titles = [row["title"] for row in block["snapshot"]["activity"]]
    assert "Exits not evaluated" in titles


def test_missing_market_state_falls_back_to_the_quote_session_flag() -> None:
    row = snapshot(market_state=None)
    block = build_block(row, verdict(), now=NOW)
    assert block["snapshot"]["market"]["state"] == "UNKNOWN"
    assert block["snapshot"]["market"]["is_open"] is True

    pre_market = snapshot()["quotes"][0] | {"market_state": "PRE_MARKET_BEGIN"}
    closed = snapshot(market_state=None, quotes=[pre_market])
    assert build_block(closed, verdict(), now=NOW)["snapshot"]["market"]["is_open"] is False


def test_journal_entries_pair_each_order_with_each_rejection() -> None:
    block = build_block(snapshot(), verdict(), run_id="cyc-x", now=NOW)
    entries = block["journal"]["entries"]
    assert [(row["event"], row["symbol"], row["run_id"]) for row in entries] == [
        ("fill", "AAPL", "cyc-x"),
        ("decision", "TSLA", "cyc-x"),
    ]
    assert entries[0]["details"] == "Moomoo order 3129005 · 2 filled at $354.73"
    assert entries[0]["price"] == 354.73
    assert entries[0]["notional"] == 709.46
    assert entries[1]["status"] == "REJECTED"
    assert entries[1]["details"] == "position cap reached"


def test_absent_order_rows_yield_an_empty_journal() -> None:
    block = build_block(snapshot(orders=None), verdict(), now=NOW)
    assert block["snapshot"]["orders"] == []
    assert block["journal"]["entries"] == [
        entry for entry in block["journal"]["entries"] if entry["event"] == "decision"
    ]
    assert block["journal"]["summary"]["orders"] == 0
    assert block["journal"]["summary"]["fills"] == 0


def test_the_gate_can_read_the_extra_panel_keys() -> None:
    """snapshot.json grows keys the gate must tolerate, not keys it must dodge."""
    from moomoo_pilot.gate import run_gate

    decided = run_gate(snapshot())
    assert decided["schema"] == 2
    assert "error" not in decided
    assert decided["exits_evaluated"] is True
    assert decided["positions_held"] == 2


def test_block_is_deterministic_for_one_moment() -> None:
    first = render_block(build_block(snapshot(), verdict(), now=NOW))
    second = render_block(build_block(snapshot(), verdict(), now=NOW))
    assert first == second
    assert "\n" not in first.strip()
    assert json.loads(first)["as_of"] == "2026-12-01T14:31:05+00:00"


def test_oversized_block_shrinks_and_says_so() -> None:
    heavy = snapshot(orders=[snapshot()["orders"][0] | {"order_id": str(n)} for n in range(400)])
    block = build_block(heavy, verdict(), now=NOW)
    payload = render_block(block, limit=4096)
    assert len(payload.encode()) <= 4096
    trimmed = json.loads(payload)
    assert trimmed["truncated"] is True
    assert len(trimmed["snapshot"]["orders"]) < 400


def test_unusable_inputs_emit_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "snapshot.json"
    good.write_text(json.dumps(snapshot()), encoding="utf-8")
    broken = tmp_path / "verdict.json"
    broken.write_text(json.dumps({"approved": []}), encoding="utf-8")

    code = main(["--snapshot", str(good), "--verdict", str(broken)])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "verdict is missing" in captured.err

    missing = main(["--snapshot", str(tmp_path / "nope.json"), "--verdict", str(broken)])
    assert missing == 2


def test_positions_still_have_to_parse_like_the_gate(tmp_path: Path) -> None:
    with pytest.raises(GateError):
        build_block({"account": {}, "positions": {"symbol": "AAPL"}}, verdict(), now=NOW)
    with pytest.raises(LiveEmitError):
        build_block(snapshot(), {"any_approved": False}, now=NOW)

    bad_position = tmp_path / "snapshot.json"
    bad_position.write_text(
        json.dumps(snapshot(positions=[{"symbol": "AAPL", "quantity": 1, "average_cost": 2}])),
        encoding="utf-8",
    )
    verdict_path = tmp_path / "verdict.json"
    verdict_path.write_text(json.dumps(verdict()), encoding="utf-8")
    assert main(["--snapshot", str(bad_position), "--verdict", str(verdict_path)]) == 2


def reading(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sessions": 60,
        "last_session": 20261201,
        "close": 107.0,
        "atr14": 2.96,
        "atr_pct": 2.77,
        "rvol": 1.42,
        "order_block": None,
    }
    base.update(overrides)
    return base


def zone(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "low": 100.0,
        "high": 105.0,
        "formed_on": 20261125,
        "broke_above": 107.0,
        "volume_ratio": 2.1,
        "zone_to_close_pct": 1.9,
    }
    base.update(overrides)
    return base


def test_a_verdict_without_readings_emits_an_absent_bars_section() -> None:
    bars = build_block(snapshot(), verdict(), run_id="cyc-x", now=NOW)["bars"]
    assert bars == {"status": "absent", "cycle": "cyc-x", "rows": []}


def test_bars_carry_the_cycle_and_the_reading_fields_the_study_compares() -> None:
    decided = verdict(
        bar_metrics={
            "status": "ok",
            "as_of": "2026-12-01T21:00:00Z",
            "symbols": {
                "AMD": reading(),
                "US.NVDA": reading(order_block=zone()),
            },
            "without_history": ["MSFT"],
        }
    )
    bars = build_block(snapshot(), decided, run_id="cyc-x", now=NOW)["bars"]
    assert bars["status"] == "ok"
    assert bars["cycle"] == "cyc-x"
    assert bars["as_of"] == "2026-12-01T21:00:00Z"
    assert bars["missing"] == ["MSFT"]
    # A name with a live zone sorts ahead of one without, so the cap cannot hide it.
    assert [row["symbol"] for row in bars["rows"]] == ["NVDA", "AMD"]
    assert bars["rows"][0] == {
        "symbol": "NVDA",
        "session": 20261201,
        "close": 107.0,
        "atr_pct": 2.77,
        "rvol": 1.42,
        "zone": [100.0, 105.0, 1.9],
    }
    assert bars["rows"][1]["zone"] is None


def test_a_broken_reading_costs_that_row_rather_than_the_block() -> None:
    decided = verdict(
        bar_metrics={
            "status": "ok",
            "symbols": {
                "GOOD": reading(),
                "NODICT": "not a reading",
                "NOCLOSE": reading(close=None),
            },
        }
    )
    rows = build_block(snapshot(), decided, now=NOW)["bars"]["rows"]
    assert [row["symbol"] for row in rows] == ["GOOD"]


def test_an_error_status_is_reported_instead_of_dropped() -> None:
    decided = verdict(
        bar_metrics={"status": "error", "detail": "bars.json: no bars key", "symbols": {}}
    )
    bars = build_block(snapshot(), decided, now=NOW)["bars"]
    assert bars["status"] == "error"
    assert bars["detail"] == "bars.json: no bars key"
    assert bars["rows"] == []


def test_more_readings_than_the_limit_reports_what_it_left_out() -> None:
    symbols = {f"SYM{n}": reading(close=float(n)) for n in range(14)}
    decided = verdict(bar_metrics={"status": "ok", "symbols": symbols})
    bars = build_block(snapshot(), decided, now=NOW)["bars"]
    assert len(bars["rows"]) == BARS_ROW_LIMIT
    assert bars["dropped"] == 14 - BARS_ROW_LIMIT


def test_bar_rows_give_way_before_the_journal_does() -> None:
    symbols = {
        f"SYM{n}": reading(order_block=zone(low=100.0 + n, high=105.0 + n))
        for n in range(BARS_ROW_LIMIT)
    }
    block = build_block(
        snapshot(), verdict(bar_metrics={"status": "ok", "symbols": symbols}), now=NOW
    )
    full = len(render_block(block).encode())

    # Trimming one array has to mark the block: a reader that sees fewer rows than the
    # gate measured, and no flag, concludes the cycle covered fewer names.
    tight = json.loads(render_block(block, limit=full - 20))
    assert tight["truncated"] is True
    assert len(tight["bars"]["rows"]) == BARS_ROW_LIMIT - 1
    assert len(json.loads(render_block(block, limit=full - 600))["journal"]["entries"]) == 2
