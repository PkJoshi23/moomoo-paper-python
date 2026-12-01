"""Live adapter tests against a fake moomoo SDK.

The SDK is injectable, so these exercise the production push-handler bodies and
the OrderSink implementation without moomoo-api installed or OpenD running. The
fake bases stand in for the SDK's handler classes: ``super().on_recv_rsp``
returns a scripted payload, and each test reads the handler instances back out
of the fake context to drive them the way an OpenD push thread would.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from moomoo_pilot import config
from moomoo_pilot.models import OrderIntent, OrderType, Side
from moomoo_pilot.runtime.bus import Bus, Topic
from moomoo_pilot.runtime.clock import LiveClock
from moomoo_pilot.runtime.gateway import Gateway, GatewayError

RET_OK = 0
RET_ERROR = -1


class FakeIndexer:
    def __init__(self, values: list[Any]) -> None:
        self._values = values

    def __getitem__(self, index: int) -> Any:
        return self._values[index]


class FakeSeries:
    def __init__(self, values: list[Any]) -> None:
        self.iloc = FakeIndexer(values)
        self._values = values

    def __iter__(self) -> Any:
        return iter(self._values)


class FakeFrame:
    """Stands in for the pandas frames OpenD hands to handlers."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)

    def to_dict(self, orient: str) -> list[dict[str, Any]]:
        assert orient == "records"
        return self._rows

    def itertuples(self) -> Any:
        return iter(self._rows)

    def __getitem__(self, column: str) -> FakeSeries:
        return FakeSeries([row[column] for row in self._rows])


class HandlerBase:
    """Every SDK handler base: on_recv_rsp yields the scripted (ret, payload)."""

    next_payload: tuple[int, Any] = (RET_OK, FakeFrame([]))

    def on_recv_rsp(self, rsp_pb: Any) -> tuple[int, Any]:
        return self.next_payload


class StockQuoteHandlerBase(HandlerBase):
    pass


class TickerHandlerBase(HandlerBase):
    pass


class OrderBookHandlerBase(HandlerBase):
    pass


class TradeOrderHandlerBase(HandlerBase):
    pass


class FakeQuoteCtx:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.subscriptions: list[tuple[list[str], list[Any]]] = []
        self.set_handler_ret = RET_OK
        self.subscribe_ret = RET_OK
        self.closed = False
        self.market_state = FakeFrame([{"market_state": "AFTERNOON"}])
        self.market_state_ret = RET_OK
        self.market_state_calls: list[list[str]] = []

    def get_market_state(self, codes: list[str]) -> tuple[int, Any]:
        self.market_state_calls.append(list(codes))
        return (self.market_state_ret, self.market_state)

    def set_handler(self, handler: Any) -> int:
        self.handlers[type(handler).__name__] = handler
        return self.set_handler_ret

    def subscribe(self, codes: list[str], subtypes: list[Any]) -> tuple[int, str]:
        self.subscriptions.append((list(codes), list(subtypes)))
        return (self.subscribe_ret, "ok")

    def close(self) -> None:
        self.closed = True


class FakeTradeCtx:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.acc_list = FakeFrame([])
        self.positions = FakeFrame([])
        self.account = FakeFrame([{"total_assets": 999_870.0}])
        self.accinfo_ret = RET_OK
        self.orders = FakeFrame([])
        self.place_ret = RET_OK
        self.place_frame = FakeFrame([{"order_id": "oid-1"}])
        self.place_calls: list[dict[str, Any]] = []
        self.last_position_kwargs: dict[str, Any] = {}
        self.closed = False

    def set_handler(self, handler: Any) -> int:
        self.handlers[type(handler).__name__] = handler
        return RET_OK

    def get_acc_list(self) -> tuple[int, Any]:
        return (RET_OK, self.acc_list)

    def position_list_query(self, **kwargs: Any) -> tuple[int, Any]:
        self.last_position_kwargs = kwargs
        return (RET_OK, self.positions)

    def accinfo_query(self, **kwargs: Any) -> tuple[int, Any]:
        self.last_accinfo_kwargs = kwargs
        return (self.accinfo_ret, self.account)

    def order_list_query(self, **kwargs: Any) -> tuple[int, Any]:
        self.last_orderlist_kwargs = kwargs
        return (RET_OK, self.orders)

    def place_order(self, **kwargs: Any) -> tuple[int, Any]:
        self.place_calls.append(kwargs)
        return (self.place_ret, self.place_frame)

    def close(self) -> None:
        self.closed = True


