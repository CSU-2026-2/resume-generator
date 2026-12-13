"""Tests for the circuit breaker state machine."""
from __future__ import annotations

import pytest

from app.circuit_breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker, CircuitOpenError


def failing() -> None:
    raise RuntimeError("boom")


def succeeding() -> str:
    return "ok"


@pytest.fixture()
def now() -> list[float]:
    return [1000.0]


@pytest.fixture()
def changes() -> list[str]:
    return []


@pytest.fixture()
def breaker(now, changes) -> CircuitBreaker:
    return CircuitBreaker(failure_threshold=3, reset_timeout=15.0, clock=lambda: now[0], on_change=changes.append)


def trip(breaker: CircuitBreaker) -> None:
    for _ in range(3):
        with pytest.raises(RuntimeError):
            breaker.call(failing)


def test_starts_closed_and_reports_it(breaker, changes):
    assert breaker.state == CLOSED
    assert breaker.failures == 0
    assert changes == [CLOSED]


def test_calls_pass_while_closed(breaker, changes):
    assert breaker.call(succeeding) == "ok"

    assert breaker.state == CLOSED
    assert changes == [CLOSED]


def test_opens_after_consecutive_failures(breaker, changes):
    trip(breaker)

    assert breaker.state == OPEN
    assert changes == [CLOSED, OPEN]


def test_open_circuit_rejects_without_running_the_call(breaker):
    trip(breaker)
    calls = []

    def record() -> None:
        calls.append(1)

    with pytest.raises(CircuitOpenError):
        breaker.call(record)

    assert calls == []


def test_success_resets_the_failure_count(breaker):
    for _ in range(2):
        with pytest.raises(RuntimeError):
            breaker.call(failing)
    assert breaker.failures == 2

    breaker.call(succeeding)
    assert breaker.failures == 0

    for _ in range(2):
        with pytest.raises(RuntimeError):
            breaker.call(failing)
    assert breaker.state == CLOSED
    with pytest.raises(RuntimeError):
        breaker.call(failing)
    assert breaker.state == OPEN


def test_stays_open_until_the_reset_timeout(breaker, now):
    trip(breaker)

    now[0] += 14.5
    assert breaker.state == OPEN
    now[0] += 0.5
    assert breaker.state == HALF_OPEN


def test_half_open_closes_on_a_successful_probe(breaker, now, changes):
    trip(breaker)
    now[0] += 15.0

    assert breaker.state == HALF_OPEN
    assert breaker.call(succeeding) == "ok"

    assert breaker.state == CLOSED
    assert breaker.failures == 0
    assert changes == [CLOSED, OPEN, CLOSED]


def test_only_one_probe_runs_at_a_time(breaker, now):
    trip(breaker)
    now[0] += 15.0

    def probe() -> str:
        with pytest.raises(CircuitOpenError):
            breaker.call(succeeding)
        return "probe"

    assert breaker.call(probe) == "probe"
    assert breaker.state == CLOSED


def test_failed_probe_reopens_and_restarts_the_timer(breaker, now, changes):
    trip(breaker)
    now[0] += 15.0

    with pytest.raises(RuntimeError):
        breaker.call(failing)

    assert breaker.state == OPEN
    assert changes == [CLOSED, OPEN, OPEN]

    now[0] += 14.5
    assert breaker.state == OPEN
    now[0] += 0.5
    assert breaker.state == HALF_OPEN


def test_errors_raised_by_the_call_are_not_swallowed(breaker):
    class SpecificError(Exception):
        pass

    def fail() -> None:
        raise SpecificError("details")

    with pytest.raises(SpecificError, match="details"):
        breaker.call(fail)


def test_call_started_before_the_trip_cannot_close_the_circuit(breaker, changes):
    def late_success() -> str:
        for _ in range(3):
            with pytest.raises(RuntimeError):
                breaker.call(failing)
        return "late success"

    assert breaker.call(late_success) == "late success"

    assert breaker.state == OPEN
    assert changes == [CLOSED, OPEN]


def test_call_started_before_the_trip_cannot_trip_again(breaker, changes):
    def late_failure() -> None:
        for _ in range(3):
            with pytest.raises(RuntimeError):
                breaker.call(failing)
        raise RuntimeError("late failure")

    with pytest.raises(RuntimeError, match="late failure"):
        breaker.call(late_failure)

    assert breaker.state == OPEN
    assert changes == [CLOSED, OPEN]


@pytest.mark.parametrize(
    "kwargs",
    [{"failure_threshold": 0, "reset_timeout": 1.0}, {"failure_threshold": 1, "reset_timeout": 0.0}],
)
def test_invalid_settings_are_rejected(kwargs):
    with pytest.raises(ValueError):
        CircuitBreaker(**kwargs)
