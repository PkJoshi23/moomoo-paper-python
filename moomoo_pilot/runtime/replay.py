"""Replay log format and driver.

One gzip-compressed (or plain) JSONL file per session. The first line is a
:meth:`ReplayHeader`; each following line is one nanosecond-stamped event in
file order. This module is the single source of truth for both serialization
(:func:`event_to_line`, used by the recorder) and parsing (:func:`load_log`,
used by the replay driver), so recorded and replayed bytes always agree.

Replay replaces only the publisher: recorded events are injected through the
same bus a push adapter would publish to, and arrival timestamps are re-stamped
onto the replay clock so engine code cannot tell the difference. Unknown event
types from newer log versions are skipped with a warning; malformed required
fields fail closed with ValueError.
"""

from __future__ import annotations

import gzip
import json
import math
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from moomoo_pilot.models import Side
from moomoo_pilot.runtime.bus import Bus, topic_of
from moomoo_pilot.runtime.clock import ReplayClock
from moomoo_pilot.runtime.events import (
    FillEvent,
    IntentEvent,
    OrderBookSnap,
    OrderUpdate,
    Tick,
)

if TYPE_CHECKING:
    from moomoo_pilot.runtime.engine import Engine

__all__ = [
    "LOG_VERSION",
    "ReplayHeader",
    "ReplayEvent",
    "load_log",
    "run_replay",
    "replay_log",
    "event_to_line",
]

LOG_VERSION = 1

ReplayEvent = Tick | OrderBookSnap | OrderUpdate | FillEvent


@dataclass(frozen=True, slots=True)
class ReplayHeader:
    """Session metadata recorded as the log's first line."""

    version: int
    created_wall_ns: int
    universe: tuple[str, ...]
    config_digest: str
    commit: str

    def __post_init__(self) -> None:
        if self.version != LOG_VERSION:
            raise ValueError(f"unsupported log version: {self.version}")
        if (
            isinstance(self.created_wall_ns, bool)
            or not isinstance(self.created_wall_ns, int)
            or self.created_wall_ns < 0
        ):
            raise ValueError("created_wall_ns must be a non-negative int")
        if not isinstance(self.universe, tuple) or any(
            not isinstance(symbol, str) or not symbol or not symbol.isupper()
            for symbol in self.universe
        ):
            raise ValueError("universe must be a tuple of uppercase symbols")
        for name in ("config_digest", "commit"):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a string")


def _require_num(mapping: Mapping[str, object], key: str) -> float:
    value = mapping.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"replay line requires numeric {key!r}")
    return float(value)


def _require_opt_num(mapping: Mapping[str, object], key: str) -> float | None:
    if key not in mapping or mapping[key] is None:
        return None
    return _require_num(mapping, key)


def _require_ts_ns(mapping: Mapping[str, object]) -> int:
    value = mapping.get("ts_ns")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("replay line requires a non-negative int 'ts_ns'")
    return value


def _require_str(mapping: Mapping[str, object], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"replay line requires a non-empty string {key!r}")
    return value


def _require_levels(value: object, key: str) -> tuple[tuple[float, float], ...]:
    if not isinstance(value, list):
        raise ValueError(f"replay line requires a list {key!r}")
    levels: list[tuple[float, float]] = []
    for level in value:
        if not isinstance(level, list) or len(level) != 2:
            raise ValueError(f"replay line {key!r} levels must be [price, volume] pairs")
        price = _require_num({"value": level[0]}, "value")
        volume = _require_num({"value": level[1]}, "value")
        levels.append((price, volume))
    return tuple(levels)


def _tick_from_line(mapping: Mapping[str, object]) -> Tick:
    return Tick(
        symbol=_require_str(mapping, "symbol"),
        last=_require_num(mapping, "last"),
        bid=_require_num(mapping, "bid"),
        ask=_require_num(mapping, "ask"),
        arrive_ns=_require_ts_ns(mapping),
        volume=_require_opt_num(mapping, "volume"),
        turnover=_require_opt_num(mapping, "turnover"),
    )


def _order_book_from_line(mapping: Mapping[str, object]) -> OrderBookSnap:
    return OrderBookSnap(
        symbol=_require_str(mapping, "symbol"),
        arrive_ns=_require_ts_ns(mapping),
        bids=_require_levels(mapping.get("bids"), "bids"),
        asks=_require_levels(mapping.get("asks"), "asks"),
    )


def _order_update_from_line(mapping: Mapping[str, object]) -> OrderUpdate:
    return OrderUpdate(
        order_id=_require_str(mapping, "order_id"),
        symbol=_require_str(mapping, "symbol"),
        status=_require_str(mapping, "status"),
        qty=_require_num(mapping, "qty"),
        dealt_qty=_require_num(mapping, "dealt_qty"),
        price=_require_num(mapping, "price"),
        ts_ns=_require_ts_ns(mapping),
    )


def _fill_from_line(mapping: Mapping[str, object]) -> FillEvent:
    side_value = _require_str(mapping, "side")
    try:
        side = Side(side_value)
    except ValueError as exc:
        raise ValueError(f"replay line has unsupported fill side: {side_value!r}") from exc
    return FillEvent(
        order_id=_require_str(mapping, "order_id"),
        symbol=_require_str(mapping, "symbol"),
        side=side,
        qty=_require_num(mapping, "qty"),
        avg_price=_require_num(mapping, "avg_price"),
        ts_ns=_require_ts_ns(mapping),
    )


