"""Tests for the daily-bar indicators a paper cycle would read from the clone."""

from datetime import date, timedelta
from typing import Any

import pytest

from moomoo_pilot import config
from moomoo_pilot.bars import (
    Bar,
    BarError,
    average_true_range,
    bullish_order_block,
    parse_bars,
    relative_volume,
)

START = date(2026, 9, 1)


def dates(count: int) -> list[int]:
    return [int((START + timedelta(days=index)).strftime("%Y%m%d")) for index in range(count)]


def bar(day: int, *, open: float, high: float, low: float, close: float, volume: float) -> Bar:
    return Bar(date=dates(day + 1)[day], open=open, high=high, low=low, close=close, volume=volume)


def rows(bars: Any) -> list[list[Any]]:
    return [[item.date, item.open, item.high, item.low, item.close, item.volume] for item in bars]


def flat(
    count: int,
    *,
    volume: float = 1_000_000.0,
    low: float = 99.0,
    high: float = 101.0,
    offset: int = 0,
) -> list[Bar]:
    return [
        bar(offset + index, open=100.0, high=high, low=low, close=100.0, volume=volume)
        for index in range(count)
    ]


def raw(
    day: int,
    *,
    open: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.0,
    volume: float = 1_000_000.0,
) -> list[Any]:
    return [dates(day + 1)[day], open, high, low, close, volume]


def one_bad(field: int, value: Any) -> dict[str, Any]:
    """Twenty good sessions with one numeric field of the first row replaced."""
    rows = [raw(index) for index in range(20)]
    rows[0][field] = value
    return {"bars": {"AAPL": rows}}


def setup_series(
    *, impulse_volume: float = 2_000_000.0, base_volume: float = 1_100_000.0
) -> list[Bar]:
    """Flat sessions, then a bearish bar and two bullish bars that break the swing high."""
    return flat(25) + [
        bar(25, open=100.0, high=100.5, low=95.0, close=96.0, volume=base_volume),
        bar(26, open=96.0, high=103.0, low=96.0, close=102.0, volume=impulse_volume),
        bar(27, open=102.0, high=108.0, low=101.0, close=107.0, volume=impulse_volume * 1.1),
    ]


def test_parse_bars_returns_ascending_bars_keyed_by_symbol() -> None:
    parsed = parse_bars({"bars": {"META": rows(flat(21)), "AAPL": rows(flat(20))}})
    assert list(parsed) == ["AAPL", "META"]
    assert len(parsed["AAPL"]) == 20
    assert parsed["AAPL"][0].date < parsed["AAPL"][-1].date
    assert parsed["AAPL"][-1].volume == 1_000_000.0


def test_parse_bars_rejects_shapes_it_cannot_trust() -> None:
    good = [raw(index) for index in range(20)]
    cases = {
        "no bars key": {},
        "empty bars": {"bars": {}},
        "bars is not an object": {"bars": []},
        "short history": {"bars": {"AAPL": good[: config.BARS_MIN_SESSIONS - 1]}},
        "repeated session": {"bars": {"AAPL": [*good[:19], good[15]]}},
        "out of order": {"bars": {"AAPL": [*good[:19], good[10], good[19]]}},
        "lowercase symbol": {"bars": {"aapl": good}},
        "not an array": {"bars": {"AAPL": {}}},
        "short row": {"bars": {"AAPL": [row[:5] for row in good]}},
        "high below low": {"bars": {"AAPL": [raw(0, high=98.0, low=101.0), *good[1:]]}},
        "open above high": {"bars": {"AAPL": [raw(0, open=105.0), *good[1:]]}},
        "close below low": {"bars": {"AAPL": [raw(0, close=90.0), *good[1:]]}},
        "non-numeric price": one_bad(2, "101"),
        "string date": one_bad(0, "20260901"),
        "negative volume": {"bars": {"AAPL": [raw(0, volume=-1.0), *good[1:]]}},
    }
    for document in cases.values():
        with pytest.raises(BarError):
            parse_bars(document)


def test_bar_rejects_non_finite_and_out_of_range_values() -> None:
    with pytest.raises(BarError, match="finite"):
        Bar(date=20260901, open=float("nan"), high=101.0, low=99.0, close=100.0, volume=1.0)
    with pytest.raises(BarError, match="prices must be > 0"):
        Bar(date=20260901, open=0.0, high=101.0, low=99.0, close=100.0, volume=1.0)
    with pytest.raises(BarError, match="volume must be >= 0"):
        Bar(date=20260901, open=100.0, high=101.0, low=99.0, close=100.0, volume=-1.0)
    with pytest.raises(BarError, match="integer"):
        Bar(date="20260901", open=100.0, high=101.0, low=99.0, close=100.0, volume=1.0)


