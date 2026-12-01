"""Tests for the non-executing paper broker."""

import pytest

from moomoo_pilot.broker import ExecutionBlocked, NonExecutingPaperBroker
from moomoo_pilot.models import OrderIntent, OrderType, Side


def make_intent() -> OrderIntent:
    return OrderIntent(
        symbol="AAPL",
        side=Side.BUY,
        quantity=10,
        order_type=OrderType.LIMIT,
        limit_price=200.0,
        reason="test",
    )


def test_execution_blocked_is_runtime_error() -> None:
    assert issubclass(ExecutionBlocked, RuntimeError)


def test_place_order_always_raises() -> None:
    broker = NonExecutingPaperBroker()
    with pytest.raises(ExecutionBlocked):
        broker.place_order(make_intent())


def test_dry_run_returns_intent_dict_without_executing() -> None:
    broker = NonExecutingPaperBroker()
    intent = make_intent()
    first = broker.dry_run(intent)
    second = broker.dry_run(intent)
    assert first == intent.to_dict()
    assert first == second
    # A dry run must leave the broker unable to execute anything.
    with pytest.raises(ExecutionBlocked):
        broker.place_order(intent)