def _header_from_line(mapping: Mapping[str, object]) -> ReplayHeader:
    version = mapping.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError("header requires an int 'version'")
    created = mapping.get("created_wall_ns")
    if isinstance(created, bool) or not isinstance(created, int) or created < 0:
        raise ValueError("header requires a non-negative int 'created_wall_ns'")
    universe_value = mapping.get("universe")
    if not isinstance(universe_value, list) or any(
        not isinstance(symbol, str) for symbol in universe_value
    ):
        raise ValueError("header requires a list 'universe' of strings")
    return ReplayHeader(
        version=version,
        created_wall_ns=created,
        universe=tuple(universe_value),
        config_digest=_require_str(mapping, "config_digest"),
        commit=_require_str(mapping, "commit"),
    )


def event_to_line(event: ReplayEvent | IntentEvent) -> dict[str, object]:
    """Serialize one event to its canonical log line."""
    if isinstance(event, Tick):
        line: dict[str, object] = {
            "type": "tick",
            "ts_ns": event.arrive_ns,
            "symbol": event.symbol,
            "last": event.last,
            "bid": event.bid,
            "ask": event.ask,
        }
        if event.volume is not None:
            line["volume"] = event.volume
        if event.turnover is not None:
            line["turnover"] = event.turnover
        return line
    if isinstance(event, OrderBookSnap):
        return {
            "type": "order_book",
            "ts_ns": event.arrive_ns,
            "symbol": event.symbol,
            "bids": [[price, volume] for price, volume in event.bids],
            "asks": [[price, volume] for price, volume in event.asks],
        }
    if isinstance(event, OrderUpdate):
        return {
            "type": "order_update",
            "ts_ns": event.ts_ns,
            "order_id": event.order_id,
            "symbol": event.symbol,
            "status": event.status,
            "qty": event.qty,
            "dealt_qty": event.dealt_qty,
            "price": event.price,
        }
    if isinstance(event, FillEvent):
        return {
            "type": "fill",
            "ts_ns": event.ts_ns,
            "order_id": event.order_id,
            "symbol": event.symbol,
            "side": event.side.value,
            "qty": event.qty,
            "avg_price": event.avg_price,
        }
    if isinstance(event, IntentEvent):
        return {
            "type": "intent",
            "ts_ns": event.decided_ns,
            "tick_arrive_ns": event.tick_arrive_ns,
            "intent": event.intent.to_dict(),
        }
    raise TypeError(f"unsupported event type: {type(event).__name__}")


def line_to_event(mapping: Mapping[str, object]) -> ReplayEvent | None:
    """Parse one log line; returns None for skippable types (intent, unknown)."""
    kind = mapping.get("type")
    if kind == "tick":
        return _tick_from_line(mapping)
    if kind == "order_book":
        return _order_book_from_line(mapping)
    if kind == "order_update":
        return _order_update_from_line(mapping)
    if kind == "fill":
        return _fill_from_line(mapping)
    if kind == "intent":
        return None
    warnings.warn(f"skipping unknown replay event type: {kind!r}", stacklevel=2)
    return None


@contextmanager
def _open_log(path: Path) -> Iterator[TextIO]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            yield handle
    else:
        with path.open("r", encoding="utf-8") as handle:
            yield handle


def load_log(path: Path) -> tuple[ReplayHeader, list[ReplayEvent]]:
    """Read a replay log into its header and ordered input events.

    Skips ``intent`` lines (output records) and unknown future types (with a
    warning). Raises ValueError on invalid JSON, a missing header, or a line
    with malformed required fields.
    """
    header: ReplayHeader | None = None
    events: list[ReplayEvent] = []
    with _open_log(path) as handle:
        for lineno, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError(f"{path}:{lineno}: line must be a JSON object")
            kind = parsed.get("type")
            if kind == "header":
                if header is not None:
                    raise ValueError(f"{path}:{lineno}: duplicate header")
                header = _header_from_line(parsed)
                continue
            event = line_to_event(parsed)
            if event is not None:
                events.append(event)
    if header is None:
        raise ValueError(f"{path}: missing header line")
    return header, events


def _event_ts_ns(event: ReplayEvent) -> int:
    if isinstance(event, (Tick, OrderBookSnap)):
        return event.arrive_ns
    return event.ts_ns


def run_replay(path: Path, bus: Bus, clock: ReplayClock) -> int:
    """Publish every recorded input event through the bus on the replay clock.

    Arrival timestamps are re-stamped onto the replay clock so downstream
    latency and staleness logic sees the same relative timing it would live.
    Returns the number of events published.
    """
    _, events = load_log(path)
    count = 0
    for event in events:
        clock.advance_to(_event_ts_ns(event))
        if isinstance(event, (Tick, OrderBookSnap)):
            event = replace(event, arrive_ns=clock.now_ns())
        bus.publish(topic_of(event), event)
        count += 1
    return count


async def replay_log(path: Path, bus: Bus, clock: ReplayClock, engine: Engine) -> int:
    """Replay a log through the bus and drain it into ``engine``.

    Uses the same :class:`~moomoo_pilot.runtime.engine.EventPump` drain path an
    adapter-driven session runs, so a replayed session exercises identical code
    to a pushed one. Returns the number of input events published.
    """
    from moomoo_pilot.runtime.engine import EventPump

    pump = EventPump(bus, engine)
    count = run_replay(path, bus, clock)
    await pump.drain_once()
    return count
