"""Local, moomoo-shaped fixture loader (no network).

Fixtures live beside this module in ``moomoo_pilot/fixtures/`` as JSON objects::

    {
      "quotes": [
        {
          "symbol": "AAPL",
          "security_type": "STOCK",
          "is_us_regular_session": true,
          "suspended": false,
          "price": 190.2,
          "one_day_dollar_turnover": 8500000000.0,
          "spread_bps": 1.5,
          "quote_age_seconds": 10.0,
          "sma20": 175.0
        }
      ]
    }

The shape mirrors a normalized moomoo ``quote_market_snapshot`` /
``quote_stock_screen`` / ``quote_stock_basicinfo`` / ``quote_market_state``
row set that has already been flattened into the :class:`Quote` contract, with
the coordinator-computed 20-day SMA attached. Every row is validated by
:class:`moomoo_pilot.types.Quote`. Nothing here performs I/O beyond reading a
local JSON file; there is no network, MCP, time, or randomness.
"""

from __future__ import annotations

import json
from pathlib import Path

from moomoo_pilot.types import Quote

__all__ = ["FIXTURE_DIR", "load_quotes"]

FIXTURE_DIR = Path(__file__).with_name("fixtures")

_REQUIRED_FIELDS = (
    "symbol",
    "security_type",
    "is_us_regular_session",
    "suspended",
    "price",
    "one_day_dollar_turnover",
    "spread_bps",
    "quote_age_seconds",
    "sma20",
)


def _require_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _require_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _quote_from_row(row: object) -> Quote:
    if not isinstance(row, dict):
        raise ValueError("each quote row must be a JSON object")
    mapping: dict[object, object] = row
    missing = [key for key in _REQUIRED_FIELDS if key not in mapping]
    if missing:
        raise ValueError(f"quote row is missing required fields: {', '.join(missing)}")

    def field(key: str) -> object:
        return mapping[key]

    return Quote(
        symbol=_require_str(field("symbol"), "symbol"),
        security_type=_require_str(field("security_type"), "security_type"),
        is_us_regular_session=_require_bool(
            field("is_us_regular_session"), "is_us_regular_session"
        ),
        suspended=_require_bool(field("suspended"), "suspended"),
        price=_require_number(field("price"), "price"),
        one_day_dollar_turnover=_require_number(
            field("one_day_dollar_turnover"), "one_day_dollar_turnover"
        ),
        spread_bps=_require_number(field("spread_bps"), "spread_bps"),
        quote_age_seconds=_require_number(field("quote_age_seconds"), "quote_age_seconds"),
        sma20=_require_number(field("sma20"), "sma20"),
    )


def _validate_name(name: str) -> None:
    if not name or not all(ch.isalnum() or ch in "_-" for ch in name):
        raise ValueError(f"invalid fixture name: {name!r}")


def load_quotes(name: str) -> list[Quote]:
    """Load and validate the named fixture into a list of :class:`Quote`.

    Args:
        name: Fixture stem (``"main"`` loads ``fixtures/main.json``). Only
            alphanumerics, ``_`` and ``-`` are accepted so the loader can never
            escape the fixtures directory.

    Raises:
        ValueError: if the name is invalid, the JSON shape is wrong, or a row
            fails :class:`Quote` validation.
        FileNotFoundError: if the fixture file does not exist.
    """
    _validate_name(name)
    path = FIXTURE_DIR / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    raw_quotes = data.get("quotes")
    if not isinstance(raw_quotes, list):
        raise ValueError(f"{path.name} must contain a 'quotes' list")
    return [_quote_from_row(row) for row in raw_quotes]
