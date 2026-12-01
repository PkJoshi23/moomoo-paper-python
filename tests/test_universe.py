"""Tests for the deterministic universe selector v1."""

from __future__ import annotations

import ast
import random
from pathlib import Path

import pytest

import moomoo_pilot
from moomoo_pilot.fixtures import load_quotes
from moomoo_pilot.types import Quote, compute_universe_digest
from moomoo_pilot.universe import UniverseSelectorV1

SELECTOR = UniverseSelectorV1()

MAIN_DIGEST = "fa23962f39a904f9b94128d0c038e898af3d7a30696a400f91fa712c4499c44c"
EMPTY_DIGEST = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"


def make_quote(
    symbol: str,
    *,
    security_type: str = "STOCK",
    is_us_regular_session: bool = True,
    suspended: bool = False,
    price: float = 100.0,
    one_day_dollar_turnover: float = 1e9,
    spread_bps: float = 2.0,
    quote_age_seconds: float = 5.0,
    sma20: float | None = 1.0,
) -> Quote:
    return Quote(
        symbol=symbol,
        security_type=security_type,
        is_us_regular_session=is_us_regular_session,
        suspended=suspended,
        price=price,
        one_day_dollar_turnover=one_day_dollar_turnover,
        spread_bps=spread_bps,
        quote_age_seconds=quote_age_seconds,
        sma20=sma20,
    )


def symbols(quotes: tuple[Quote, ...] | list[Quote]) -> list[str]:
    return [quote.symbol for quote in quotes]


# --- Individual eligibility filters ---------------------------------------


