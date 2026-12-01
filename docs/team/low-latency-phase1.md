# Phase 1 Spec: Local Event-Driven Paper Runtime (OpenD + Replay Harness)

Status: bus, guards, replay harness, and the latency recorder are implemented
and covered by the suite. The live OpenD push adapter was built and tested
against a fake SDK, then removed on 2026-12-01; commit `7c3cb91` holds the last
version of `daemon.py`, `runtime/gateway.py`, and `runtime/normalize.py` along
with their 52 tests. Slice 1d (record a real session, replay it, diff intents)
is therefore not scheduled, and the feed-silence watchdog that only mattered for
a long-running adapter was dropped with it.
Scope: add a local asyncio daemon against the Moomoo OpenD gateway (simulated
account), with a deterministic replay harness and tick-to-trade latency
instrumentation.
The Cloud Agent team keeps its 10-minute schedule and is the only executor,
submitting simulated orders without per-trade approval. The runtime below that
spec remains as a second implementation of the decision core, which is what
makes a replayed session diffable against the gate. Nothing in the current tree
can place an order, so the per-process budget no longer needs a "one executor at
a time" rule.

## 1. Latency budget (honest)

OpenD is a local daemon proxying Moomoo's retail feed over the public internet.
The achievable floor is set by Moomoo's server-side feed and retail order
routing, not by our code.

| Stage | Target |
|---|---|
| Socket arrival -> handler entry | < 1 ms (local process) |
| Handler -> asyncio queue (thread bridge) | < 1 ms |
| Bus -> guardrail checks + intent | < 1 ms |
| Intent -> place_order call issued | < 5 ms |
| End-to-end tick-to-trade | 100 ms - 1 s (feed-bound) |

Millisecond-level execution is out of scope and not achievable on this stack.
The win is event-driven reactivity and token cost (zero LLM calls on the hot
path), not colocation-grade speed.

## 2. Dependencies and environment

- `moomoo-api` pip package (`from moomoo import *`).
- Moomoo OpenD desktop gateway running locally, default `127.0.0.1:11111`.
- Simulated account via `TrdEnv.SIMULATE` (paper account 5829703, market 100).
  `unlock_trade` is required for real trading only; sim does not need it.
- OpenD caps connections at 128; the daemon holds exactly 2 (one quote, one
  trade) for its lifetime.
- New dependency is isolated to `moomoo_pilot/runtime/gateway.py` so the
  existing "no network/clock imports in owned modules" AST tests keep passing
  for everything under `moomoo_pilot/` root modules. Runtime modules live
  under `moomoo_pilot/runtime/` and get their own, narrower import rules
  (network + clock allowed; randomness still banned).

## 3. Module layout

```
moomoo_pilot/
  runtime/
    __init__.py
    clock.py        # Clock protocol: now_ns(). LiveClock (time.perf_counter_ns),
                    # ReplayClock (mapped from recorded wall timestamps)
    events.py       # __slots__ dataclasses: Tick, OrderBookSnap, OrderUpdate,
                    # FillEvent, IntentEvent. Pure data, no I/O.
    bus.py          # in-process asyncio pub/sub: Topic enum, subscribe(topic)
                    # -> asyncio.Queue, publish(topic, event). Per-topic FIFO,
                    # bounded queues with drop-oldest for ticks.
    gateway.py      # ONLY module that imports moomoo. OpenD connection
                    # lifecycle, subscribe/unsubscribe, push handlers,
                    # thread -> asyncio bridge, place/cancel/modify order.
    normalize.py    # raw OpenD rows/dicts -> Tick / OrderBookSnap; staleness
                    # filter (> 50 ms local delay) and spread filter (> 10 bps)
                    # at ingestion
    engine.py       # wires bus subscribers: exits on tick trigger, entries on
                    # universe refresh; calls risk checks inline before any
                    # order; owns the run state (positions, blocklists)
    recorder.py     # appends nanosecond-stamped events to the session replay
                    # log (background task, never on the order path)
    replay.py       # reads a replay log, injects events through the same bus
                    # with a ReplayClock; identical engine code, no gateway
    latency.py      # tick-to-trade deltas, p50/p95/p99 over a rolling window
  daemon.py         # entrypoint: `python -m moomoo_pilot.daemon run|replay`
tests/
  test_runtime_clock.py     # ReplayClock monotonic mapping, edge cases
  test_runtime_events.py    # event schemas, normalize filters
  test_runtime_bus.py       # FIFO per topic, bounded drop behavior
  test_runtime_replay.py    # determinism: same log -> identical intents
  test_runtime_latency.py   # percentile math over known deltas
```