class FakeSdk:
    RET_OK = RET_OK
    TrdMarket = SimpleNamespace(US="US")
    TrdEnv = SimpleNamespace(SIMULATE="SIMULATE", REAL="REAL")
    TrdSide = SimpleNamespace(BUY="BUY", SELL="SELL")
    SubType = SimpleNamespace(QUOTE="QUOTE", TICKER="TICKER", ORDER_BOOK="ORDER_BOOK")
    SecurityFirm = SimpleNamespace(FUTUINC="FUTUINC")
    StockQuoteHandlerBase = StockQuoteHandlerBase
    TickerHandlerBase = TickerHandlerBase
    OrderBookHandlerBase = OrderBookHandlerBase
    TradeOrderHandlerBase = TradeOrderHandlerBase

    def __init__(self) -> None:
        self.quote_ctx = FakeQuoteCtx()
        self.trade_ctx = FakeTradeCtx()
        self.trade_kwargs: dict[str, Any] = {}

    def OpenQuoteContext(self, **kwargs: Any) -> FakeQuoteCtx:
        return self.quote_ctx

    def OpenSecTradeContext(self, **kwargs: Any) -> FakeTradeCtx:
        self.trade_kwargs = kwargs
        return self.trade_ctx


class Queues:
    """Bus taps plus the drain step that lets threadsafe callbacks run."""

    def __init__(self, bus: Bus) -> None:
        self.tick = bus.subscribe(Topic.TICK)
        self.book = bus.subscribe(Topic.ORDER_BOOK)
        self.order = bus.subscribe(Topic.ORDER_UPDATE)
        self.fill = bus.subscribe(Topic.FILL)

    async def settle(self) -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    def drain(self, queue: asyncio.Queue) -> list[Any]:
        out = []
        while not queue.empty():
            out.append(queue.get_nowait())
        return out


async def _connected(sdk: FakeSdk) -> tuple[Gateway, Queues]:
    gateway = Gateway(sdk=sdk)
    bus = Bus()
    queues = Queues(bus)
    await gateway.start(["AAPL"], bus, LiveClock())
    await queues.settle()
    return gateway, queues


async def _push(handler: HandlerBase, payload: Any) -> None:
    """Deliver from a worker thread, the way an OpenD push thread does."""
    handler.next_payload = (RET_OK, payload)
    await asyncio.to_thread(handler.on_recv_rsp, None)


def _intent(**overrides: Any) -> OrderIntent:
    fields: dict[str, Any] = {
        "symbol": "AAPL",
        "side": Side.BUY,
        "quantity": 5,
        "order_type": OrderType.LIMIT,
        "limit_price": 190.2,
    }
    fields.update(overrides)
    return OrderIntent(**fields)


def _book(bid: float, ask: float) -> dict[str, Any]:
    return {
        "code": "US.AAPL",
        "Bid": [(bid, 100, 1, {})],
        "Ask": [(ask, 50, 1, {})],
    }


def _quote_frame(price: float = 190.2) -> FakeFrame:
    return FakeFrame([{"code": "US.AAPL", "last_price": price}])


def _ticker_frame(price: float = 190.25, push_type: str = "REALTIME") -> FakeFrame:
    return FakeFrame([{"code": "US.AAPL", "price": price, "push_data_type": push_type}])


def _sdk() -> FakeSdk:
    return FakeSdk()


def test_quote_push_alone_is_not_a_tick() -> None:
    """OpenD's QUOTE push carries no bid/ask, so a tick needs the book too."""

    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        await _push(sdk.quote_ctx.handlers["QuoteHandler"], _quote_frame())
        await queues.settle()
        assert queues.tick.empty()

        await _push(sdk.quote_ctx.handlers["BookHandler"], _book(190.1, 190.3))
        await queues.settle()
        tick = queues.tick.get_nowait()
        assert (tick.symbol, tick.last, tick.bid, tick.ask) == ("AAPL", 190.2, 190.1, 190.3)

    asyncio.run(scenario())


def test_book_push_before_quote_still_merges() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        await _push(sdk.quote_ctx.handlers["BookHandler"], _book(190.1, 190.3))
        await queues.settle()
        assert queues.tick.empty()

        await _push(sdk.quote_ctx.handlers["TickerHandler"], _ticker_frame())
        await queues.settle()
        assert queues.tick.get_nowait().last == 190.25

    asyncio.run(scenario())


