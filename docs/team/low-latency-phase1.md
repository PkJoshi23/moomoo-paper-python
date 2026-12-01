# Phase 1 Spec: Local Event-Driven Paper Runtime (OpenD + Replay Harness)

Status: implemented for the bus, guards, replay harness, and latency recorder; the
live OpenD recording slice is still pending.
Scope: add a local asyncio daemon against the Moomoo OpenD gateway (simulated
account), with a deterministic replay harness and tick-to-trade latency
instrumentation.
The Cloud Agent team keeps its 10-minute schedule and stays the autonomous
executor, submitting simulated orders without per-trade approval. This daemon is an
alternative lower-latency path rather than a replacement. Run only one executor
against account 5829703 at a time, since the per-run order budget is counted per
process.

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

## 4. Gateway code shape (gateway.py)

Confirmed against the moomoo-api docs (openapi.moomoo.com). Handlers run on an
OpenD-managed push thread, so the bridge is `loop.call_soon_threadsafe`.

```python
class _QuoteHandler(StockQuoteHandlerBase):
    def __init__(self, loop, bus, clock, recorder):
        self._loop, self._bus, self._clock, self._rec = loop, bus, clock, recorder

    def on_recv_rsp(self, rsp_pb):
        ret, data = super().on_recv_rsp(rsp_pb)
        if ret == RET_OK:
            # data: one row per symbol (last/bid/ask/volume/turnover/update time)
            for row in data.itertuples():
                tick = Tick(symbol=row.code, last=row.last_price,
                            bid=row.bid_price, ask=row.ask_price,
                            arrive_ns=self._clock.now_ns())
                self._loop.call_soon_threadsafe(
                    lambda t=tick: self._bus.publish(Topic.TICK, t))
                self._rec.record(tick)          # background write, off hot path
        return ret, data

class Gateway:
    def __init__(self, host="127.0.0.1", port=11111):
        self.qctx = OpenQuoteContext(host=host, port=port)
        self.tctx = OpenSecTradeContext(filter_trdmarket=TrdMarket.US,
                                        host=host, port=port,
                                        security_firm=SecurityFirm.FUTUINC)

    async def start(self, symbols, bus, clock, recorder):
        self.qctx.set_handler(_QuoteHandler(asyncio.get_running_loop(), bus, clock, recorder))
        await asyncio.to_thread(self.qctx.subscribe, symbols, [SubType.QUOTE])
        # SubType.ORDER_BOOK and SubType.TICKER added in slice 1c after
        # subscription-quota checks (see Verification points)

    async def place_limit(self, intent) -> str:
        ret, data = await asyncio.to_thread(
            self.tctx.place_order,
            price=float(intent.limit_price), qty=int(intent.quantity),
            code=intent.symbol, trd_side=TrdSide.BUY if intent.side is Side.BUY else TrdSide.SELL,
            trd_env=TrdEnv.SIMULATE,
        )
        if ret != RET_OK:
            raise GatewayError(str(data))
        return str(data["order_id"][0])   # confirm exact key on first live run
```

Notes:
- `place_order` is synchronous, so it runs in a thread via `asyncio.to_thread`;
  the intent already carries `metrics["tick_arrive_ns"]`, and `latency.py`
  stamps `sent_ns` immediately before this call.
- Order updates and fills: `TradeOrderHandlerBase` / `TradeDealHandlerBase` on
  the trade context, same bridge pattern, published to `Topic.ORDER_UPDATE` /
  `Topic.FILL` for the engine's state machine and the recorder.
- Modification/cancel map to `modify_order` / `cancel_order` with the same
  invariants as docs/team/order-lifecycle.md (modify-in-place only).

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

## 9. Verification points (confirm on first live run)

1. Exact column names of the QUOTE push DataFrame (used `last_price`,
   `bid_price`, `ask_price`, `code` above; verify against live data).
2. `place_order` return frame key for the order id, and whether `trd_env`
   must be passed per call or is implied by the sim account selection.
3. Subscription quota: number of symbols allowed for `SubType.QUOTE`,
   `SubType.ORDER_BOOK`, `SubType.TICKER` under the current market-data
   permission; whether 25 symbols fit all three subtypes.
4. QUOTE push cadence per symbol (docs imply multi-second snapshot pushes);
   if too coarse for exits, promote `SubType.TICKER` prints to be the
   primary exit trigger in slice 1c.
5. OpenD reconnect behavior and whether `acc_list` confirms account 5829703
   under `TrdEnv.SIMULATE`.
