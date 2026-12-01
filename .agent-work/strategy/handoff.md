# Strategy Handoff — Phase 2: Universe Selector v1 + Fixture Strategy + Pipeline

Owner: strategy engineer. **Paper-only.** Nothing here calls moomoo MCP, any
network API, or any live trading tool, and no order is ever placed. Intents are
data only. No Phase-1 file was modified.

## Files created

| File | Purpose |
|------|---------|
| `moomoo_pilot/universe.py` | `UniverseSelectorV1.select()` — deterministic v1 selector. |
| `moomoo_pilot/fixtures.py` | Local JSON fixture loader → validated `Quote` objects (no network). |
| `moomoo_pilot/fixtures/main.json` | 32-row fixture exercising every filter + ordering. |
| `moomoo_pilot/fixtures/empty.json` | 7 rows, all filtered out → empty universe (no-trade path). |
| `moomoo_pilot/fixtures/tie.json` | 3 rows, focused turnover-tie ordering check. |
| `moomoo_pilot/strategy.py` | `evaluate()` — deterministic, intent-only BUY-limit strategy. |
| `moomoo_pilot/pipeline.py` | `run_pilot()` — guard → fixture → **selector first** → strategy → dict. |
| `moomoo_pilot/cli.py` | `python -m moomoo_pilot.cli --fixture … --output …`. |
| `tests/test_universe.py` | Selector filter/ordering/determinism/purity tests. |
| `tests/test_strategy.py` | Strategy sizing/metadata/no-execution tests. |
| `tests/test_pipeline.py` | Pipeline/CLI/determinism/selector-before-strategy tests. |
| `.agent-work/strategy/pilot-output.json` | `main` fixture pipeline output. |
| `.agent-work/strategy/pilot-empty.json` | `empty` fixture pipeline output. |

## Algorithm implemented (exactly)

`UniverseSelectorV1.select(quotes)`:

1. Eligibility predicate — **all** must hold, never relaxed:
   - `is_us_regular_session is True`
   - `security_type == config.ALLOWED_SECURITY_TYPE` (`"STOCK"`)
   - `suspended is False`
   - `price >= config.UNIVERSE_MIN_PRICE_USD` (5.0, inclusive)
   - `spread_bps <= config.UNIVERSE_MAX_SPREAD_BPS` (10.0, inclusive)
   - `0.0 <= quote_age_seconds <= config.UNIVERSE_MAX_QUOTE_AGE_SECONDS` (30.0, inclusive)
2. Rank eligible with a single `sorted(key=(-one_day_dollar_turnover, symbol))` →
   turnover DESC, symbol ASC tie-break.
3. `shortlist = ranked[:UNIVERSE_TOP_N_TURNOVER]` (25).
4. `candidates = shortlist[:UNIVERSE_MAX_CANDIDATES]` (10).
5. `digest = compute_universe_digest(candidates)`.
6. Empty/all-filtered → `SelectionResult((), (), compute_universe_digest([]))`. No padding.

Pure: no clock, randomness, network, or input mutation. Digest is a stable
sha256 over canonical JSON of `candidates`.

### One deliberate extra guard (documented)

The Phase-1 `Quote` carries a precomputed `quote_age_seconds`, not an
`as_of` timestamp, so a *future* quote can only be expressed as a **negative**
age. The top-level contract says "reject missing or future timestamps", so the
selector adds `quote_age_seconds >= 0.0`. This is **stricter**, not a relaxed
filter: an age of `0.0` (now) is accepted; only negative ages are rejected. This
is the only predicate beyond the six bullets listed as the "exact algorithm",
and it is present because the acceptance tests require future-quote rejection.

## Strategy (`strategy.evaluate`)

- Empty `candidates` → `[]` (never calls the selector, never invents symbols).
- Iterates `candidates[:max_intents]` in selector order (default `max_intents=3`):
  - `quantity = min(100, max(1, int(notional_usd // price)))`
  - `side=BUY`, `order_type=LIMIT`, `limit_price=round(price, 2)`
  - `reason=f"rank {i+1} turnover={turnover}"`, `strategy_id="turnover_top_v1"`,
    `universe_digest=selection.digest`, `paper_only=True`
- Purely deterministic; returned intents are **never executed**.

## Pipeline / CLI

- `run_pilot(fixture_name)` → `config.assert_paper_only()` → load fixture →
  `UniverseSelectorV1().select(quotes)` **first** → only if candidates non-empty,
  `evaluate(selection)` → dict.
  - Empty candidates: `intents=[]`, `no_trade=True`,
    `no_trade_reason="universe selector returned no candidates"`.
  - Deterministic: `json.dumps(..., sort_keys=True)` byte-identical across runs.
- `--selector` keyword injection exists only so tests can prove ordering.
- CLI: `python -m moomoo_pilot.cli --fixture main --output <path>` (argparse;
  `--fixture` default `main`, `--output` optional else stdout). Never calls
  `place_order`; the broker is not imported in pipeline/strategy/cli.

## Fixture inventory

`main.json` — 32 quotes (18 eligible, 14 excluded). Exercises all filters:

| Symbol | Excluded by | Notes |
|--------|-------------|-------|
| HOOD | after-hours (`is_us_regular_session=false`) | high turnover 99e9, proves filter precedes ranking |
| RIVN | after-hours | second after-hours row |
| SPY, QQQ | non-STOCK (`ETF`) | |
| SIRI, MULN | suspended | |
| SNDL | price 4.99 (< 5.0) | |
| LCID, MSTR | price 4.5 / 4.0 (< 5.0) | |
| PLTR | spread 10.01 (> 10.0) | |
| NIO, MARA | spread 12.5 / 15.0 (> 10.0) | |
| SOFI | age 30.01 (> 30.0) | |
| FUTR | future (`quote_age_seconds=-5.0`) | negative age |
| INTC & QCOM | — | **both 4.9e9 turnover tie at ranks 10/11**; symbol ASC puts INTC (candidate) ahead of QCOM (shortlist-only) |
| GE | included | price exactly **5.00** (boundary) |
| F | included | spread exactly **10.0** (boundary) |
| T | included | age exactly **30.0** (boundary) |

Eligible 18 → shortlist 18 (between 10 and 25), candidates 10.

`empty.json` — 7 rows, all excluded (after-hours, ETF, suspended, price<5,
spread>10, age>30, future) → zero candidates.

`tie.json` — AAAA(100)/BBBB(100)/CCCC(200) → order `CCCC, AAAA, BBBB`
(symbol-ascending tie-break).

## Selected universe (main fixture)

- Candidates in order (10): **NVDA, AAPL, MSFT, AMZN, GOOGL, META, TSLA, AVGO, AMD, INTC**
- Shortlist: 18 (the 10 above + QCOM, MU, ORCL, CRM, ADBE, GE, F, T)
- Digest: `fa23962f39a904f9b94128d0c038e898af3d7a30696a400f91fa712c4499c44c`
- Empty-fixture digest: `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` (= sha256 of `"[]"`)

## Intents emitted (main fixture, exact)

All `side=BUY`, `order_type=LIMIT`, `paper_only=true`,
`strategy_id=turnover_top_v1`, `universe_digest=fa2396…9c44c`:

| symbol | quantity | limit_price | reason |
|--------|---------:|------------:|--------|
| NVDA | 8 | 120.5 | `rank 1 turnover=9000000000.0` |
| AAPL | 5 | 190.2 | `rank 2 turnover=8500000000.0` |
| MSFT | 2 | 420.1 | `rank 3 turnover=8000000000.0` |

(Full JSON: `.agent-work/strategy/pilot-output.json`.)

## Empty-fixture no-trade proof

`.agent-work/strategy/pilot-empty.json`:
`no_trade=true`, `no_trade_reason="universe selector returned no candidates"`,
`intents=[]`, `candidate_count=0`, `shortlist_size=0`,
`digest=4f53cda1…02b945`.

## Checks run (from `/workspace`)

- `python -m pytest -q` → **61 passed** (23 Phase-1 + 38 new).
- `ruff check .` → **All checks passed!**
- `mypy` → **Success: no issues found in 10 source files**
- Determinism: `python -m moomoo_pilot.cli --fixture main --output …/det-run1.json`
  and `…/det-run2.json`, then `cmp` → identical; both sha256
  `33df10a14a6f9af72d9980237abe3b1adcf1c1761f4e27bca288d707eb577345`
  (also equals `pilot-output.json`). Temp files removed.
- In-process reversed-order determinism: `test_selector_ordering_is_independent_of_input_order`
  and `test_select_is_deterministic_under_input_shuffle` assert identical
  shortlist/candidates/digest.
- Pilot artifacts written:
  - `.agent-work/strategy/pilot-output.json` (main)
  - `.agent-work/strategy/pilot-empty.json` (empty)

Note: `/tmp` writes are sandbox-restricted, so the deterministic `cmp` was run
between two files under `.agent-work/strategy/` (equivalent proof).

## Interface mismatches / risks

1. **Age expressed as `quote_age_seconds`, not timestamps.** The Phase-1 `Quote`
   has no `as_of`/bid/ask/mid; `spread_bps` and `quote_age_seconds` are inputs.
   The selector therefore trusts precomputed spread/age and does not recompute
   `(ask-bid)/mid`. Future quotes are rejected via negative age (see extra guard).
2. **Digest covers candidate values, not full input bytes.** `compute_universe_digest`
   (Phase 1) hashes only candidate rows (`symbol, turnover, price, spread, age`).
   It is stable for identical candidate inputs but does *not* fingerprint the
   rejected rows or full input ordering. Acceptable per the supplied contract.
3. **Path naming.** Ownership text mentioned `.agent-work/strategy-engineer/`, but
   the Phase-2 task explicitly requires `.agent-work/strategy/handoff.md` and
   pilot output there; this handoff follows the explicit Phase-2 instruction.
4. No deviations from the supplied interfaces; no Phase-1 file touched. No git
   operations performed. Nothing was executed; no order was placed.