Existing modules (`models`, `types`, `risk`, `strategy`, `exit`, `universe`,
`fixtures`) are reused unchanged. `OrderIntent` and `Quote` remain the contract
between engine and gateway. Phase 1 adds no new concepts to them except that
`Quote.quote_age_seconds` is derived from the tick timestamp instead of a
poll timestamp.

## 4. Gateway shape (gateway.py)

Confirmed against moomoo-api 10.12.7208 and the docs at
`https://openapi.moomoo.com/moomoo-api-doc/en/`. Two assumptions from the first
draft of this spec were wrong, and both would have produced a daemon that
silently did nothing:

- **The QUOTE push carries no bid/ask.** `parse_pb_BasicQot` yields `last_price`,
  `open/high/low`, `prev_close_price`, `volume`, `turnover`, `suspension`,
  `price_spread`, `sec_status`. A tick therefore comes from `QuoteMerger`, which
  pairs a last price (QUOTE or TICKER) with the best bid/ask from the ORDER_BOOK
  push and emits only when both halves exist.
- **SIMULATE sends no deal push.** Paper "does not support deals related
  operations, including responding to the transaction push", so
  `TradeDealHandlerBase` is registered nowhere. Fills are derived from the
  `dealt_qty` delta on each order push by `FillTracker`, keyed per order id so a
  replayed push cannot double-fill.

Handlers are registered on the two contexts, and each `set_handler` return code
is checked because a rejected registration would starve a whole feed:

| Context | Handler | Topic |
|---|---|---|
| quote | `StockQuoteHandlerBase` | last price only |
| quote | `TickerHandlerBase` | last price only, filtered to `push_data_type == REALTIME` |
| quote | `OrderBookHandlerBase` | `ORDER_BOOK` + bid/ask |
| trade | `TradeOrderHandlerBase` | `ORDER_UPDATE` + derived `FILL` |

Normalization runs on the OpenD push thread (so `arrive_ns` measures real
arrival), then `loop.call_soon_threadsafe` carries the result onto the asyncio
loop, where the merger and fill tracker mutate state. That keeps both
single-threaded even though OpenD owns several push threads. Bad rows raise
`ValueError` inside the normalizer and are dropped, never retried.

Account reads use the `*_query` names this version actually exposes; there is no
`get_position_list`/`get_account_info`:

- `position_list_query(trd_env=SIMULATE, acc_id=)` -> `code`, `qty`, `cost_price`
- `accinfo_query(trd_env=SIMULATE, acc_id=)` -> `total_assets`
- `order_list_query(trd_env=SIMULATE, acc_id=)` -> today's `trd_side`, giving
  `sold_today` so a mid-day restart keeps the no-same-day-rebuy rule
- `place_order(price, qty, code, trd_side, trd_env=SIMULATE, acc_id=)` -> frame
  with an `order_id` column. Passing `acc_id` matters: without it the SDK
  resolves the account by index, and several paper accounts would resolve
  arbitrarily.

Notes:
- `place_order` is synchronous, so it runs in a thread via `asyncio.to_thread`;
  the latency tracker stamps `sent_ns` immediately after the call returns.
- There is no `cancel_order` on the trade context. Per-order cancel goes
  through `modify_order` with `ModifyOrderOp.CANCEL`, which was the mechanism the
  modify-in-place rule in docs/team/order-lifecycle.md relied on until that rule
  was withdrawn on 2026-12-01.
- `remark` is capped at 64 UTF-8 bytes, which fits `idempotency_key()` exactly
  (sha256 hex). Not wired yet: the engine never stamps the key onto an intent.

## 5. Clock abstraction

All engine code reads time through a `Clock` protocol; nothing calls
`time.*` directly except `LiveClock` and the recorder.

- Live: `LiveClock.now_ns() = time.perf_counter_ns()`; latency deltas are pure
  differences of this counter (monotonic, no NTP jumps).
- Replay: recorded events carry wall-clock `time.time_ns()` from the recording
  machine. `ReplayClock` maps the log's first wall timestamp to replay-local
  zero and advances monotonically in log order; engine behavior depends only
  on relative ordering, so replay is bit-for-bit deterministic.

## 6. Replay format

One gzip-compressed JSONL file per session: `replays/YYYYMMDD-session.jsonl.gz`.

First line is a header, then one event per line, ordered by `ts_ns`.

