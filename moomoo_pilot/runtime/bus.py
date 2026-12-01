"""In-process asyncio event bus.

Subscribers receive per-topic :class:`asyncio.Queue` handles with FIFO order.
Queues are bounded: a slow subscriber drops its oldest event rather than
blocking the publisher, so a stalled consumer can never add latency to the
trading path. The same bus and event types are used by every driver; only the
publisher differs, and today the only one in this tree is the replay driver.
"""

from __future__ import annotations

import asyncio
from enum import StrEnum

from moomoo_pilot.runtime.events import (
    FillEvent,
    IntentEvent,
    OrderBookSnap,
    OrderUpdate,
    Tick,
)

InputEvent = Tick | OrderBookSnap | OrderUpdate | FillEvent
BusEvent = InputEvent | IntentEvent


class Topic(StrEnum):
    TICK = "tick"
    ORDER_BOOK = "order_book"
    ORDER_UPDATE = "order_update"
    FILL = "fill"
    INTENT = "intent"


_TOPIC_BY_TYPE: dict[type[BusEvent], Topic] = {
    Tick: Topic.TICK,
    OrderBookSnap: Topic.ORDER_BOOK,
    OrderUpdate: Topic.ORDER_UPDATE,
    FillEvent: Topic.FILL,
}


def topic_of(event: InputEvent) -> Topic:
    """Return the topic for an input event; raises TypeError on unknown shapes."""
    topic = _TOPIC_BY_TYPE.get(type(event))
    if topic is None:
        raise TypeError(f"no topic for event type: {type(event).__name__}")
    return topic


class Bus:
    """Topic fan-out to bounded asyncio queues."""

    def __init__(self, max_queue: int = 4096) -> None:
        if isinstance(max_queue, bool) or not isinstance(max_queue, int) or max_queue < 1:
            raise ValueError("max_queue must be a positive int")
        self._max_queue = max_queue
        self._queues: dict[Topic, list[asyncio.Queue[BusEvent]]] = {
            topic: [] for topic in Topic
        }

    def subscribe(self, topic: Topic) -> asyncio.Queue[BusEvent]:
        """Create and register a new bounded queue for ``topic``."""
        queue: asyncio.Queue[BusEvent] = asyncio.Queue(maxsize=self._max_queue)
        self._queues[topic].append(queue)
        return queue

    def publish(self, topic: Topic, event: BusEvent) -> None:
        """Fan ``event`` out to every subscriber of ``topic``, dropping oldest
        events in any full queue."""
        if not isinstance(event, (Tick, OrderBookSnap, OrderUpdate, FillEvent, IntentEvent)):
            raise TypeError(f"unsupported bus event: {type(event).__name__}")
        for queue in self._queues[topic]:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(event)

    def subscriber_count(self, topic: Topic) -> int:
        return len(self._queues[topic])
