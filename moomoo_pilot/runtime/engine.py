"""In-process trading engine for the event-driven runtime.

The engine consumes normalized events and drives the existing deterministic
core: for each usable tick of a held position it runs the exit evaluator, then
enforces the risk checks inline and synchronously before any order reaches the
sink. There is no queue hop between the risk check and the order, and no
configuration can skip the check.

Determinism contract: given the same event stream, initial state, and clock
sequence, the engine emits the identical intent stream. It reads time only
through the injected :class:`Clock`, never touches randomness, and sends orders
through an :class:`OrderSink`. :class:`RecordingSink` implements that protocol
without a broker, so replay exercises the exact code a broker adapter would drive.

The session is the one input that cannot come from the event stream, because no
OpenD push carries a market state. :class:`SessionGate` pulls it from the broker
and fails closed, which keeps the contract intact: replay injects a fixed gate,
a live adapter injects the pull, and the engine code is identical either way.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

from moomoo_pilot import config
from moomoo_pilot.exit import evaluate_exits
from moomoo_pilot.models import OrderIntent, Side
from moomoo_pilot.risk import AccountSnapshot, evaluate_order
from moomoo_pilot.runtime.bus import Bus, BusEvent, Topic
from moomoo_pilot.runtime.clock import Clock
from moomoo_pilot.runtime.events import (
    FillEvent,
    IntentEvent,
    OrderBookSnap,
    OrderUpdate,
    Tick,
    is_stale,
    spread_bps,
)
from moomoo_pilot.runtime.latency import LatencySnapshot, LatencyTracker
from moomoo_pilot.strategy import evaluate as evaluate_entries
from moomoo_pilot.types import Position, Quote
from moomoo_pilot.universe import UniverseSelectorV1

if TYPE_CHECKING:
    from moomoo_pilot.runtime.recorder import Recorder

_INPUT_TOPICS = (Topic.TICK, Topic.ORDER_BOOK, Topic.ORDER_UPDATE, Topic.FILL)


class OrderSink(Protocol):
    """Destination for risk-approved intents.

    :class:`RecordingSink` is the implementation in this tree; a broker adapter
    would supply the other. ``place`` must return a broker order id.
    """

    async def place(self, intent: OrderIntent) -> str: ...


class RecordingSink:
    """OrderSink that records intents without a broker.

    Order ids are deterministic (``<prefix>-0001``...), so replayed sessions
    reproduce byte-identical results.
    """

    def __init__(self, id_prefix: str = "sim") -> None:
        if not id_prefix:
            raise ValueError("id_prefix must be non-empty")
        self._id_prefix = id_prefix
        self.placed: list[OrderIntent] = []
        self.order_ids: list[str] = []

    async def place(self, intent: OrderIntent) -> str:
        self.placed.append(intent)
        order_id = f"{self._id_prefix}-{len(self.placed):04d}"
        self.order_ids.append(order_id)
        return order_id


class EventPump:
    """Drains bus topics into the engine; records everything it sees.

    Replay uses a single drain after the log is injected, and an adapter-driven
    session would run it as a background task fed by pushes. Either way events
    reach the engine through the same queues in the same order, which is what
    makes a recorded session and a pushed one comparable.
    """

    def __init__(
        self,
        bus: Bus,
        engine: Engine,
        recorder: Recorder | None = None,
    ) -> None:
        self._engine = engine
        self._recorder = recorder
        self._queues = {topic: bus.subscribe(topic) for topic in _INPUT_TOPICS}
        self._intent_queue = bus.subscribe(Topic.INTENT)

    async def drain_once(self) -> int:
        """Handle every queued event once; returns the number handled."""
        handled = 0
        for queue in self._queues.values():
            while not queue.empty():
                event = queue.get_nowait()
                if self._recorder is not None:
                    self._recorder.record(event)
                await self._engine.handle(event)
                handled += 1
        while not self._intent_queue.empty():
            intent_event = self._intent_queue.get_nowait()
            if self._recorder is not None:
                self._recorder.record(intent_event)
        return handled

    async def run_forever(self, idle_sleep_s: float = 0.001) -> None:
        """Continuously drain the bus; sleeps briefly when idle."""
        if isinstance(idle_sleep_s, bool) or not isinstance(idle_sleep_s, (int, float)):
            raise ValueError("idle_sleep_s must be a number")
        if idle_sleep_s <= 0:
            raise ValueError("idle_sleep_s must be > 0")
        while True:
            handled = await self.drain_once()
            if handled == 0:
                await asyncio.sleep(float(idle_sleep_s))


@dataclass(frozen=True, slots=True)
class SymbolMeta:
    """Static per-symbol fundamentals needed to build entry quotes."""

    security_type: str = "STOCK"
    one_day_dollar_turnover: float = 0.0
    sma20: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.security_type, str) or not self.security_type:
            raise ValueError("security_type must be a non-empty string")
        if (
            isinstance(self.one_day_dollar_turnover, bool)
            or not isinstance(self.one_day_dollar_turnover, (int, float))
            or not math.isfinite(self.one_day_dollar_turnover)
            or self.one_day_dollar_turnover < 0
        ):
            raise ValueError("one_day_dollar_turnover must be a finite number >= 0")
        if self.sma20 is not None and (
            isinstance(self.sma20, bool)
            or not isinstance(self.sma20, (int, float))
            or not math.isfinite(self.sma20)
            or self.sma20 <= 0
        ):
            raise ValueError("sma20 must be a finite number > 0")


class SessionGate:
    """US regular-session check backed by a pull, because pushes carry no state.

    OpenD's QUOTE, TICKER and ORDER_BOOK rows have no market-state field, and the
    injected :class:`Clock` is monotonic, so neither the event stream nor the
    clock can say whether the regular session is open. This gate asks the broker
    and reuses the answer until it goes stale.

    It fails closed. A probe that raises, returns a value outside
    :data:`moomoo_pilot.config.US_REGULAR_SESSION_STATES`, or has not run yet all
    count as closed, so an unconfirmed session can never place an order. A
    failure is cached for the same window as a success, which keeps a broken
    bridge from being re-queried once per tick. ``max_age_ns=0`` disables the
    cache and asks on every call.

    ``blocked`` counts probes that refused, so a run that traded zero orders
    because the market was shut is distinguishable from one that simply found no
    trigger. Silently doing nothing is the failure mode this whole guard exists
    to remove.
    """

    def __init__(
        self,
        probe: Callable[[], object],
        clock: Clock,
        *,
        max_age_ns: int = int(config.MAX_SESSION_STATE_AGE_SECONDS * 1_000_000_000),
    ) -> None:
        if isinstance(max_age_ns, bool) or max_age_ns < 0:
            raise ValueError("max_age_ns must be an int >= 0")
        self._probe = probe
        self._clock = clock
        self._max_age_ns = max_age_ns
        self._open = False
        self._state = "UNPROBED"
        self._checked_ns: int | None = None
        self.blocked = 0

    @property
    def state(self) -> str:
        """Last state the gate observed, as reported by the probe."""
        return self._state

    def is_open(self) -> bool:
        now = self._clock.now_ns()
        if self._checked_ns is not None and now - self._checked_ns < self._max_age_ns:
            return self._open
        self._checked_ns = now
        try:
            raw = self._probe()
        except Exception:
            self._open = False
            self._state = "PROBE_FAILED"
            self.blocked += 1
            return False
        self._state = str(raw)
        self._open = self._state in config.US_REGULAR_SESSION_STATES
        if not self._open:
            self.blocked += 1
        return self._open


class Engine:
    """Deterministic event-driven paper-trading engine."""

    def __init__(
        self,
        *,
        bus: Bus,
        clock: Clock,
        sink: OrderSink,
        session: SessionGate,
        total_assets: float,
        account_id: str = config.PAPER_ACCOUNT_ID,
        market_id: int = config.PAPER_MARKET_ID,
        positions: Mapping[str, Position] | None = None,
        sold_today: Iterable[str] = (),
        symbol_meta: Mapping[str, SymbolMeta] | None = None,
        max_orders_per_run: int = config.MAX_TOTAL_ORDERS_PER_RUN,
        max_tick_age_ms: float = 50.0,
        max_spread_bps: float = config.UNIVERSE_MAX_SPREAD_BPS,
    ) -> None:
        config.assert_paper_only()
        if not isinstance(session, SessionGate):
            raise ValueError("session must be a SessionGate, so the guard cannot be omitted")
        if account_id != config.PAPER_ACCOUNT_ID:
            raise ValueError("engine is pinned to the configured paper account")
        if market_id != config.PAPER_MARKET_ID:
            raise ValueError("engine is pinned to the configured paper market")
        if (
            isinstance(total_assets, bool)
            or not isinstance(total_assets, (int, float))
            or not math.isfinite(total_assets)
            or total_assets < 0
        ):
            raise ValueError("total_assets must be a finite number >= 0")
        if isinstance(max_orders_per_run, bool) or not isinstance(max_orders_per_run, int):
            raise ValueError("max_orders_per_run must be an int")
        if max_orders_per_run < 1:
            raise ValueError("max_orders_per_run must be >= 1")
        if isinstance(max_tick_age_ms, bool) or not isinstance(
            max_tick_age_ms, (int, float)
        ) or not math.isfinite(max_tick_age_ms) or max_tick_age_ms <= 0:
            raise ValueError("max_tick_age_ms must be a finite number > 0")
        self._bus = bus
        self._clock = clock
        self._sink = sink
        self._session = session
        self._account_id = account_id
        self._market_id = market_id
        self._total_assets = float(total_assets)
        self._max_orders_per_run = max_orders_per_run
        self._max_tick_age_ms = float(max_tick_age_ms)
        self._max_spread_bps = float(max_spread_bps)

        self._positions: dict[str, Position] = dict(positions or {})
        for symbol, position in self._positions.items():
            if symbol != position.symbol:
                raise ValueError(f"position key {symbol!r} does not match {position.symbol!r}")
        self._sold_today: set[str] = set(sold_today)
        self._submitted: set[str] = set()
        self._symbol_meta = dict(symbol_meta or {})
        self._ticks: dict[str, Tick] = {}
        self._books: dict[str, OrderBookSnap] = {}
        self._orders: dict[str, OrderUpdate] = {}
        self._fill_ts: dict[str, int] = {}
        self._orders_this_run = 0
        self._latency = LatencyTracker()

    @property
    def orders_this_run(self) -> int:
        return self._orders_this_run

    @property
    def sink(self) -> OrderSink:
        return self._sink

    @property
    def positions(self) -> Mapping[str, Position]:
        return dict(self._positions)

    def latency_snapshot(self) -> LatencySnapshot:
        return self._latency.snapshot()

    @property
    def account(self) -> AccountSnapshot:
        return AccountSnapshot(
            account_id=self._account_id,
            market_id=self._market_id,
            total_assets=self._total_assets,
            positions=tuple(self._positions.values()),
        )

    async def handle(self, event: BusEvent) -> None:
        """Process one bus event (tick, book, order update, or fill)."""
        if isinstance(event, Tick):
            await self._on_tick(event)
        elif isinstance(event, OrderBookSnap):
            self._on_book(event)
        elif isinstance(event, OrderUpdate):
            self._orders[event.order_id] = event
        elif isinstance(event, FillEvent):
            self._on_fill(event)
        else:
            raise TypeError(f"unsupported event: {type(event).__name__}")

    def _on_book(self, snap: OrderBookSnap) -> None:
        if snap.bids and snap.asks:
            self._books[snap.symbol] = snap

    def _usable(self, tick: Tick) -> bool:
        if not self._session.is_open():
            return False
        if is_stale(tick.arrive_ns, self._clock.now_ns(), self._max_tick_age_ms):
            return False
        if tick.bid <= 0 or tick.ask < tick.bid:
            return False
        return spread_bps(tick.bid, tick.ask) <= self._max_spread_bps

    async def _on_tick(self, tick: Tick) -> None:
        self._ticks[tick.symbol] = tick
        position = self._positions.get(tick.symbol)
        if position is not None:
            self._positions[tick.symbol] = replace(position, last_price=tick.last)
        if position is None or not self._usable(tick):
            return
        remaining = self._max_orders_per_run - self._orders_this_run
        if remaining <= 0:
            return
        quote = self._exit_quote(tick)
        for intent in evaluate_exits([position], [quote], max_intents=remaining):
            if intent.symbol in self._submitted:
                continue
            decision = evaluate_order(
                intent,
                self.account,
                orders_this_run=self._orders_this_run,
            )
            if not decision.allowed:
                continue
            await self._place(intent, tick.arrive_ns)

    def _quote_age_seconds(self, tick: Tick) -> float:
        return max(0.0, (self._clock.now_ns() - tick.arrive_ns) / 1_000_000_000.0)

    def _exit_quote(self, tick: Tick) -> Quote:
        return Quote(
            symbol=tick.symbol,
            security_type="STOCK",
            is_us_regular_session=self._session.is_open(),
            suspended=False,
            price=tick.last,
            one_day_dollar_turnover=0.0,
            spread_bps=spread_bps(tick.bid, tick.ask),
            quote_age_seconds=self._quote_age_seconds(tick),
            bid=tick.bid,
        )

    def _entry_quote(self, tick: Tick, meta: SymbolMeta) -> Quote:
        return Quote(
            symbol=tick.symbol,
            security_type=meta.security_type,
            is_us_regular_session=self._session.is_open(),
            suspended=False,
            price=tick.last,
            one_day_dollar_turnover=meta.one_day_dollar_turnover,
            spread_bps=spread_bps(tick.bid, tick.ask),
            quote_age_seconds=self._quote_age_seconds(tick),
            sma20=meta.sma20,
        )

    async def refresh_universe(self) -> list[OrderIntent]:
        """Run one entry pass over tracked symbols that have usable ticks.

        The selector and strategy run unchanged; each intent passes the same
        inline risk checks as exits. Returns the intents that were placed.
        """
        quotes = [
            self._entry_quote(tick, self._symbol_meta[symbol])
            for symbol, tick in self._ticks.items()
            if symbol in self._symbol_meta and self._usable(tick)
        ]
        if not quotes:
            return []
        selection = UniverseSelectorV1().select(quotes)
        placed: list[OrderIntent] = []
        for intent in evaluate_entries(selection):
            if self._orders_this_run >= self._max_orders_per_run:
                break
            if intent.symbol in self._submitted:
                continue
            decision = evaluate_order(
                intent,
                self.account,
                submitted_symbols=tuple(self._submitted),
                sold_today=tuple(self._sold_today),
                orders_this_run=self._orders_this_run,
            )
            if not decision.allowed:
                continue
            tick = self._ticks[intent.symbol]
            await self._place(intent, tick.arrive_ns)
            placed.append(intent)
        return placed

    async def _place(self, intent: OrderIntent, tick_arrive_ns: int) -> None:
        decided_ns = self._clock.now_ns()
        await self._sink.place(intent)
        sent_ns = self._clock.now_ns()
        self._latency.record(tick_arrive_ns, sent_ns)
        self._orders_this_run += 1
        self._submitted.add(intent.symbol)
        if intent.side is Side.SELL:
            self._sold_today.add(intent.symbol)
        self._bus.publish(
            Topic.INTENT,
            IntentEvent(intent=intent, tick_arrive_ns=tick_arrive_ns, decided_ns=decided_ns),
        )

    def _on_fill(self, fill: FillEvent) -> None:
        # Push delivery can duplicate and reorder; applies must stay ordered per
        # order id or a delayed older fill could resurrect a closed position.
        last_ts = self._fill_ts.get(fill.order_id)
        if last_ts is not None and fill.ts_ns < last_ts:
            return
        self._fill_ts[fill.order_id] = fill.ts_ns
        filled_qty = int(fill.qty)
        if filled_qty <= 0:
            return
        position = self._positions.get(fill.symbol)
        if fill.side is Side.SELL:
            if position is None:
                return
            remaining = position.quantity - filled_qty
            if remaining > 0:
                self._positions[fill.symbol] = replace(position, quantity=remaining)
            else:
                del self._positions[fill.symbol]
        elif position is None:
            self._positions[fill.symbol] = Position(
                symbol=fill.symbol,
                quantity=filled_qty,
                average_cost=fill.avg_price,
                last_price=fill.avg_price,
            )
        else:
            total_qty = position.quantity + filled_qty
            total_cost = position.average_cost * position.quantity + fill.avg_price * filled_qty
            self._positions[fill.symbol] = replace(
                position,
                quantity=total_qty,
                average_cost=total_cost / total_qty,
            )
