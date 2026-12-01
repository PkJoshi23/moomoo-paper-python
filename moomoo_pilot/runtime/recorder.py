"""Session recorder: appends nanosecond-stamped events to a replay log.

Recording never sits on the order path: callers append serialized lines to a
bounded in-memory buffer from any thread, and a background task flushes the
buffer to disk via :meth:`flush` (called in a worker thread). If the buffer
fills, the oldest pending lines are dropped and counted; trading never blocks
on telemetry. The on-disk format is owned by
:mod:`moomoo_pilot.runtime.replay`.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import time
from collections import deque
from pathlib import Path
from typing import TextIO

from moomoo_pilot.runtime.bus import BusEvent
from moomoo_pilot.runtime.events import IntentEvent
from moomoo_pilot.runtime.replay import LOG_VERSION, ReplayHeader, event_to_line


class Recorder:
    """Buffered JSONL writer for one session log."""

    def __init__(self, path: Path, header: ReplayHeader, *, max_pending: int = 100_000) -> None:
        if isinstance(max_pending, bool) or not isinstance(max_pending, int) or max_pending < 1:
            raise ValueError("max_pending must be a positive int")
        self._path = path
        self._header = header
        self._max_pending = max_pending
        self._pending: deque[str] = deque()
        self._header_written = False
        self._dropped = 0

    @property
    def path(self) -> Path:
        return self._path

    @property
    def dropped(self) -> int:
        """Number of pending lines discarded because the buffer was full."""
        return self._dropped

    def record(self, event: BusEvent | IntentEvent) -> None:
        """Queue one event for recording; safe to call from any thread."""
        line = json.dumps(event_to_line(event), sort_keys=True, separators=(",", ":"))
        if len(self._pending) >= self._max_pending:
            self._pending.popleft()
            self._dropped += 1
        self._pending.append(line)

    def flush(self) -> None:
        """Write all pending lines (and the header once) to disk."""
        if not self._pending and self._header_written:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as handle:
            if not self._header_written:
                header_line = {
                    "type": "header",
                    "version": LOG_VERSION,
                    "created_wall_ns": self._header.created_wall_ns,
                    "universe": list(self._header.universe),
                    "config_digest": self._header.config_digest,
                    "commit": self._header.commit,
                }
                handle.write(
                    json.dumps(header_line, sort_keys=True, separators=(",", ":")) + "\n"
                )
                self._header_written = True
            while self._pending:
                handle.write(self._pending.popleft() + "\n")

    def _open(self) -> TextIO:
        if self._path.suffix == ".gz":
            return gzip.open(self._path, "at", encoding="utf-8")
        return self._path.open("a", encoding="utf-8")

    async def run(self, interval_s: float = 0.25) -> None:
        """Flush the buffer periodically until cancelled, then a final flush."""
        if (
            isinstance(interval_s, bool)
            or not isinstance(interval_s, (int, float))
            or interval_s <= 0
        ):
            raise ValueError("interval_s must be a positive number")
        try:
            while True:
                await asyncio.sleep(float(interval_s))
                if self._pending:
                    await asyncio.to_thread(self.flush)
        except asyncio.CancelledError:
            if self._pending:
                await asyncio.to_thread(self.flush)
            raise


def live_header(universe: tuple[str, ...], config_digest: str, commit: str) -> ReplayHeader:
    """Build a header stamped with the current wall clock."""
    return ReplayHeader(
        version=LOG_VERSION,
        created_wall_ns=time.time_ns(),
        universe=universe,
        config_digest=config_digest,
        commit=commit,
    )
