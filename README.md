# Moomoo Pilot

Paper-only US stock trading pilot, event-driven runtime, and monitoring dashboard. Everything runs against Moomoo paper account `5829703` (market `100`). Live trading is prohibited.

Execution lives in one place: the local in-process runtime (`moomoo_pilot.daemon`), which subscribes to a local Moomoo OpenD gateway and submits simulated LIMIT orders only after the risk checks pass inline, synchronously, immediately before each order. The managed Cloud Agent is a **read-only auditor**: it reads account state, positions, and order history to verify behavior and feed the dashboard, and it never submits, modifies, or cancels orders.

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
- The Cloud Agent's read-only status is enforced by configuration, not trust: `sim_trade_input_order`, `sim_trade_modify_order`, `sim_trade_cancel_order`, and `sim_trade_max_buy_sell` are disabled per tool on both Moomoo-connected agents, so they never reach the model. The vault binding holds only the MCP credential and grants no tool permissions.

## Trading rules

**Entry**
- Rank normalized quotes by one-day dollar turnover.
- Keep US regular-session stocks priced at least `$5`, spread at most `10 bps`, quote age at most `30 seconds`, and not suspended.
- Shortlist 25 names; consider at most 10; submit at most 3 BUY LIMIT orders per run.
- Size whole shares up to `$1,000` per order, capped at 100 shares.
- Maximum 10 concurrent positions; total assets must stay at or above `$999,500` before a buy.
- No duplicate symbol/share class and no same-day rebuy after a sell.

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

## Development

```bash
pip install pytest ruff mypy
python -m pytest
ruff check .
mypy
```

Core code lives in `moomoo_pilot/`, tests in `tests/`, and dashboard code in `dashboard/`. Team and deployment details are recorded in `docs/team/team-manifest.json`.