def test_backfilled_ticker_prints_are_dropped() -> None:
    """After a reconnect OpenD replays prints; they must not trigger exits."""

    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        await _push(sdk.quote_ctx.handlers["BookHandler"], _book(190.1, 190.3))
        await _push(sdk.quote_ctx.handlers["QuoteHandler"], _quote_frame())
        await queues.settle()
        assert len(queues.drain(queues.tick)) == 1

        await _push(sdk.quote_ctx.handlers["TickerHandler"], _ticker_frame(180.0, "BYDISCONN"))
        await queues.settle()
        assert queues.tick.empty()

    asyncio.run(scenario())


def test_crossed_book_produces_no_tick() -> None:
    """spread_bps raises on a crossed book, so it must never reach the engine."""

    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        await _push(sdk.quote_ctx.handlers["QuoteHandler"], _quote_frame())
        await _push(sdk.quote_ctx.handlers["BookHandler"], _book(190.9, 190.2))
        await queues.settle()
        assert queues.tick.empty()
        assert len(queues.drain(queues.book)) == 1

    asyncio.run(scenario())


def test_malformed_quote_rows_are_dropped_without_raising() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        await _push(
            sdk.quote_ctx.handlers["QuoteHandler"],
            FakeFrame(
                [
                    {"code": "US.aapl", "last_price": 190.2},
                    {"code": "US.MSFT", "last_price": 0.0},
                    {"code": "US.NVDA", "last_price": None},
                    {"last_price": 190.2},
                ]
            ),
        )
        await queues.settle()
        assert queues.tick.empty()

    asyncio.run(scenario())


def test_book_is_recorded_even_when_it_yields_no_tick() -> None:
    """The raw book still reaches the recorder, so replay can rebuild the tick."""

    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        await _push(sdk.quote_ctx.handlers["BookHandler"], _book(190.1, 190.3))
        await queues.settle()
        snap = queues.book.get_nowait()
        assert snap.bids == ((190.1, 100.0),)
        assert queues.tick.empty()

    asyncio.run(scenario())


def test_fills_come_from_order_push_deltas() -> None:
    """SIMULATE sends no deal push, so dealt_qty on the order push is the signal."""

    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        order = sdk.trade_ctx.handlers["OrderHandler"]
        rows = [
            {
                "code": "US.AAPL",
                "order_id": "77",
                "order_status": "SUBMITTED",
                "qty": 5,
                "dealt_qty": 0,
                "trd_side": "BUY",
            },
            {
                "code": "US.AAPL",
                "order_id": "77",
                "order_status": "PART_FILLED",
                "qty": 5,
                "dealt_qty": 2,
                "dealt_avg_price": 190.1,
                "trd_side": "BUY",
            },
            {
                "code": "US.AAPL",
                "order_id": "77",
                "order_status": "FILLED_ALL",
                "qty": 5,
                "dealt_qty": 5,
                "dealt_avg_price": 190.15,
                "trd_side": "BUY",
            },
        ]
        for row in rows:
            await _push(order, FakeFrame([row]))
            await queues.settle()

        assert [u.status for u in queues.drain(queues.order)] == [
            "SUBMITTED",
            "PART_FILLED",
            "FILLED_ALL",
        ]
        assert [(f.qty, f.avg_price, f.side) for f in queues.drain(queues.fill)] == [
            (2, 190.1, Side.BUY),
            (3, 190.15, Side.BUY),
        ]

    asyncio.run(scenario())


def test_duplicated_order_push_does_not_double_fill() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        order = sdk.trade_ctx.handlers["OrderHandler"]
        row = {
            "code": "US.AAPL",
            "order_id": "77",
            "order_status": "FILLED_ALL",
            "qty": 5,
            "dealt_qty": 5,
            "dealt_avg_price": 190.15,
            "trd_side": "SELL",
        }
        for _ in range(3):
            await _push(order, FakeFrame([row]))
            await queues.settle()
        fills = queues.drain(queues.fill)
        assert len(fills) == 1
        assert fills[0].side is Side.SELL

    asyncio.run(scenario())


def test_order_rows_without_a_side_or_id_are_dropped() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        _, queues = await _connected(sdk)
        order = sdk.trade_ctx.handlers["OrderHandler"]
        await _push(order, FakeFrame([{"code": "US.AAPL", "order_id": "", "order_status": "X"}]))
        await _push(
            order,
            FakeFrame(
                [
                    {
                        "code": "US.AAPL",
                        "order_id": "78",
                        "order_status": "FILLED_ALL",
                        "qty": 5,
                        "dealt_qty": 5,
                        "dealt_avg_price": 190.0,
                        "trd_side": "UNKNOWN",
                    }
                ]
            ),
        )
        await queues.settle()
        assert queues.order.empty()
        assert queues.fill.empty()

    asyncio.run(scenario())


