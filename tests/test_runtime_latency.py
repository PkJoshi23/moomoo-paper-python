"""Tests for tick-to-trade latency tracking."""

from __future__ import annotations

import pytest

from moomoo_pilot.runtime.latency import LatencyTracker


def _fill_ms(tracker: LatencyTracker, deltas_ms: list[float]) -> None:
    base = 1_000_000_000
    for delta_ms in deltas_ms:
        tracker.record(base, base + int(delta_ms * 1_000_000))
        base += 1_000_000


def test_percentiles_over_known_deltas() -> None:
    tracker = LatencyTracker()
    _fill_ms(tracker, [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0])
    snapshot = tracker.snapshot()
    assert snapshot.count == 10
    assert snapshot.p50_ms == 50.0
    assert snapshot.p95_ms == 100.0
    assert snapshot.p99_ms == 100.0
    assert snapshot.max_ms == 100.0


def test_empty_snapshot_is_zero() -> None:
    snapshot = LatencyTracker().snapshot()
    assert snapshot.count == 0
    assert snapshot.p50_ms == 0.0
    assert snapshot.p95_ms == 0.0
    assert snapshot.p99_ms == 0.0
    assert snapshot.max_ms == 0.0


def test_window_trims_oldest_deltas() -> None:
    tracker = LatencyTracker(window=3)
    _fill_ms(tracker, [1.0, 2.0, 3.0, 40.0])
    snapshot = tracker.snapshot()
    assert snapshot.count == 3
    assert snapshot.max_ms == 40.0


def test_zero_delta_is_valid() -> None:
    tracker = LatencyTracker()
    tracker.record(5, 5)
    assert tracker.snapshot().p50_ms == 0.0


def test_negative_delta_rejected() -> None:
    tracker = LatencyTracker()
    with pytest.raises(ValueError):
        tracker.record(10, 9)


def test_rejects_bool_timestamps() -> None:
    tracker = LatencyTracker()
    with pytest.raises(ValueError):
        tracker.record(True, 10)  # type: ignore[arg-type]
