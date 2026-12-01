# Moomoo Pilot

Paper-only US stock trading pilot, event-driven runtime, and monitoring dashboard. Everything runs against Moomoo paper account `5829703` (market `100`). Live trading is prohibited.

The team trades on its own. A managed Cloud Agent running every 10 weekday minutes reconciles the paper account, applies the entry/exit rules below, and submits simulated LIMIT orders through the Moomoo MCP without stopping for approval. The local event-driven runtime (`moomoo_pilot.daemon`) is offline and audit tooling: it needs a local Moomoo OpenD gateway and a machine that stays on, so today it is the record/replay audit path and the second implementation of the same decision core rather than a running executor. Run one path at a time: the 3-order-per-run budget and the no-same-day-rebuy rule are counted per process, so two concurrent executors can double the intended daily activity.

Live dashboard: https://moomoo-pilot-desk-5blzixdtstz.qoder.website

## Local setup

Requires Python 3.12+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
pip install moomoo-api           # only needed for live runtime runs
```

Run the deterministic fixture pipeline (inspect-only; reads local fixtures and writes JSON intents, never touches a broker):

```bash
python -m moomoo_pilot.cli --fixture main --output out.json
python -m moomoo_pilot.cli --fixture empty
```

## Event-driven runtime

Phase 1 spec: `docs/team/low-latency-phase1.md`. The runtime replaces batch CLI polling with persistent OpenD push subscriptions over a bounded in-process asyncio bus. Honest latency budget: Moomoo's retail feed sets a ~100 ms–1 s floor end-to-end; the win is event-driven reactivity, not milliseconds.

Replay a recorded session offline (no broker, no network):

```bash
python -m moomoo_pilot.daemon replay tests/replays/stop_session.jsonl
```

Run live against a local OpenD gateway (paper account only, fail-closed):

```bash
python -m moomoo_pilot.daemon run --universe AAPL,MSFT --minutes 60
```

Guardrails that hold in both modes:

- Risk checks run inline and synchronously between the decision and the order; there is no queue hop and no configuration can skip them.
- The engine is pinned to the configured paper account and market and refuses anything else.
- Ticks older than 50 ms (silent stream stall), crossed books, and spreads above the gate are ignored.
- Duplicate pushes cannot refire an order; delayed out-of-order fills cannot resurrect a closed position or double-count a buy.
- Every session can be recorded to a gzip JSONL log and replayed byte-for-byte deterministically for audit.
- Nothing stops on a confirmation prompt: `sim_trade_input_order`, `sim_trade_modify_order`, `sim_trade_cancel_order`, and `sim_trade_max_buy_sell` are enabled with `always_allow` on both Moomoo-connected agents, so a scheduled cycle acts and reports instead of asking. What is blocked is the live path, and it is blocked by configuration rather than trust. Every `trading_order_*`, `account_*`, and `crypto_account_*` tool is disabled per tool on both agents, which removes it from model discovery and denies the call. A vault holds only the MCP credential and grants no tool permissions; enforcement lives in each Agent's `mcp_toolset` configs.

## Trading rules

**Entry**
- Rank normalized quotes by one-day dollar turnover.
- Keep US regular-session stocks priced at least `$5`, spread at most `10 bps`, quote age at most `30 seconds`, and not suspended.
- Shortlist 25 names; consider at most 10; submit at most 3 BUY LIMIT orders per run.
- Size whole shares up to `$1,000` per order, clamped to between 1 and 100 shares. A name quoted above `$1,000` cannot fit one share inside the notional cap, so it is rejected rather than rounded down.
- Maximum 10 concurrent positions; total assets must stay at or above `$999,500` before a buy.
- No duplicate symbol/share class and no same-day rebuy after a sell.
- `moomoo_pilot.gate` (snapshot schema 2) derives these entries from the snapshot's own quote rows. A BUY intent supplied by the model is rejected whenever the quotes array is present, and `verdict.universe_candidates` reports what the selector actually promoted.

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

The hosted live panel does not need the collector. Each cloud paper cycle runs the reporter over the
two files the gate wrote and pastes the result into its own final message:

```bash
python -m moomoo_pilot.live_emit --snapshot /tmp/snapshot.json --verdict /tmp/verdict.json
```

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
