"""Daily-bar contracts and deterministic price-action indicators.

Pure data, like the rest of the package: no clock, no network, no broker, and no
decision of any kind. The collector script publishes a JSON file of completed
daily sessions into the repository, so a cloud cycle evaluates these indicators on
numbers that came from the feed through code rather than through a prompt.

Every helper fails closed on a payload it cannot trust. :class:`BarError` names the
offending symbol and row, and an indicator that lacks history returns ``None``
rather than a partial answer: a missing indicator must never read as a weak signal.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from moomoo_pilot import config

__all__ = [
    "Bar",
    "BarError",
    "OrderBlock",
    "average_true_range",
    "bar_metrics",
    "bullish_order_block",
    "parse_bars",
    "relative_volume",
]


class BarError(ValueError):
    """Raised when a bar payload or row cannot be trusted."""


def _finite(name: str, value: object) -> float:
    """Return ``value`` as a finite float or raise :class:`BarError`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BarError(f"{name} must be a finite number")
    return float(value)


@dataclass(frozen=True)
class Bar:
    """One completed daily session."""

    date: int
    open: float
    high: float
    low: float
    close: float
    volume: float

    def __post_init__(self) -> None:
        if not isinstance(self.date, int) or isinstance(self.date, bool):
            raise BarError("date must be an integer yyyymmdd")
        for name in ("open", "high", "low", "close"):
            _finite(name, getattr(self, name))
        _finite("volume", self.volume)
        if self.low <= 0 or self.open <= 0 or self.close <= 0:
            raise BarError("prices must be > 0")
        if self.volume < 0:
            raise BarError("volume must be >= 0")
        if self.high < self.low:
            raise BarError("high must be >= low")
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise BarError("open and close must sit inside [low, high]")


@dataclass(frozen=True)
class OrderBlock:
    """The demand zone left by the last bearish bar before a volume impulse up.

    ``low`` and ``high`` are that bar's own range, ``formed_on`` is its session, and
    ``broke_above`` is the close of the impulse bar that invalidated the prior swing
    high. ``volume_ratio`` is impulse mean volume over the baseline mean volume.
    """

    low: float
    high: float
    formed_on: int
    broke_above: float
    volume_ratio: float


def _row(name: str, raw: object) -> Bar:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or len(raw) != 6:
        raise BarError(f"{name} must be a [date, open, high, low, close, volume] row")
    date = raw[0]
    if isinstance(date, bool) or not isinstance(date, int):
        raise BarError(f"{name} date must be an integer yyyymmdd")
    return Bar(date=date, open=raw[1], high=raw[2], low=raw[3], close=raw[4], volume=raw[5])


def parse_bars(payload: object) -> dict[str, tuple[Bar, ...]]:
    """Build ``symbol -> ascending bars`` from the collector's payload.

    Symbols are bare and uppercase, matching the gate's quote rows. A symbol with
    fewer than :data:`~moomoo_pilot.config.BARS_MIN_SESSIONS` completed sessions, a
    repeated or out-of-order date, or a malformed row raises.
    """
    container = payload.get("bars") if isinstance(payload, Mapping) else None
    if not isinstance(container, Mapping) or not container:
        raise BarError("payload must carry a non-empty 'bars' object")

    parsed: dict[str, tuple[Bar, ...]] = {}
    for symbol, rows in container.items():
        if not isinstance(symbol, str) or symbol != symbol.upper() or not symbol:
            raise BarError(f"symbol {symbol!r} must be bare and uppercase")
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            raise BarError(f"bars[{symbol}] must be an array of rows")
        if len(rows) < config.BARS_MIN_SESSIONS:
            raise BarError(
                f"bars[{symbol}] has {len(rows)} sessions, needs {config.BARS_MIN_SESSIONS}"
            )
        bars = tuple(_row(f"bars[{symbol}][{index}]", row) for index, row in enumerate(rows))
        dates = [bar.date for bar in bars]
        if any(later <= earlier for earlier, later in zip(dates, dates[1:], strict=False)):
            raise BarError(f"bars[{symbol}] dates must ascend without duplicates")
        parsed[symbol] = bars
    return dict(sorted(parsed.items()))


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def average_true_range(bars: Sequence[Bar], window: int = config.ATR_WINDOW) -> float | None:
    """Simple mean true range over the last ``window`` sessions.

    True range uses the previous close, so ``window + 1`` bars are required. The
    average (rather than Wilder's smoothing) keeps the number reproducible from the
    stored rows alone. ``None`` means not enough history.
    """
    if window <= 0:
        raise BarError("window must be > 0")
    if len(bars) < window + 1:
        return None
    tail = bars[-(window + 1) :]
    ranges = [
        max(bar.high - bar.low, abs(bar.high - prior.close), abs(bar.low - prior.close))
        for prior, bar in zip(tail, tail[1:], strict=False)
    ]
    return _mean(ranges)


