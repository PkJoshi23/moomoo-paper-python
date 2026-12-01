"""OpenD gateway: the only module that talks to moomoo-api.

The ``moomoo`` import is lazy (inside :func:`_default_sdk`) and the SDK can be
injected through :meth:`Gateway.__init__`, so tests, replay, and every other
runtime module work without the package installed while live runs still use the
real one. Push handlers run on OpenD-managed threads; each handler normalizes
its payload on that thread, then bridges onto the asyncio bus with
``loop.call_soon_threadsafe``. Stateful merging happens inside the callback so
it stays single-threaded even when OpenD delivers from several push threads.
Blocking SDK calls (subscribe, place_order) run in worker threads via
``asyncio.to_thread``.

Field names and return shapes here are confirmed against moomoo-api
10.12.7208 and the docs, which overturned two assumptions carried from the
Phase 1 draft: the QUOTE push carries no bid/ask (ticks come from
:class:`QuoteMerger`), and SIMULATE sends no deal push (fills come from
:class:`FillTracker` reading ``dealt_qty`` deltas off the order push).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterable, Mapping
from typing import Any

from moomoo_pilot import config
from moomoo_pilot.models import OrderIntent, Side
from moomoo_pilot.runtime.bus import Bus, Topic
from moomoo_pilot.runtime.clock import Clock
from moomoo_pilot.runtime.events import OrderBookSnap, OrderUpdate
from moomoo_pilot.runtime.normalize import (
    FillTracker,
    LastPush,
    QuoteMerger,
    normalize_order_book,
    normalize_quote_push,
    normalize_side,
    normalize_symbol,
    normalize_ticker_push,
)
from moomoo_pilot.types import Position


def _state_name(value: object) -> str:
    """Reduce an SDK market-state value to its bare name.

    ``get_market_state`` hands back an enum whose ``str()`` is the dotted form
    (``MARKET_STATE.AFTERNOON``) while the CLI and the cloud MCP report the bare
    name. Stripping the prefix lets one config set describe both paths; an empty
    value becomes ``EMPTY`` so it still reads as closed rather than matching.
    """
    text = str(value).strip().upper()
    return (text.rsplit(".", 1)[-1] or "EMPTY") if text else "EMPTY"


class GatewayError(RuntimeError):
    """Raised when OpenD does not behave as required; never swallowed."""


def _default_sdk() -> Any:
    try:
        import moomoo  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GatewayError(
            "moomoo-api is required for live runs: pip install moomoo-api"
        ) from exc
    return moomoo


def _merge_last(bus: Bus, merger: QuoteMerger, push: LastPush) -> None:
    """Run on the event-loop thread, so the merger never sees two push threads."""
    tick = merger.on_last(push)
    if tick is not None:
        bus.publish(Topic.TICK, tick)


def _merge_book(bus: Bus, merger: QuoteMerger, snap: OrderBookSnap) -> None:
    bus.publish(Topic.ORDER_BOOK, snap)
    tick = merger.on_book(snap)
    if tick is not None:
        bus.publish(Topic.TICK, tick)


def _apply_order(
    bus: Bus, tracker: FillTracker, update: OrderUpdate, side: Side, avg_price: float
) -> None:
    bus.publish(Topic.ORDER_UPDATE, update)
    fill = tracker.on_update(update, side, avg_price)
    if fill is not None:
        bus.publish(Topic.FILL, fill)


def _emit_quote_row(
    loop: asyncio.AbstractEventLoop,
    bus: Bus,
    clock: Clock,
    merger: QuoteMerger,
    row: Mapping[str, Any],
) -> None:
    try:
        push = normalize_quote_push(row, clock)
    except ValueError:
        return
    loop.call_soon_threadsafe(_merge_last, bus, merger, push)


def _emit_ticker_row(
    loop: asyncio.AbstractEventLoop,
    bus: Bus,
    clock: Clock,
    merger: QuoteMerger,
    row: Mapping[str, Any],
) -> None:
    try:
        push = normalize_ticker_push(row, clock)
    except ValueError:
        return
    loop.call_soon_threadsafe(_merge_last, bus, merger, push)


def _emit_book(
    loop: asyncio.AbstractEventLoop,
    bus: Bus,
    clock: Clock,
    merger: QuoteMerger,
    data: Mapping[str, Any],
) -> None:
    try:
        snap = normalize_order_book(data, clock)
    except ValueError:
        return
    loop.call_soon_threadsafe(_merge_book, bus, merger, snap)


def _emit_order_row(
    loop: asyncio.AbstractEventLoop,
    bus: Bus,
    clock: Clock,
    tracker: FillTracker,
    row: Mapping[str, Any],
) -> None:
    """Publish an order push, plus a derived fill when dealt qty increased."""
    try:
        update = OrderUpdate(
            order_id=str(row.get("order_id", "")),
            symbol=normalize_symbol(row.get("code", "")),
            status=str(row.get("order_status", "")),
            qty=float(row.get("qty", 0.0)),
            dealt_qty=float(row.get("dealt_qty", 0.0)),
            price=float(row.get("price", 0.0)),
            ts_ns=clock.now_ns(),
        )
        side = normalize_side(row.get("trd_side", ""))
        avg_price = float(row.get("dealt_avg_price", 0.0))
    except (TypeError, ValueError):
        return
    loop.call_soon_threadsafe(_apply_order, bus, tracker, update, side, avg_price)


class Gateway:
    """OpenD quote/trade connections implementing the engine's OrderSink."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 11111,
        *,
        sdk: Any | None = None,
        acc_id: str = config.PAPER_ACCOUNT_ID,
    ) -> None:
        if not acc_id.isdigit():
            raise ValueError("acc_id must be numeric so place_order stays pinned to it")
        moomoo = sdk if sdk is not None else _default_sdk()
        self._moomoo = moomoo
        self._acc_id = acc_id
        self._merger = QuoteMerger()
        self._fills = FillTracker()
        self._quote_ctx: Any = moomoo.OpenQuoteContext(host=host, port=port)
        self._trade_ctx: Any = moomoo.OpenSecTradeContext(
            filter_trdmarket=moomoo.TrdMarket.US,
            host=host,
            port=port,
            security_firm=moomoo.SecurityFirm.FUTUINC,
        )

    def confirm_simulate_account(self, account_id: str) -> None:
        """Fail closed unless acc_list shows ``account_id`` in a SIMULATE env."""
        ret, data = self._trade_ctx.get_acc_list()
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"acc_list failed: {data}")
        for row in data.itertuples():
            acc_id = str(getattr(row, "acc_id", ""))
            trd_env = str(getattr(row, "trd_env", "")).upper()
            if acc_id == account_id and "SIMULATE" in trd_env:
                return
        raise GatewayError(f"paper account {account_id} not found in SIMULATE environment")

    def load_positions(self, account_id: str) -> dict[str, Position]:
        """Load current SIMULATE positions, keyed by bare symbol (``AAPL``).

        moomoo-api exposes the account reads as ``*_query`` methods; there is
        no ``get_position_list`` in 10.12.7208, so the name matters here.
        """
        ret, data = self._trade_ctx.position_list_query(
            trd_env=self._moomoo.TrdEnv.SIMULATE,
            acc_id=int(account_id),
        )
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"position_list_query failed: {data}")
        positions: dict[str, Position] = {}
        for row in data.itertuples():
            code = str(getattr(row, "code", ""))
            qty = float(getattr(row, "qty", 0.0))
            cost = float(getattr(row, "cost_price", 0.0))
            if qty <= 0 or cost <= 0:
                continue
            symbol = code.split(".")[-1]
            positions[symbol] = Position(
                symbol=symbol,
                quantity=int(qty),
                average_cost=cost,
                last_price=cost,
            )
        return positions

    def load_total_assets(self) -> float:
        """Read the paper account's total assets, so risk sees real numbers."""
        ret, data = self._trade_ctx.accinfo_query(
            trd_env=self._moomoo.TrdEnv.SIMULATE,
            acc_id=int(self._acc_id),
        )
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"accinfo_query failed: {data}")
        try:
            value = float(data["total_assets"].iloc[0])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError) as exc:
            raise GatewayError(f"accinfo_query returned no total_assets: {data}") from exc
        if not math.isfinite(value) or value < 0:
            raise GatewayError(f"accinfo_query returned an unusable total_assets: {value}")
        return value

    def load_sold_today(self) -> tuple[str, ...]:
        """Symbols with a SELL order on the paper account today.

        The engine uses this to keep the no-same-day-rebuy rule across a
        daemon restart; ``order_list_query`` covers today's orders only.
        """
        ret, data = self._trade_ctx.order_list_query(
            trd_env=self._moomoo.TrdEnv.SIMULATE,
            acc_id=int(self._acc_id),
        )
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"order_list_query failed: {data}")
        sold: set[str] = set()
        for row in data.itertuples():
            if not str(getattr(row, "trd_side", "")).upper().startswith("SELL"):
                continue
            try:
                sold.add(normalize_symbol(getattr(row, "code", "")))
            except ValueError:
                continue
        return tuple(sorted(sold))

    def load_market_state(self, codes: tuple[str, ...] = ("US.AAPL", "US.SPY")) -> str:
        """Pull the US session state, because no quote push carries it.

        Two reference symbols are queried so one halted listing cannot decide
        the session for the whole engine. All rows must agree; disagreement
        returns a ``MIXED(...)`` string that is deliberately outside
        :data:`moomoo_pilot.config.US_REGULAR_SESSION_STATES`, so a confused
        feed reads as closed rather than open.
        """
        ret, data = self._quote_ctx.get_market_state(list(codes))
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"get_market_state failed: {data}")
        try:
            rows = list(data["market_state"])
        except (KeyError, TypeError) as exc:
            raise GatewayError(f"get_market_state returned no market_state: {data}") from exc
        states = [_state_name(value) for value in rows]
        if not states:
            raise GatewayError(f"get_market_state returned no rows for {codes}")
        if len(set(states)) != 1:
            return f"MIXED({','.join(states)})"
        return states[0]

    def register_handlers(self, loop: asyncio.AbstractEventLoop, bus: Bus, clock: Clock) -> None:
        """Register every push handler, failing closed if OpenD rejects one.

        ``set_handler`` selects the slot by handler type, so quote, ticker, and
        book handlers coexist on one context. A rejected registration would
        silently starve a whole feed, so each return code is checked.
        """
        moomoo = self._moomoo
        merger = self._merger
        fills = self._fills

        class QuoteHandler(moomoo.StockQuoteHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    for row in data.to_dict("records"):
                        _emit_quote_row(loop, bus, clock, merger, row)
                return ret, data

        class TickerHandler(moomoo.TickerHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    for row in data.to_dict("records"):
                        _emit_ticker_row(loop, bus, clock, merger, row)
                return ret, data

        class BookHandler(moomoo.OrderBookHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    _emit_book(loop, bus, clock, merger, data)
                return ret, data

        class OrderHandler(moomoo.TradeOrderHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    for row in data.to_dict("records"):
                        _emit_order_row(loop, bus, clock, fills, row)
                return ret, data

        for ctx, handler in (
            (self._quote_ctx, QuoteHandler()),
            (self._quote_ctx, TickerHandler()),
            (self._quote_ctx, BookHandler()),
            (self._trade_ctx, OrderHandler()),
        ):
            ret = ctx.set_handler(handler)
            if ret != moomoo.RET_OK:
                raise GatewayError(f"set_handler {type(handler).__name__} rejected: {ret}")

    async def start(self, symbols: Iterable[str], bus: Bus, clock: Clock) -> None:
        """Subscribe to QUOTE, TICKER and ORDER_BOOK pushes for ``symbols``."""
        codes = [f"US.{symbol}" for symbol in symbols]
        if not codes:
            raise ValueError("symbols must be non-empty")
        self.register_handlers(asyncio.get_running_loop(), bus, clock)
        moomoo = self._moomoo
        subtypes = (moomoo.SubType.QUOTE, moomoo.SubType.TICKER, moomoo.SubType.ORDER_BOOK)
        for subtype in subtypes:
            ret, msg = await asyncio.to_thread(self._quote_ctx.subscribe, codes, [subtype])
            if ret != moomoo.RET_OK:
                raise GatewayError(f"subscribe {subtype} failed: {msg}")

    async def place(self, intent: OrderIntent) -> str:
        """Place one LIMIT order on the SIMULATE account; returns the order id."""
        if intent.limit_price is None:
            raise GatewayError("LIMIT intent requires a limit_price")
        side = self._moomoo.TrdSide.BUY if intent.side is Side.BUY else self._moomoo.TrdSide.SELL
        limit_price = float(intent.limit_price)
        acc_id = int(self._acc_id)

        def _place() -> Any:
            return self._trade_ctx.place_order(
                price=limit_price,
                qty=int(intent.quantity),
                code=f"US.{intent.symbol}",
                trd_side=side,
                trd_env=self._moomoo.TrdEnv.SIMULATE,
                # Without acc_id the SDK picks the account by index, and a
                # paper list of more than one would resolve arbitrarily.
                acc_id=acc_id,
            )

        ret, data = await asyncio.to_thread(_place)
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"place_order failed: {data}")
        try:
            return str(data["order_id"].iloc[0])
        except (KeyError, IndexError, AttributeError, TypeError) as exc:
            raise GatewayError(f"place_order returned no order id: {data}") from exc

    def close(self) -> None:
        try:
            self._quote_ctx.close()
        finally:
            self._trade_ctx.close()
