# Moomoo Pilot

Paper-only US stock trading pilot and monitoring dashboard. The Python package selects candidates and emits order intents; it never places orders. The managed Cloud Agent submits simulated orders to Moomoo paper account `5829703` (market `100`). Live trading is prohibited.

Live dashboard: https://moomoo-pilot-desk-5blzixdtstz.qoder.website

## Local setup

Requires Python 3.12+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
```

Run the deterministic fixture pipeline:

```bash
python -m moomoo_pilot.cli --fixture main --output out.json
python -m moomoo_pilot.cli --fixture empty
```

The CLI is inspect-only. It reads local fixtures and writes JSON intents.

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