def test_average_true_range_spans_the_previous_close() -> None:
    assert average_true_range(flat(15, low=98.0, high=102.0)) == pytest.approx(4.0)
    assert average_true_range(flat(config.ATR_WINDOW)) is None


def test_relative_volume_compares_the_latest_session_to_the_window_before_it() -> None:
    bars = flat(config.RVOL_WINDOW) + [
        bar(config.RVOL_WINDOW, open=100.0, high=101.0, low=99.0, close=100.0, volume=2_000_000.0)
    ]
    assert relative_volume(bars) == pytest.approx(2.0)
    assert relative_volume(flat(config.RVOL_WINDOW)) is None


def test_bullish_order_block_reports_the_bearish_bar_range() -> None:
    block = bullish_order_block(setup_series())
    assert block is not None
    assert (block.low, block.high) == (95.0, 100.5)
    assert block.formed_on == dates(26)[25]
    assert block.broke_above == 107.0
    assert block.volume_ratio >= config.OB_IMPULSE_VOLUME_MULTIPLE


def test_order_block_needs_the_volume_impulse() -> None:
    flat_volume = setup_series(impulse_volume=1_000_000.0, base_volume=1_000_000.0)
    assert bullish_order_block(flat_volume) is None


def test_order_block_needs_the_swing_high_broken() -> None:
    bars = setup_series()
    bars[5] = bar(5, open=100.0, high=200.0, low=99.0, close=100.0, volume=1_000_000.0)
    assert bullish_order_block(bars) is None


def test_a_zone_only_stays_readable_until_the_market_moves_on() -> None:
    stale = setup_series() + flat(config.OB_MAX_AGE_SESSIONS + 2, offset=28)
    assert bullish_order_block(stale) is None
    recent = setup_series() + flat(config.OB_MAX_AGE_SESSIONS - 1, offset=28)
    block = bullish_order_block(recent)
    assert block is not None
    assert block.formed_on == dates(26)[25]


def test_order_block_requires_a_bearish_bar_directly_before_the_impulse() -> None:
    bars = setup_series()
    bars[25] = bar(25, open=96.0, high=100.5, low=95.0, close=100.0, volume=1_100_000.0)
    assert bullish_order_block(bars) is None


def test_order_block_prefers_the_newest_setup() -> None:
    bars = flat(20) + [
        bar(20, open=100.0, high=100.5, low=95.0, close=96.0, volume=1_100_000.0),
        bar(21, open=96.0, high=103.0, low=96.0, close=102.0, volume=2_000_000.0),
        bar(22, open=102.0, high=106.0, low=102.0, close=105.0, volume=2_200_000.0),
        bar(23, open=105.0, high=106.0, low=104.0, close=105.0, volume=1_000_000.0),
        bar(24, open=105.0, high=105.5, low=104.0, close=104.5, volume=1_000_000.0),
        bar(25, open=104.5, high=105.0, low=100.0, close=101.0, volume=1_200_000.0),
        bar(26, open=101.0, high=110.0, low=101.0, close=109.0, volume=2_500_000.0),
        bar(27, open=109.0, high=118.0, low=108.0, close=117.0, volume=2_600_000.0),
    ]
    block = bullish_order_block(bars)
    assert block is not None
    assert block.formed_on == dates(26)[25]
    assert block.low == 100.0
    assert block.broke_above == 117.0


def test_too_few_sessions_is_no_reading_rather_than_a_weak_signal() -> None:
    enough = flat(config.RVOL_WINDOW + config.OB_IMPULSE_CANDLES + 1)
    too_short = enough[: config.RVOL_WINDOW]
    assert bullish_order_block(enough) is None
    assert bullish_order_block(too_short) is None


def test_bad_windows_are_a_programming_error_not_a_data_problem() -> None:
    bars = setup_series()
    with pytest.raises(BarError):
        average_true_range(bars, window=0)
    with pytest.raises(BarError):
        relative_volume(bars, window=0)
    with pytest.raises(BarError):
        bullish_order_block(bars, impulse=0)
    with pytest.raises(BarError):
        bullish_order_block(bars, volume_multiple=0)
    with pytest.raises(BarError):
        bullish_order_block(bars, max_age=-1)


def test_parser_reads_the_shape_the_collector_writes() -> None:
    document = {
        "schema": 1,
        "ktype": "day",
        "dropped_partial": ["AAPL"],
        "missing": {"XYZ": "history quota"},
        "bars": {"AAPL": rows(flat(60))},
    }
    parsed = parse_bars(document)
    assert len(parsed["AAPL"]) == 60
    assert relative_volume(parsed["AAPL"]) == pytest.approx(1.0)
    assert average_true_range(parsed["AAPL"]) == pytest.approx(2.0)
    assert bullish_order_block(parsed["AAPL"]) is None
