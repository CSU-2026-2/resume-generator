"""Thread-safe circuit breaker for outbound calls."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator, TypeVar

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"
STATES = (CLOSED, OPEN, HALF_OPEN)

T = TypeVar("T")


class CircuitOpenError(Exception):
    """Raised when a call is rejected because the circuit breaker does not accept it."""


class CircuitBreaker:
    """Fails fast after repeated failures and lets one probe through after a cool-down.

    closed: calls pass; `failure_threshold` consecutive failures trip the circuit.
    open: every call is rejected until `reset_timeout` seconds have passed.
    half_open: a single probe call is allowed; its success closes the circuit,
    its failure opens it again for another `reset_timeout` seconds.
    """

    def __init__(
        self,
        *,
        failure_threshold: int,
        reset_timeout: float,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if reset_timeout <= 0:
            raise ValueError("reset_timeout must be > 0")
        self._failure_threshold = failure_threshold
        self._reset_timeout = reset_timeout
        self._clock = clock
        self._on_change = on_change
        self._lock = threading.Lock()
        self._state = CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False
        self._notify(CLOSED)

    @property
    def state(self) -> str:
        with self._lock:
            return self._current_state()

    @property
    def failures(self) -> int:
        with self._lock:
            return self._failures

    def call(self, func: Callable[..., T], *args: object, **kwargs: object) -> T:
        """Run `func` as one guarded call."""
        with self.request():
            return func(*args, **kwargs)

    @contextmanager
    def request(self) -> Iterator[None]:
        """Run the block as one guarded call.

        Raises CircuitOpenError before the block runs when the call is rejected.
        An exception leaving the block counts as a failure, a normal exit as a success.
        """
        if not self._acquire():
            raise CircuitOpenError("Circuit breaker is open")
        try:
            yield
        except Exception:
            self._record_failure()
            raise
        else:
            self._record_success()

    def _current_state(self) -> str:
        # Caller holds the lock. The half-open transition is computed lazily, on the next call.
        if self._state == OPEN and self._clock() - self._opened_at >= self._reset_timeout:
            return HALF_OPEN
        return self._state

    def _acquire(self) -> bool:
        with self._lock:
            state = self._current_state()
            if state == CLOSED:
                return True
            if state == OPEN:
                return False
            if self._probe_in_flight:
                return False
            self._probe_in_flight = True
            return True

    def _record_failure(self) -> None:
        # A call that started before the trip can finish after it. Its result must neither
        # count as another trip nor close the circuit; only a probe decides that.
        with self._lock:
            if self._probe_in_flight:
                self._probe_in_flight = False
                tripped = True
            else:
                self._failures += 1
                tripped = self._failures >= self._failure_threshold and self._state != OPEN
            if tripped:
                self._state = OPEN
                self._opened_at = self._clock()
        if tripped:
            self._notify(OPEN)

    def _record_success(self) -> None:
        with self._lock:
            self._failures = 0
            closed = False
            if self._probe_in_flight:
                self._probe_in_flight = False
                self._state = CLOSED
                closed = True
        if closed:
            self._notify(CLOSED)

    def _notify(self, state: str) -> None:
        if self._on_change is not None:
            self._on_change(state)
