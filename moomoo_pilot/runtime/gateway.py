"""OpenD gateway: the only module that talks to moomoo-api.

The ``moomoo`` import is lazy (inside :meth:`Gateway.__init__`) so tests,
replay, and every other runtime module work without the SDK installed. Push
handlers run on OpenD-managed threads; each handler normalizes its payload and
bridges onto the asyncio bus with ``loop.call_soon_threadsafe``. Blocking SDK
calls (subscribe, place_order) run in worker threads via ``asyncio.to_thread``.

Field names and return shapes used here are the documented moomoo-api shapes;
the items flagged in docs/team/low-latency-phase1.md (Verification points) are
asserted defensively and raise :class:`GatewayError` rather than guessing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from moomoo_pilot.models import OrderIntent, Side
from moomoo_pilot.runtime.bus import Bus, Topic
from moomoo_pilot.runtime.clock import Clock
from moomoo_pilot.runtime.events import FillEvent, OrderUpdate, Tick
from moomoo_pilot.runtime.normalize import (
    normalize_order_book,
    normalize_quote_row,
    normalize_symbol,
)
from moomoo_pilot.types import Position


class GatewayError(RuntimeError):
    """Raised when OpenD does not behave as required; never swallowed."""


def _publish_tick(bus: Bus, tick: Tick) -> None:
    bus.publish(Topic.TICK, tick)


def _publish_book(bus: Bus, snap: Any) -> None:
    bus.publish(Topic.ORDER_BOOK, snap)


def _publish_order(bus: Bus, update: OrderUpdate) -> None:
    bus.publish(Topic.ORDER_UPDATE, update)


def _publish_fill(bus: Bus, fill: FillEvent) -> None:
    bus.publish(Topic.FILL, fill)


def _emit_quote(
    loop: asyncio.AbstractEventLoop, bus: Bus, clock: Clock, row: dict[str, Any]
) -> None:
    try:
        tick = normalize_quote_row(row, clock)
    except ValueError:
        return
    loop.call_soon_threadsafe(_publish_tick, bus, tick)


def _emit_book(
    loop: asyncio.AbstractEventLoop, bus: Bus, clock: Clock, data: dict[str, Any]
) -> None:
    try:
        snap = normalize_order_book(data, clock)
    except ValueError:
        return
    loop.call_soon_threadsafe(_publish_book, bus, snap)


def _emit_order_update(
    loop: asyncio.AbstractEventLoop, bus: Bus, clock: Clock, row: dict[str, Any]
) -> None:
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
    except (TypeError, ValueError):
        return
    loop.call_soon_threadsafe(_publish_order, bus, update)


def _emit_fill(
    loop: asyncio.AbstractEventLoop, bus: Bus, clock: Clock, row: dict[str, Any]
) -> None:
    try:
        side = Side.SELL if str(row.get("trd_side", "")).upper().startswith("SELL") else Side.BUY
        fill = FillEvent(
            order_id=str(row.get("order_id", "")),
            symbol=normalize_symbol(row.get("code", "")),
            side=side,
            qty=float(row.get("qty", 0.0)),
            avg_price=float(row.get("price", 0.0)),
            ts_ns=clock.now_ns(),
        )
    except (TypeError, ValueError):
        return
    loop.call_soon_threadsafe(_publish_fill, bus, fill)


class Gateway:
    """OpenD quote/trade connections implementing the engine's OrderSink."""

    def __init__(self, host: str = "127.0.0.1", port: int = 11111) -> None:
        try:
            import moomoo  # type: ignore[import-not-found]
        except ImportError as exc:
            raise GatewayError(
                "moomoo-api is required for live runs: pip install moomoo-api"
            ) from exc
        self._moomoo = moomoo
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
        """Load current SIMULATE positions, keyed by bare symbol (``AAPL``)."""
        ret, data = self._trade_ctx.get_position_list(
            trd_env=self._moomoo.TrdEnv.SIMULATE,
            acc_id=int(account_id),
        )
        if ret != self._moomoo.RET_OK:
            raise GatewayError(f"get_position_list failed: {data}")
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

    async def start(self, symbols: list[str], bus: Bus, clock: Clock) -> None:
        """Subscribe to QUOTE and ORDER_BOOK pushes for ``symbols``."""
        if not symbols:
            raise ValueError("symbols must be non-empty")
        loop = asyncio.get_running_loop()
        moomoo = self._moomoo

        class QuoteHandler(moomoo.StockQuoteHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    for row in data.to_dict("records"):
                        _emit_quote(loop, bus, clock, row)
                return ret, data

        class BookHandler(moomoo.OrderBookHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    _emit_book(loop, bus, clock, data)
                return ret, data

        class OrderHandler(moomoo.TradeOrderHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    for row in data.to_dict("records"):
                        _emit_order_update(loop, bus, clock, row)
                return ret, data

        class DealHandler(moomoo.TradeDealHandlerBase):  # type: ignore[name-defined, misc]
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[Any, Any]:
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == moomoo.RET_OK:
                    for row in data.to_dict("records"):
                        _emit_fill(loop, bus, clock, row)
                return ret, data

        self._quote_ctx.set_handler(QuoteHandler())
        self._trade_ctx.set_handler(OrderHandler())
        self._trade_ctx.set_handler(DealHandler())
        codes = [f"US.{symbol}" for symbol in symbols]
        for subtype in (moomoo.SubType.QUOTE, moomoo.SubType.ORDER_BOOK):
            ret, msg = await asyncio.to_thread(self._quote_ctx.subscribe, codes, [subtype])
            if ret != moomoo.RET_OK:
                raise GatewayError(f"subscribe {subtype} failed: {msg}")

    async def place(self, intent: OrderIntent) -> str:
        """Place one LIMIT order on the SIMULATE account; returns the order id."""
        if intent.limit_price is None:
            raise GatewayError("LIMIT intent requires a limit_price")
        side = self._moomoo.TrdSide.BUY if intent.side is Side.BUY else self._moomoo.TrdSide.SELL
        limit_price = float(intent.limit_price)

        def _place() -> Any:
            return self._trade_ctx.place_order(
                price=limit_price,
                qty=int(intent.quantity),
                code=f"US.{intent.symbol}",
                trd_side=side,
                trd_env=self._moomoo.TrdEnv.SIMULATE,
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
