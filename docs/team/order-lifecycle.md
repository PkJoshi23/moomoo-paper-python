# Order Lifecycle: Stale-Order Re-pricing Policy

Decision record for how unfilled paper orders are managed across the 10-minute
run cycle. Applies to the managed Cloud Agent runs against Moomoo paper account
5829703 (market 100) only. Live trading remains prohibited.

## Problem

Intents are emitted as BUY LIMIT / SELL LIMIT orders once per run. An unfilled
limit order sits in the book while price moves away, and under the standing
rules it still occupies its same-day symbol slot — so capital and order slots
get tied up in unexecuted intents with no recovery path.

## Decision: modify in place, never cancel-and-replace

Re-pricing uses `sim_trade_modify_order` on the existing order ID. Cancel plus
new order is prohibited: it would mint a second order for the same symbol on
the same day and make the idempotency key
(`pt-YYYYMMDD-5829703-SYMBOL-SIDE`) ambiguous about which order is live.

## Trigger conditions

All conditions must hold before a re-price:

1. Order status is SUBMITTED (unfilled, still working).
2. Order age is at least 10 minutes (one full cycle) — never re-price an order
   in the cycle that created it.
3. The limit price deviates from the current anchor by more than 0.5%:
   - BUY: `|limit - last| / last > 0.005`
   - SELL: `|limit - min(bid, last)| / last > 0.005`

The deviation floor prevents churning prices every cycle.

## Re-price targets

- **BUY:** the current last price, but the modify is skipped (never resized)
  when `quantity × new_limit > $1000`. Skipping leaves the original order
  working; the symbol is flagged in the run notes.
- **SELL:** the standard exit band — `round(min(bid, last), 2)`, never above
  last, floored at `last × 0.98`.

## Invariants

A modify must never:

- change symbol, side, or order type;
- change quantity;
- raise a BUY limit more than 0.5% above last in a single modify;
- move a SELL limit outside the exit band;
- convert an exit order into anything other than a full-position exit.

A modified order still occupies its same-day symbol slot and keeps its
original idempotency key. Re-prices do **not** consume the 3-order per-run
budget because nothing new is submitted. New exit intents are suppressed for
any symbol that already has an open SELL order, and new buy intents are
suppressed for any symbol with an open BUY order.

## Partial fills

- **BUY partial fill:** leave the remaining quantity working at its limit; do
  not submit a second buy for the symbol. The filled portion appears as a
  position on the next reconciliation and is managed by the exit rules.
- **SELL partial fill:** before emitting any new exit intent for the symbol,
  reconcile `held quantity` against `open sell quantity` so the combined
  exposure never exceeds the full held position.

## Run order

1. Reconcile: read positions and today's order history; classify each open
   order (working / partially filled / unknown — reconcile unknowns before any
   new submission).
2. Exits: evaluate stops/takes; suppress symbols with open SELLs; re-price
   triggered stale SELLs.
3. Entries: re-price stale BUYs, then evaluate new buys with the remaining
   per-run budget and risk limits.

## Evidence

Every modify is recorded in the run notes with old limit, new limit, trigger
reason, and order ID. The collector surfaces these as journal events so the
dashboard shows re-prices alongside fills.
