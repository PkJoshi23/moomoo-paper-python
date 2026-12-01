# Integration Handoff — Phase 1 Contracts

Owner: integration engineer. Scope: skeleton + shared contracts only. **No strategy,
universe selection, pipeline, CLI, or fixtures were implemented.**

## Files created (all under `/workspace`)

| File | Purpose |
|------|---------|
| `pyproject.toml` | Project metadata + pytest/ruff/mypy config. No runtime deps. |
| `moomoo_pilot/__init__.py` | Package docstring only (no re-exports). |
| `moomoo_pilot/config.py` | Frozen paper constants + `assert_paper_only()`. |
| `moomoo_pilot/models.py` | `Side`, `OrderType`, `OrderIntent`. |
| `moomoo_pilot/types.py` | `Quote`, `SelectionResult`, `compute_universe_digest`, `UniverseSelector`. |
| `moomoo_pilot/broker.py` | `ExecutionBlocked`, `PaperBroker` protocol, `NonExecutingPaperBroker`. |
| `tests/test_config.py` | Constant values + paper guard fail-closed. |
| `tests/test_models.py` | OrderIntent validation, to_dict JSON round-trip, Quote validation, digest. |
| `tests/test_broker.py` | `place_order` always raises; `dry_run` inspect-only. |

No `requirements-dev.txt` or `.gitignore` were added — they were not in this
phase's owned-path list. Toolchain is assumed preinstalled (see commands).

## Public interfaces (exact)

### `moomoo_pilot.config`
```python
PAPER_TRADING_ONLY: bool = True
UNIVERSE_TOP_N_TURNOVER = 25
UNIVERSE_MIN_PRICE_USD = 5.0
UNIVERSE_MAX_SPREAD_BPS = 10.0
UNIVERSE_MAX_QUOTE_AGE_SECONDS = 30.0
UNIVERSE_MAX_CANDIDATES = 10
ALLOWED_SECURITY_TYPE = "STOCK"

def assert_paper_only() -> None: ...  # RuntimeError if PAPER_TRADING_ONLY is False
```
`assert_paper_only` reads the module global at call time, so live mode fails closed.

### `moomoo_pilot.models`
```python
class Side(Enum):     BUY = "BUY"; SELL = "SELL"
class OrderType(Enum): MARKET = "MARKET"; LIMIT = "LIMIT"

@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Side
    quantity: int
    order_type: OrderType
    limit_price: float | None = None
    reason: str = ""
    strategy_id: str = ""
    universe_digest: str = ""
    paper_only: bool = True

    def to_dict(self) -> dict[str, object]: ...
```
Validation in `__post_init__` (all raise `ValueError`):
- symbol non-empty and uppercase (`symbol.isupper()`)
- quantity is `int` (not `bool`) and `> 0`
- `paper_only is True`
- LIMIT: `limit_price` required, finite, `> 0`
- MARKET: `limit_price` must be `None`

`to_dict()` keys: `symbol, side, quantity, order_type, limit_price, reason,
strategy_id, universe_digest, paper_only`. `side`/`order_type` are string values.
**OrderIntent is an intent only — never sent to a broker by this package.**

### `moomoo_pilot.types`
```python
@dataclass(frozen=True)
class Quote:
    symbol: str
    security_type: str
    is_us_regular_session: bool
    suspended: bool
    price: float
    one_day_dollar_turnover: float
    spread_bps: float
    quote_age_seconds: float
    # validates: symbol non-empty/uppercase; price, one_day_dollar_turnover,
    #           spread_bps, quote_age_seconds finite numbers (bool rejected)

@dataclass(frozen=True)
class SelectionResult:
    shortlist: tuple[Quote, ...]
    candidates: tuple[Quote, ...]
    digest: str

def compute_universe_digest(candidates: Sequence[Quote]) -> str: ...

class UniverseSelector(Protocol):
    def select(self, quotes: Sequence[Quote]) -> SelectionResult: ...
```

`compute_universe_digest`: sha256 hex over
`json.dumps(list_of_dicts, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`.
Each dict has exactly the keys `symbol, one_day_dollar_turnover, price, spread_bps,
quote_age_seconds` (values taken verbatim). List order is preserved (only dict keys
are sorted), so the digest changes with order. Pure function; no selection logic.

### `moomoo_pilot.broker`
```python
class ExecutionBlocked(RuntimeError): ...

class PaperBroker(Protocol):
    def place_order(self, intent: OrderIntent) -> None: ...          # always raises
    def dry_run(self, intent: OrderIntent) -> dict[str, object]: ... # = intent.to_dict()

class NonExecutingPaperBroker:   # the only implementation; stateless
    def place_order(self, intent: OrderIntent) -> None: ...  # raises ExecutionBlocked
    def dry_run(self, intent: OrderIntent) -> dict[str, object]: ...
```
No execution path exists: no network, no state, no side effects.

## SelectionResult semantics (contract the selector must satisfy)
- `shortlist`: ordered, at most `UNIVERSE_TOP_N_TURNOVER` (25) quotes.
- `candidates`: ordered prefix drawn from `shortlist`, at most
  `UNIVERSE_MAX_CANDIDATES` (10), i.e. `candidates == shortlist[:10]` by convention.
- `digest`: MUST equal `compute_universe_digest(candidates)`.
- `SelectionResult` performs NO validation of these invariants; the selector owns them.
  Downstream (pipeline/strategy) may assume them but should not re-derive digest.

## How the strategy engineer should import
```python
from moomoo_pilot import config
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.types import (
    Quote, SelectionResult, UniverseSelector, compute_universe_digest,
)
from moomoo_pilot.broker import ExecutionBlocked, NonExecutingPaperBroker, PaperBroker
```
Run `config.assert_paper_only()` at startup. Build `SelectionResult(shortlist=...,
candidates=..., digest=compute_universe_digest(candidates))`. Set
`OrderIntent.universe_digest` to that digest so intents are traceable to a universe.

## Commands (run from `/workspace`)
```bash
python -m pytest -q   # 23 passed
ruff check .          # All checks passed!
mypy                  # Success: no issues found in 5 source files
```
`pythonpath=["."]` in `[tool.pytest.ini_options]` makes `moomoo_pilot` importable
without installation. `mypy` uses `files=["moomoo_pilot"]` (tests are not type-checked).

## Assumptions / deviations / risks
- **Path layout**: implemented the task's explicit layout `/workspace/moomoo_pilot/...`
  and `tests/test_*.py` (no `src/`). An earlier generic ownership note mentioned
  `src/moomoo_agent/...`; it was ignored in favor of the explicit phase-1 spec.
- `Quote` field order is exactly as specified (positional construction is safe, but
  prefer keyword args).
- No `bool`-as-`int` coercion: `quantity=True`, or passing `bool` for numeric Quote
  fields, is rejected.
- No `.gitignore`/`requirements-dev.txt` created (not in owned list). No git operations.
- Broker is inspect-only; `NonExecutingPaperBroker` is the object to instantiate.
  `PaperBroker` is a `Protocol` (not runtime-checkable).
- `compute_universe_digest` accepts any `Sequence[Quote]` including tuples/lists.