```json
{"type": "header", "version": 1, "created_wall_ns": 1733030400123456789,
 "universe": ["US.NVDA", "US.AAPL"], "config_digest": "sha256-of-config-snapshot",
 "moomoo_pilot_commit": "abc123"}
{"type": "tick", "ts_ns": 1733030401123456789, "symbol": "US.AAPL",
 "last": 190.23, "bid": 190.22, "ask": 190.25, "volume": 1200, "turnover": 228276.0}
{"type": "order_book", "ts_ns": 1733030401123556789, "symbol": "US.AAPL",
 "bids": [[190.22, 100], [190.21, 300]], "asks": [[190.25, 95], [190.26, 200]]}
{"type": "order_update", "ts_ns": 1733030405123456789, "symbol": "US.AAPL",
 "order_id": "123456", "status": "SUBMITTED", "qty": 5, "dealt_qty": 0, "price": 190.25}
{"type": "fill", "ts_ns": 1733030406123456789, "symbol": "US.AAPL",
 "order_id": "123456", "qty": 5, "avg_price": 190.25}
```

Rules:
- `ts_ns` is the recording machine's `time.time_ns()` at handler entry.
- Replay injects events in file order through the same `bus.py` queues the
  live gateway uses; `gateway.py` is the only component swapped out.
- Unknown `type` values are skipped with a warning, so newer logs stay
  loadable by older replay builds (forward tolerance) while the engine fails
  closed on missing required fields.
- No randomness anywhere: given the same log and config, the emitted intent
  sequence must be identical. `test_runtime_replay.py` asserts this by
  hashing the intent stream.

## 7. Guardrails in the event path

Risk checks stay exactly where they are: `moomoo_pilot/risk.py` functions,
called synchronously and inline by the engine immediately before any
`place_limit`. There is no queue hop between the check and the order, and no
config flag can skip the check. The engine refuses to start if the sim
account id/market cannot be confirmed via `acc_list` with `TrdEnv.SIMULATE`.
All fills and intents are recorded; the Cloud Agent auditor reconciles these
records against the Moomoo paper account on its existing schedule.

## 8. Slice plan and acceptance

| Slice | Deliverable | Acceptance |
|---|---|---|
| 1a | `events.py`, `bus.py`, `clock.py`, `normalize.py` + tests | new unit tests pass; no moomoo import |
| 1b | `replay.py` + recorded-by-hand fixture log | determinism test: identical intent hash across two runs |
| 1c | `gateway.py`, `engine.py`, `recorder.py`, `latency.py`, `daemon.py` | manual live smoke: daemon starts, subscribes, records a session log, places zero or more sim orders under existing guardrails; pytest/ruff/mypy green |
| 1d | record a real session, replay it, diff intents vs live | zero behavioral drift; latency report p50/p95/p99 printed |

Exit criteria for Phase 1: daemon runs a full session on the paper account
within risk limits; replay of that session reproduces the same decisions;
latency histogram published to the console (WebSocket dashboard is Phase 3).

## 9. Verification points

Resolved from the moomoo-api 10.12.7208 source and the official docs, so they no
longer need a live run:

1. QUOTE push columns: no bid/ask (see section 4). Ticks are merged from
   QUOTE/TICKER plus ORDER_BOOK.
2. `place_order` returns `(RET_OK, DataFrame)` with an `order_id` column; the
   3-tuple from the internal `PlaceOrder.unpack_rsp` is wrapped by the public
   method. `trd_env` must be passed per call, and `acc_id` must be explicit.
3. Subscription quota is account-tiered (100/300/1000/2000 symbols per subtype,
   1 unit per symbol per subtype). 25 symbols across QUOTE + TICKER +
   ORDER_BOOK is 75 units, inside the lowest tier.
4. Deal pushes are unavailable on SIMULATE, so fills derive from the order push.
   TICKER is subscribed as well, which is the fine-grained exit trigger;
   backfilled prints (`push_data_type` BYDISCONN/CACHE) are dropped so a
   reconnect cannot trigger on pre-gap prices.

Unanswered, and moot with the adapter removed (slice 1d):

1. Which `MarketState` strings this SDK returns for a US stock in and out of the
   regular session. `MarketState` has no `NORMAL` member, so the engine still
   hardcodes `is_us_regular_session=True`; until the live values are pinned
   down, only run the daemon inside RTH.
2. Real QUOTE versus TICKER push cadence per symbol, and whether the
   `max_tick_age_ms = 50` gate admits enough ticks to drive exits.
3. Whether OpenD restores subscriptions after an auto-reconnect. If it does not,
   the watchdog must re-subscribe rather than keep trading on a dead feed.
4. That `acc_list` shows account 5829703 under `TrdEnv.SIMULATE` for
   `SecurityFirm.FUTUINC`.
