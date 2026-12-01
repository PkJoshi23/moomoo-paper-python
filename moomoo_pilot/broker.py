"""Non-executing paper broker.

There is deliberately no execution path in this package. :meth:`place_order`
always raises :class:`ExecutionBlocked` and performs no I/O; :meth:`dry_run` is
purely inspect-only and returns the intent as a dict.
"""

from __future__ import annotations

from typing import Protocol

from moomoo_pilot.models import OrderIntent


class ExecutionBlocked(RuntimeError):
    """Raised whenever any attempt is made to execute an order."""


class PaperBroker(Protocol):
    """Contract for a broker that can inspect intents but never execute them."""

    def place_order(self, intent: OrderIntent) -> None:
        """Always raise :class:`ExecutionBlocked`; never execute."""
        ...

    def dry_run(self, intent: OrderIntent) -> dict[str, object]:
        """Return the intent as a dict for inspection only; no side effects."""
        ...


class NonExecutingPaperBroker:
    """The only broker implementation: it is physically unable to execute."""

    def place_order(self, intent: OrderIntent) -> None:
        raise ExecutionBlocked(
            f"paper mode is inspect-only; refusing to execute {intent.symbol} ({intent.side.value})"
        )

    def dry_run(self, intent: OrderIntent) -> dict[str, object]:
        return intent.to_dict()