def test_after_hours_excluded() -> None:
    quotes = [
        make_quote("GOOD", one_day_dollar_turnover=1e9),
        make_quote("HOOD", is_us_regular_session=False, one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["GOOD"]


def test_non_stock_excluded() -> None:
    quotes = [
        make_quote("GOOD", one_day_dollar_turnover=1e9),
        make_quote("SPY", security_type="ETF", one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["GOOD"]


def test_suspended_excluded() -> None:
    quotes = [
        make_quote("GOOD", one_day_dollar_turnover=1e9),
        make_quote("SUSP", suspended=True, one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["GOOD"]


def test_price_boundary_five_dollars_inclusive() -> None:
    quotes = [
        make_quote("FIVE", price=5.0, one_day_dollar_turnover=2e9),
        make_quote("CHEAP", price=4.99, one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["FIVE"]


def test_spread_boundary_ten_bps_inclusive() -> None:
    quotes = [
        make_quote("TEN", spread_bps=10.0, one_day_dollar_turnover=2e9),
        make_quote("WIDE", spread_bps=10.01, one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["TEN"]


def test_age_boundary_thirty_seconds_inclusive() -> None:
    quotes = [
        make_quote("FRESH", quote_age_seconds=30.0, one_day_dollar_turnover=2e9),
        make_quote("STALE", quote_age_seconds=30.01, one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["FRESH"]


def test_future_quote_excluded() -> None:
    quotes = [
        make_quote("NOW", quote_age_seconds=0.0, one_day_dollar_turnover=2e9),
        make_quote("FUTURE", quote_age_seconds=-5.0, one_day_dollar_turnover=9e9),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["NOW"]


# --- Momentum gate (20-day SMA) -------------------------------------------


def test_momentum_gate_excludes_price_below_sma20() -> None:
    quotes = [
        make_quote("UP", one_day_dollar_turnover=1e9, price=100.0, sma20=90.0),
        make_quote("DOWN", one_day_dollar_turnover=9e9, price=100.0, sma20=110.0),
    ]
    result = SELECTOR.select(quotes)
    # Shortlist is turnover-ranked before the gate; only UP survives into candidates.
    assert symbols(result.shortlist) == ["DOWN", "UP"]
    assert symbols(result.candidates) == ["UP"]


def test_momentum_gate_boundary_price_equals_sma20_passes() -> None:
    quotes = [make_quote("EDGE", price=100.0, sma20=100.0)]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["EDGE"]


def test_momentum_gate_missing_sma20_fails_closed() -> None:
    quotes = [
        make_quote("GOOD", sma20=90.0),
        make_quote("NOSMA", one_day_dollar_turnover=9e9, sma20=None),
    ]
    result = SELECTOR.select(quotes)
    assert symbols(result.candidates) == ["GOOD"]


def test_candidates_promote_past_gated_shortlist_members() -> None:
    quotes = [
        make_quote(f"S{i:02d}", one_day_dollar_turnover=1e9 - i * 1e6, sma20=90.0)
        for i in range(12)
    ]
    quotes[0] = make_quote("S00", one_day_dollar_turnover=1e9, sma20=200.0)
    quotes[1] = make_quote("S01", one_day_dollar_turnover=1e9 - 1e6, sma20=200.0)
    result = SELECTOR.select(quotes)
    assert symbols(result.shortlist)[:2] == ["S00", "S01"]
    assert symbols(result.candidates) == [f"S{i:02d}" for i in range(2, 12)]


# --- Ordering, caps, determinism ------------------------------------------


def test_turnover_desc_with_symbol_ascending_tie_break() -> None:
    quotes = load_quotes("tie")
    result = SELECTOR.select(quotes)
    # CCCC has the highest turnover; AAAA/BBBB tie on turnover so symbol asc wins.
    assert symbols(result.candidates) == ["CCCC", "AAAA", "BBBB"]


def test_main_fixture_tie_break_decides_candidate_cutoff() -> None:
    result = SELECTOR.select(load_quotes("main"))
    # INTC and QCOM both carry 4.9e9 turnover at the 10/11 boundary; INTC wins.
    assert symbols(result.candidates)[-1] == "INTC"
    assert "QCOM" in symbols(result.shortlist)
    assert "QCOM" not in symbols(result.candidates)


def test_shortlist_and_candidate_caps() -> None:
    quotes = [
        make_quote(f"S{index:02d}", one_day_dollar_turnover=1e9 - index * 1e6)
        for index in range(30)
    ]
    result = SELECTOR.select(quotes)
    assert len(result.shortlist) == 25
    assert len(result.candidates) == 10
    assert result.candidates == result.shortlist[:10]


def test_no_relaxation_fewer_than_ten() -> None:
    quotes = [
        make_quote(f"E{index}", one_day_dollar_turnover=1e9 - index * 1e6) for index in range(7)
    ]
    result = SELECTOR.select(quotes)
    assert len(result.shortlist) == 7
    assert len(result.candidates) == 7


def test_digest_matches_candidates_and_changes_with_content() -> None:
    result = SELECTOR.select(load_quotes("main"))
    assert result.digest == compute_universe_digest(result.candidates)

    mutated = list(result.candidates)
    last = mutated[-1]
    mutated[-1] = make_quote(
        last.symbol,
        price=last.price + 1.0,
        one_day_dollar_turnover=last.one_day_dollar_turnover,
        spread_bps=last.spread_bps,
        quote_age_seconds=last.quote_age_seconds,
    )
    assert compute_universe_digest(mutated) != result.digest


def test_empty_and_all_filtered_return_empty() -> None:
    assert SELECTOR.select([]) == SELECTOR.select([])
    empty = SELECTOR.select([])
    assert empty.shortlist == ()
    assert empty.candidates == ()
    assert empty.digest == compute_universe_digest([])
    assert empty.digest == EMPTY_DIGEST

    filtered = load_quotes("empty")
    result = SELECTOR.select(filtered)
    assert result.shortlist == ()
    assert result.candidates == ()
    assert result.digest == compute_universe_digest([])


def test_select_is_deterministic_under_input_shuffle() -> None:
    quotes = load_quotes("main")
    baseline = SELECTOR.select(quotes)

    shuffled = list(quotes)
    random.Random(1234).shuffle(shuffled)
    assert shuffled != quotes  # guard: the shuffle actually reordered input
    replay = SELECTOR.select(shuffled)

    assert replay.candidates == baseline.candidates
    assert replay.shortlist == baseline.shortlist
    assert replay.digest == baseline.digest


def test_select_twice_identical_and_does_not_mutate_input() -> None:
    quotes = load_quotes("main")
    snapshot = list(quotes)
    first = SELECTOR.select(quotes)
    second = SELECTOR.select(quotes)
    assert first == second
    assert quotes == snapshot


def test_main_fixture_exact_selection() -> None:
    result = SELECTOR.select(load_quotes("main"))
    assert symbols(result.candidates) == [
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
    assert len(result.shortlist) == 18
    assert result.digest == MAIN_DIGEST


# --- Purity: no network, no clock, no randomness --------------------------

_FORBIDDEN_NETWORK_ROOTS = {
    "requests",
    "httpx",
    "urllib",
    "urllib3",
    "http",
    "socket",
    "websockets",
    "websocket",
    "aiohttp",
    "mcp",
}
_FORBIDDEN_NONDETERMINISM_ROOTS = {"time", "random", "datetime", "secrets", "uuid"}


def _import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            roots.add(node.module.split(".")[0])
    return roots


def test_owned_modules_import_no_network_or_nondeterminism() -> None:
    package_dir = Path(moomoo_pilot.__file__).parent
    owned = ["universe.py", "strategy.py", "pipeline.py", "fixtures.py", "cli.py"]
    for filename in owned:
        roots = _import_roots(package_dir / filename)
        assert not (roots & _FORBIDDEN_NETWORK_ROOTS), f"{filename} imports network module"
        assert not (
            roots & _FORBIDDEN_NONDETERMINISM_ROOTS
        ), f"{filename} imports nondeterministic module"


def test_no_place_order_calls_in_owned_modules() -> None:
    package_dir = Path(moomoo_pilot.__file__).parent
    for filename in ["universe.py", "strategy.py", "pipeline.py", "cli.py"]:
        tree = ast.parse(
            (package_dir / filename).read_text(encoding="utf-8"), filename=filename
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr != "place_order", f"{filename} calls place_order"


@pytest.mark.parametrize("symbol", ["aapl", ""])
def test_loader_rejects_invalid_rows_indirectly(symbol: str) -> None:
    # Quote itself rejects bad symbols; the loader must not bypass validation.
    with pytest.raises(ValueError):
        make_quote(symbol)