def test_start_subscribes_all_three_feeds() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        await _connected(sdk)
        assert sdk.quote_ctx.subscriptions == [
            (["US.AAPL"], ["QUOTE"]),
            (["US.AAPL"], ["TICKER"]),
            (["US.AAPL"], ["ORDER_BOOK"]),
        ]

    asyncio.run(scenario())


def test_start_fails_closed_when_a_handler_is_rejected() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        sdk.quote_ctx.set_handler_ret = RET_ERROR
        gateway = Gateway(sdk=sdk)
        with pytest.raises(GatewayError, match="QuoteHandler"):
            await gateway.start(["AAPL"], Bus(), LiveClock())

    asyncio.run(scenario())


def test_start_fails_closed_when_subscribe_is_rejected() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        sdk.quote_ctx.subscribe_ret = RET_ERROR
        gateway = Gateway(sdk=sdk)
        with pytest.raises(GatewayError, match="subscribe"):
            await gateway.start(["AAPL"], Bus(), LiveClock())

    asyncio.run(scenario())


def test_start_rejects_an_empty_universe() -> None:
    async def scenario() -> None:
        gateway = Gateway(sdk=_sdk())
        with pytest.raises(ValueError):
            await gateway.start([], Bus(), LiveClock())

    asyncio.run(scenario())


def test_place_pins_the_simulate_account_and_returns_the_order_id() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        assert await gateway.place(_intent()) == "oid-1"
        call = sdk.trade_ctx.place_calls[0]
        assert call["trd_env"] == "SIMULATE"
        assert call["acc_id"] == 5829703
        assert call["code"] == "US.AAPL"
        assert call["trd_side"] == "BUY"
        assert call["qty"] == 5
        assert call["price"] == pytest.approx(190.2)

    asyncio.run(scenario())


def test_place_maps_a_sell_intent() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        await gateway.place(_intent(side=Side.SELL, quantity=7, limit_price=180.0))
        assert sdk.trade_ctx.place_calls[0]["trd_side"] == "SELL"

    asyncio.run(scenario())


def test_place_rejects_a_broker_error() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        sdk.trade_ctx.place_ret = RET_ERROR
        with pytest.raises(GatewayError, match="place_order failed"):
            await gateway.place(_intent())

    asyncio.run(scenario())


def test_place_rejects_a_response_without_an_order_id() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        sdk.trade_ctx.place_frame = FakeFrame([])
        with pytest.raises(GatewayError, match="no order id"):
            await gateway.place(_intent())

    asyncio.run(scenario())


def test_place_refuses_an_intent_without_a_limit_price() -> None:
    async def scenario() -> None:
        gateway, _ = await _connected(_sdk())
        with pytest.raises(GatewayError, match="limit_price"):
            await gateway.place(
                OrderIntent(
                    symbol="AAPL",
                    side=Side.BUY,
                    quantity=5,
                    order_type=OrderType.MARKET,
                )
            )

    asyncio.run(scenario())


def test_account_confirmation_requires_a_simulate_row() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        with pytest.raises(GatewayError, match="not found"):
            gateway.confirm_simulate_account("5829703")
        sdk.trade_ctx.acc_list = FakeFrame(
            [
                SimpleNamespace(acc_id="1", trd_env="REAL"),
                SimpleNamespace(acc_id="5829703", trd_env="SIMULATE"),
            ]
        )
        gateway.confirm_simulate_account("5829703")

    asyncio.run(scenario())


def test_load_positions_maps_bare_symbols_and_skips_empties() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        sdk.trade_ctx.positions = FakeFrame(
            [
                SimpleNamespace(code="US.AAPL", qty=7.0, cost_price=188.5),
                SimpleNamespace(code="US.MSFT", qty=0.0, cost_price=400.0),
                SimpleNamespace(code="US.NVDA", qty=3.0, cost_price=0.0),
            ]
        )
        positions = gateway.load_positions("5829703")
        assert list(positions) == ["AAPL"]
        assert positions["AAPL"].quantity == 7
        assert positions["AAPL"].average_cost == 188.5
        assert sdk.trade_ctx.last_position_kwargs["acc_id"] == 5829703
        assert sdk.trade_ctx.last_position_kwargs["trd_env"] == "SIMULATE"

    asyncio.run(scenario())


def test_load_total_assets_reads_the_paper_account() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        assert gateway.load_total_assets() == pytest.approx(999_870.0)
        assert sdk.trade_ctx.last_accinfo_kwargs["trd_env"] == "SIMULATE"
        assert sdk.trade_ctx.last_accinfo_kwargs["acc_id"] == 5829703

    asyncio.run(scenario())


