"""Tests for the paper-only pilot pipeline and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import moomoo_pilot.pipeline as pipeline
from moomoo_pilot.cli import main as cli_main
from moomoo_pilot.fixtures import load_quotes
from moomoo_pilot.types import compute_universe_digest
from moomoo_pilot.universe import UniverseSelectorV1

MAIN_DIGEST = "fa23962f39a904f9b94128d0c038e898af3d7a30696a400f91fa712c4499c44c"
MAIN_CANDIDATES = [
    "NVDA",
    "AAPL",
    "MSFT",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AVGO",
    "AMD",
    "INTC",
]


def test_main_fixture_runs_pipeline() -> None:
    result = pipeline.run_pilot("main")

    assert result["paper_only"] is True
    assert result["fixture"] == "main"
    assert result["no_trade"] is False
    assert result["no_trade_reason"] is None

    universe = result["selected_universe"]
    assert isinstance(universe, dict)
    assert universe["digest"] == MAIN_DIGEST
    assert universe["shortlist_size"] == 18
    assert universe["candidate_count"] == 10
    assert universe["candidates"] == MAIN_CANDIDATES

    intents = result["intents"]
    assert isinstance(intents, list)
    assert len(intents) == 3
    expected = [("NVDA", 8, 120.5), ("AAPL", 5, 190.2), ("MSFT", 2, 420.1)]
    for intent, (symbol, quantity, limit_price) in zip(intents, expected, strict=True):
        assert intent["symbol"] == symbol
        assert intent["side"] == "BUY"
        assert intent["order_type"] == "LIMIT"
        assert intent["quantity"] == quantity
        assert intent["limit_price"] == limit_price
        assert intent["paper_only"] is True
        assert intent["universe_digest"] == MAIN_DIGEST
        assert intent["strategy_id"] == "turnover_top_v1"


def test_empty_fixture_is_no_trade() -> None:
    result = pipeline.run_pilot("empty")

    assert result["paper_only"] is True
    assert result["no_trade"] is True
    assert result["no_trade_reason"] == "universe selector returned no candidates"
    assert result["intents"] == []

    universe = result["selected_universe"]
    assert isinstance(universe, dict)
    assert universe["candidate_count"] == 0
    assert universe["shortlist_size"] == 0
    assert universe["candidates"] == []
    assert universe["digest"] == compute_universe_digest([])


def test_pipeline_is_byte_deterministic() -> None:
    first = json.dumps(pipeline.run_pilot("main"), sort_keys=True)
    second = json.dumps(pipeline.run_pilot("main"), sort_keys=True)
    assert first == second


def test_selector_ordering_is_independent_of_input_order() -> None:
    quotes = load_quotes("main")
    forward = UniverseSelectorV1().select(quotes)
    backward = UniverseSelectorV1().select(list(reversed(quotes)))
    assert backward.candidates == forward.candidates
    assert backward.shortlist == forward.shortlist
    assert backward.digest == forward.digest


def test_selector_runs_before_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    real_evaluate = pipeline.evaluate

    def spy_evaluate(selection: Any, **kwargs: Any) -> Any:
        events.append("strategy")
        return real_evaluate(selection, **kwargs)

    class SpySelector:
        def select(self, quotes: Any) -> Any:
            events.append("select")
            return UniverseSelectorV1().select(quotes)

    monkeypatch.setattr(pipeline, "evaluate", spy_evaluate)
    pipeline.run_pilot("main", selector=SpySelector())

    assert events == ["select", "strategy"]


def test_strategy_not_called_when_no_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("strategy must not run when the selector is empty")

    monkeypatch.setattr(pipeline, "evaluate", boom)
    result = pipeline.run_pilot("empty")
    assert result["intents"] == []
    assert result["no_trade"] is True


def test_cli_writes_deterministic_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out1 = tmp_path / "run1.json"
    out2 = tmp_path / "run2.json"
    assert cli_main(["--fixture", "main", "--output", str(out1)]) == 0
    assert cli_main(["--fixture", "main", "--output", str(out2)]) == 0
    assert out1.read_bytes() == out2.read_bytes()

    payload = json.loads(out1.read_text(encoding="utf-8"))
    assert payload["selected_universe"]["candidates"] == MAIN_CANDIDATES


def test_cli_prints_json_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["--fixture", "empty"]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["no_trade"] is True
    assert payload["intents"] == []
