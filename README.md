# Moomoo Pilot

Paper-only US stock trading pilot, event-driven runtime, and monitoring dashboard. Everything runs against Moomoo paper account `5829703` (market `100`). Live trading is prohibited.

The team trades on its own. A managed Cloud Agent running every 10 weekday minutes reconciles the paper account, applies the entry/exit rules below, and submits simulated LIMIT orders through the Moomoo MCP without stopping for approval. That agent is the only executor. The `moomoo_pilot/runtime` package is a second, independent implementation of the same decision core with no broker connection at all, kept so a recorded tick session can be replayed and diffed against what the gate decided. With no second executor there is nothing to coordinate: the 3-order-per-run budget and the no-same-day-rebuy rule are counted in exactly one process, so the old warning about two concurrent executors doubling daily activity no longer applies.

Live dashboard: https://moomoo-pilot-desk-5blzixdtstz.qoder.website

## Local setup

Requires Python 3.12+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
```

Run the deterministic fixture pipeline (inspect-only; reads local fixtures and writes JSON intents, never touches a broker):

```bash
python -m moomoo_pilot.cli --fixture main --output out.json
python -m moomoo_pilot.cli --fixture empty
```

## Reference runtime

Phase 1 spec: `docs/team/low-latency-phase1.md`. The runtime drives the same deterministic core the gate uses, but from an asyncio bus and a virtual clock rather than a snapshot file, which is what lets a recorded session be replayed and diffed against what the gate decided. Honest latency budget for any future adapter: Moomoo's retail feed sets a ~100 ms–1 s floor end-to-end, so the win is event-driven reactivity, not milliseconds.

No broker adapter ships in this tree. The OpenD daemon (`moomoo_pilot.daemon`, `moomoo_pilot/runtime/gateway.py`, `moomoo_pilot/runtime/normalize.py`, plus `moomoo-api`) was removed once the cloud runner became the only executor; commit `7c3cb91` is the last version that has it.

Replay the golden session offline (no broker, no network):

```bash
python -m pytest tests/test_runtime_replay.py
```

Guardrails that hold in the engine:

- Risk checks run inline and synchronously between the decision and the sink; there is no queue hop and no configuration can skip them.
- The engine is pinned to the configured paper account and market and refuses anything else.
- Ticks older than 50 ms, crossed books, and spreads above the gate are ignored.
- Duplicate pushes cannot refire an order; delayed out-of-order fills cannot resurrect a closed position or double-count a buy.
- A closed position that the broker still lists at quantity 0 is dropped before the caps run, so a filled exit never leaves the book looking fuller than it is. A same-day rebuy of that symbol is still blocked by `sold_today`.
- Nothing trades on an unconfirmed session: `SessionGate` pulls the market state and fails closed, so a probe that raises or returns a non-regular state blocks exits and entries alike.
- A recorded session replays byte-for-byte: `tests/replays/stop_session.jsonl` must keep emitting AAPL SELL 94.98, MSFT SELL 109.98, NVDA BUY 120.0 x8.
- Nothing stops on a confirmation prompt: `sim_trade_input_order` and `sim_trade_max_buy_sell` are enabled with `always_allow` on both Moomoo-connected agents, so a scheduled cycle acts and reports instead of asking. What is blocked is the live path, and it is blocked by configuration rather than trust. Every `trading_order_*`, `account_*`, and `crypto_account_*` tool is disabled per tool on both agents, which removes it from model discovery and denies the call. A vault holds only the MCP credential and grants no tool permissions; enforcement lives in each Agent's `mcp_toolset` configs.
- A submitted order cannot be re-priced away from what the gate approved: `sim_trade_modify_order` and `sim_trade_cancel_order` are disabled per tool on the runner (v22), because `gate.py` has no modify path and a re-priced limit used to be constrained only by the prompt. A working order is reported and left alone until it fills or expires. See `docs/team/order-lifecycle.md`.

## Trading rules

**Entry**
- Rank normalized quotes by one-day dollar turnover.
- Keep US regular-session stocks priced at least `$5`, spread at most `10 bps`, quote age at most `30 seconds`, and not suspended.
- Shortlist 25 names; consider at most 10; submit at most 3 BUY LIMIT orders per run.
- Size whole shares up to `$1,000` per order, clamped to between 1 and 100 shares. A name quoted above `$1,000` cannot fit one share inside the notional cap, so it is rejected rather than rounded down.
- Maximum 10 concurrent positions; total assets must stay at or above `$999,500` before a buy.
- No duplicate symbol/share class and no same-day rebuy after a sell.
- `moomoo_pilot.gate` (snapshot schema 2) derives these entries from the snapshot's own quote rows. A BUY intent supplied by the model is rejected whenever the quotes array is present, and `verdict.universe_candidates` reports what the selector actually promoted.
- `verdict.bar_metrics` is measurement, not a rule. For each candidate and held symbol the gate reads `data/bars.json` and records `atr14`, `atr_pct`, `rvol`, and the current order block with its distance from the latest close. No cap reads those numbers, a missing or unreadable bars file reports its own status, and the exit code is the same with or without it.

**Exit**
- Sell the full position when return reaches `-5%` (stop-loss) or `+10%` (take-profit).
- SELL LIMIT only, at most `2%` below the last price, spread at most `50 bps`, quote age at most `30 seconds`.
- Up to 3 sells per run. Sells run first and share the 3-order per-run cap with buys.

## Dashboard

Serve the static dashboard locally:

```bash
python -m http.server 4173 --directory dashboard
```

Open `http://127.0.0.1:4173`. The UI is read-only and exposes no trading controls.

Refresh dashboard data from the Moomoo paper account:

```bash
moomoo auth status --format json
python dashboard/scripts/collect_live.py
```

The collector writes `snapshot.json` and `execution-journal.json` to both `dashboard/data/` and `dashboard/dist/data/`. It requires the Moomoo CLI on `PATH`. `dashboard/dist/` is the publishable site output.

A second collector feeds the gate instead of the panel:

```bash
python dashboard/scripts/collect_bars.py
```

It pulls completed daily sessions for the symbols the snapshot shows and writes `data/bars.json`, which the gate then measures into `verdict.bar_metrics`. The runner clones this repository anonymously, so those bars reach the decision as bytes no model transcribed. The newest session is dropped while it is still forming, because a partial volume reads as a volume collapse to anything comparing it against a baseline.

The hosted live panel does not need the collector. Each cloud paper cycle runs the reporter over the
two files the gate wrote and pastes the result into its own final message:

```bash
python -m moomoo_pilot.live_emit --snapshot /tmp/snapshot.json --verdict /tmp/verdict.json
```

The block carries the cycle's readings under `bars`, one row per symbol with `close`,
`atr_pct`, `rvol` and the order zone collapsed to `[low, high, gap%]`. Names with a live zone
sort first and the section caps at ten rows, so the budget cannot be spent on names that
measured nothing. `live.mjs` unions those rows into `journal.measurements` keyed by symbol
plus cycle, which is what makes the shadow study outlive one session: without the section the
readings die with the sandbox's `/tmp/verdict.json`.

`dashboard/functions/live.mjs` reads those blocks back through the read-only Cloud Agents client and
prefers them over the Storage objects, so the panel stays current with the laptop shut. Storage is
the fallback path the collector above feeds. Exit code `2` prints nothing; the panel then keeps
showing the last readable block.

## Development

```bash
pip install pytest ruff mypy
python -m pytest
ruff check .
mypy
```

Core code lives in `moomoo_pilot/`, tests in `tests/`, and dashboard code in `dashboard/`. Team and deployment details are recorded in `docs/team/team-manifest.json`.
