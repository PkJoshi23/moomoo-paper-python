# Order Lifecycle: Stale Orders Are Reported, Never Touched

Decision record for how unfilled paper orders are managed across the 10-minute
run cycle. Applies to the managed Cloud Agent runs against Moomoo paper account
5829703 (market 100) only. Live trading remains prohibited.

## Current decision: submit-only

An order that is still `SUBMITTED` stays exactly as it was submitted. It is
listed in the run report and otherwise left alone until it fills, is cancelled
by the broker, or the session ends. `sim_trade_modify_order` and
`sim_trade_cancel_order` are disabled per tool on the runner agent
(`agent_00x2l4gun44qojejuieg`, v22), so this is enforced in Agent configuration
rather than by a prompt instruction.

The runner's step 5b still reads today's order history and refreshes each
working symbol, because the numbers are useful: side, limit, quantity, age, and
the open remainder after a partial fill. What changed is that nothing downstream
acts on them.

## Why the re-pricing policy was withdrawn

The policy below ran from 2026-11-30 to 2026-12-01 and had a structural problem:
`moomoo_pilot/gate.py` has no modify path. It approves an order *creation* with a
price band computed from the snapshot the gate actually read, and it never sees a
`modify_order` call. So every re-priced limit was constrained by prose in the
runner prompt (a 0.5% deviation floor, a `$1,000` notional test on BUY, a
`[last × 0.98, last]` band on SELL) rather than by the code that gates every new
order. That is the same class of hole that let order 3129005 open an 11th
position against the 10 cap, and it is the reason the exit and entry paths were
moved into the gate in the first place.

Withdrawing the capability costs fill probability. A BUY limit set 1% under last
when the market runs away will now sit unfilled until it expires, and the next
cycle cannot chase it; the symbol is blocked from a fresh order for the rest of
the day by the same `submitted_today` check that made chasing pointless. Stops
are unaffected: exit intents are re-derived from live quotes every cycle, and a
SELL that missed its band simply re-appears at the new band next run.

## What still holds from the earlier policy

- **No cancel-and-replace.** Cancel plus a new order would mint a second order
  for the same symbol on the same day and make the idempotency key
  (`pt-YYYYMMDD-5829703-SYMBOL-SIDE`) ambiguous about which order is live.
  Disabling cancel removes the option rather than relying on the rule.
- **One open order per symbol per direction per day.** New exit intents are
  suppressed for a symbol with an open SELL, and new buy intents for a symbol
  with an open BUY. This now comes only from the gate's `submitted_today` and
  `sold_today` checks; there is no longer a re-price path that could work around
  them.
- **Partial fills.** A BUY that partially fills leaves the remainder working; the
  filled portion becomes a position on the next reconciliation and the exit rules
  manage it. A SELL that partially fills is reconciled against the held quantity
  before any further exit intent for that symbol.

## Run order

1. Reconcile: read positions and today's order history; classify each open order
   working / partially filled / unknown, and reconcile unknowns before any new
   submission.
2. Exits: hand every held position and quote to the gate and submit only the SELL
   rows it approves. Symbols with an open SELL are already suppressed there.
3. Entries: hand the candidate quotes to the gate and submit only the BUY rows it
   approves, within the remaining per-run budget.

## Evidence

The run report carries a WORKING section listing each still-`SUBMITTED` order with
its side, limit, open quantity, and age, and the same rows reach the hosted panel
through the `orders` array in the gate snapshot that step 12 emits. Re-prices were
never a journal event type, so nothing in `dashboard/` needed changing.

## Superseded policy (2026-11-30 to 2026-12-01)

Re-pricing used `sim_trade_modify_order` on the existing order ID when the order
was `SUBMITTED`, at least 10 minutes old (so never in the cycle that created it),
and deviating from its anchor by more than 0.5%: `|limit - last| / last` for BUY,
`|limit - min(bid, last)| / last` for SELL. BUY moved to current last, skipped
rather than resized when `quantity × new_limit > $1000`. SELL moved to
`round(min(bid, last), 2)` inside `[last × 0.98, last]`. A modify could not change
symbol, side, order type, or quantity, and did not consume the 3-order per-run
budget.