def _baseline_volume(bars: Sequence[Bar], end: int, window: int) -> float | None:
    """Mean volume over ``window`` sessions ending at index ``end``, inclusive."""
    start = end - window + 1
    if start < 0:
        return None
    return _mean([bar.volume for bar in bars[start : end + 1]])


def bullish_order_block(
    bars: Sequence[Bar],
    *,
    lookback: int = config.OB_LOOKBACK,
    impulse: int = config.OB_IMPULSE_CANDLES,
    volume_multiple: float = config.OB_IMPULSE_VOLUME_MULTIPLE,
    volume_window: int = config.RVOL_WINDOW,
    max_age: int = config.OB_MAX_AGE_SESSIONS,
) -> OrderBlock | None:
    """Return the most recent bullish order block, or ``None`` when absent.

    A candidate is a bearish bar (``close < open``) followed by ``impulse``
    consecutive bullish bars whose final close exceeds the highest high of the
    ``lookback`` sessions before it, on impulse mean volume at least
    ``volume_multiple`` times the preceding ``volume_window`` baseline. Only a setup
    whose impulse completed within ``max_age`` sessions counts: a zone the market
    broke out of last quarter is history, not a level a retest trades against.
    Scanning from the newest bar down makes the answer independent of how many
    qualify. The zone is the bearish bar's range.
    """
    if impulse < 1:
        raise BarError("impulse must be >= 1")
    if volume_multiple <= 0:
        raise BarError("volume_multiple must be > 0")
    if max_age < 0:
        raise BarError("max_age must be >= 0")
    if len(bars) < volume_window + impulse + 2:
        return None

    newest_start = len(bars) - impulse - 1
    oldest_start = max(1, len(bars) - impulse - 1 - max_age)
    for start in range(newest_start, oldest_start - 1, -1):
        window_start = max(0, start - lookback)
        swing_high = max(bar.high for bar in bars[window_start:start])
        impulse_bars = bars[start + 1 : start + 1 + impulse]
        if len(impulse_bars) != impulse:
            continue
        base = _baseline_volume(bars, start, volume_window)
        if base is None or base <= 0:
            continue
        ratio = _mean([bar.volume for bar in impulse_bars]) / base
        prior = bars[start]
        if (
            prior.close < prior.open
            and all(bar.close > bar.open for bar in impulse_bars)
            and impulse_bars[-1].close > swing_high
            and ratio >= volume_multiple
        ):
            return OrderBlock(
                low=prior.low,
                high=prior.high,
                formed_on=prior.date,
                broke_above=impulse_bars[-1].close,
                volume_ratio=ratio,
            )
    return None


def relative_volume(bars: Sequence[Bar], window: int = config.RVOL_WINDOW) -> float | None:
    """Latest session's volume over the mean of the ``window`` sessions before it.

    ``None`` means not enough history, which a caller must treat as "no reading"
    rather than "no volume".
    """
    if window <= 0:
        raise BarError("window must be > 0")
    if len(bars) < window + 1:
        return None
    base = _mean([bar.volume for bar in bars[-(window + 1) : -1]])
    if base <= 0:
        return None
    return bars[-1].volume / base


def bar_metrics(bars: Sequence[Bar]) -> dict[str, Any]:
    """One symbol's compact reading, for a verdict that records but does not act.

    Every value is a measurement of the stored sessions, never a judgement about
    them. ``zone_to_close_pct`` is how far the newest close sits above the block's
    top, so a positive number says the retest the entry would wait for has not
    happened yet. ``None`` keeps its meaning here: not enough history to read.
    """
    atr = average_true_range(bars)
    rvol = relative_volume(bars)
    block = bullish_order_block(bars)
    last = bars[-1]
    return {
        "sessions": len(bars),
        "last_session": last.date,
        "close": round(last.close, 2),
        "atr14": None if atr is None else round(atr, 2),
        "atr_pct": None if atr is None else round(atr / last.close * 100, 2),
        "rvol": None if rvol is None else round(rvol, 3),
        "order_block": None
        if block is None
        else {
            "low": round(block.low, 2),
            "high": round(block.high, 2),
            "formed_on": block.formed_on,
            "broke_above": round(block.broke_above, 2),
            "volume_ratio": round(block.volume_ratio, 2),
            "zone_to_close_pct": round((last.close - block.high) / block.high * 100, 2),
        },
    }