def test_load_total_assets_fails_closed_on_bad_data() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        sdk.trade_ctx.accinfo_ret = RET_ERROR
        with pytest.raises(GatewayError, match="accinfo_query failed"):
            gateway.load_total_assets()
        sdk.trade_ctx.accinfo_ret = RET_OK
        sdk.trade_ctx.account = FakeFrame([{"total_assets": float("nan")}])
        with pytest.raises(GatewayError, match="unusable total_assets"):
            gateway.load_total_assets()

    asyncio.run(scenario())


def test_load_sold_today_returns_only_sell_side_symbols() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        sdk.trade_ctx.orders = FakeFrame(
            [
                SimpleNamespace(code="US.AAPL", trd_side="SELL"),
                SimpleNamespace(code="US.MSFT", trd_side="BUY"),
                SimpleNamespace(code="US.NVDA", trd_side="SELL_SHORT"),
                SimpleNamespace(code="US.usaapl", trd_side="SELL"),
            ]
        )
        assert gateway.load_sold_today() == ("AAPL", "NVDA")
        assert sdk.trade_ctx.last_orderlist_kwargs["trd_env"] == "SIMULATE"

    asyncio.run(scenario())


def test_gateway_rejects_a_non_numeric_account() -> None:
    with pytest.raises(ValueError, match="acc_id"):
        Gateway(sdk=_sdk(), acc_id="LIVE-1")


def test_trade_context_is_pinned_to_the_us_market() -> None:
    sdk = _sdk()
    Gateway(sdk=sdk)
    assert sdk.trade_kwargs["filter_trdmarket"] == "US"
    assert sdk.trade_kwargs["security_firm"] == "FUTUINC"


def test_close_releases_both_contexts() -> None:
    async def scenario() -> None:
        sdk = _sdk()
        gateway, _ = await _connected(sdk)
        gateway.close()
        assert sdk.quote_ctx.closed and sdk.trade_ctx.closed

    asyncio.run(scenario())


def _state_gateway(rows: list[dict[str, Any]], *, ret: int = RET_OK) -> Gateway:
    sdk = _sdk()
    sdk.quote_ctx.market_state = FakeFrame(rows)
    sdk.quote_ctx.market_state_ret = ret
    return Gateway(sdk=sdk)


def test_load_market_state_queries_both_reference_symbols() -> None:
    sdk = _sdk()
    sdk.quote_ctx.market_state = FakeFrame(
        [{"market_state": "AFTERNOON"}, {"market_state": "AFTERNOON"}]
    )
    gateway = Gateway(sdk=sdk)
    assert gateway.load_market_state() == "AFTERNOON"
    assert sdk.quote_ctx.market_state_calls == [["US.AAPL", "US.SPY"]]


def test_load_market_state_strips_the_sdk_enum_prefix() -> None:
    """get_market_state yields MARKET_STATE.AFTERNOON; the config set holds the bare name."""
    gateway = _state_gateway(
        [{"market_state": "MARKET_STATE.AFTERNOON"}, {"market_state": "MARKET_STATE.AFTERNOON"}]
    )
    assert gateway.load_market_state() == "AFTERNOON"


def test_load_market_state_needs_both_symbols_to_agree() -> None:
    gateway = _state_gateway([{"market_state": "AFTERNOON"}, {"market_state": "CLOSED"}])
    state = gateway.load_market_state()
    assert state == "MIXED(AFTERNOON,CLOSED)"
    assert state not in config.US_REGULAR_SESSION_STATES


def test_load_market_state_reports_pre_market_as_pre_market() -> None:
    gateway = _state_gateway(
        [{"market_state": "PRE_MARKET_BEGIN"}, {"market_state": "PRE_MARKET_BEGIN"}]
    )
    assert gateway.load_market_state() == "PRE_MARKET_BEGIN"
    assert gateway.load_market_state() not in config.US_REGULAR_SESSION_STATES


def test_load_market_state_raises_when_the_call_fails() -> None:
    gateway = _state_gateway([{"market_state": "AFTERNOON"}], ret=RET_ERROR)
    with pytest.raises(GatewayError, match="get_market_state failed"):
        gateway.load_market_state()


def test_load_market_state_raises_without_the_column() -> None:
    gateway = _state_gateway([{"code": "US.AAPL"}])
    with pytest.raises(GatewayError, match="no market_state"):
        gateway.load_market_state()


def test_load_market_state_raises_on_an_empty_frame() -> None:
    gateway = _state_gateway([])
    with pytest.raises(GatewayError, match="no rows"):
        gateway.load_market_state()
