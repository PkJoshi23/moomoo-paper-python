"""Tests for the runtime clock abstractions."""

from __future__ import annotations

import pytest

from moomoo_pilot.runtime.clock import LiveClock, ReplayClock


def test_live_clock_is_monotonic() -> None:
    clock = LiveClock()
    first = clock.now_ns()
    second = clock.now_ns()
    assert second >= first


def test_replay_clock_maps_origin_to_zero() -> None:
    clock = ReplayClock()
    clock.advance_to(1_000)
    assert clock.now_ns() == 0
    clock.advance_to(1_500)
    assert clock.now_ns() == 500


def test_replay_clock_clamps_out_of_order_timestamps() -> None:
    clock = ReplayClock()
    clock.advance_to(1_000)
    clock.advance_to(900)
    assert clock.now_ns() == 0
    clock.advance_to(1_200)
    assert clock.now_ns() == 200


def test_replay_clock_rejects_negative_wall_time() -> None:
    clock = ReplayClock()
    with pytest.raises(ValueError):
        clock.advance_to(-1)


def test_replay_clock_rejects_bool_wall_time() -> None:
    clock = ReplayClock()
    with pytest.raises(ValueError):
        clock.advance_to(True)  # type: ignore[arg-type]
