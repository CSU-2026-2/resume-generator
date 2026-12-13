"""Moves outbox events from storage to Kafka."""
from __future__ import annotations

import logging
import threading
from typing import Callable

from app.metrics import OUTBOX_PENDING, MetricsRegistry
from app.repository import OutboxEvent, ProfileRepository

logger = logging.getLogger("profile-service")


class OutboxRelay:
    """Publishes unpublished outbox events until the stop event is set.

    A failure, from the broker or from the database, is counted and retried after a
    back-off. Events stay in the outbox until the broker acknowledged them, so nothing is
    lost while Kafka is unavailable.
    """

    def __init__(
        self,
        repository: ProfileRepository,
        publish: Callable[[OutboxEvent], None],
        *,
        stop_event: threading.Event,
        metrics: MetricsRegistry,
        poll_interval_seconds: float,
        error_backoff_seconds: float,
    ) -> None:
        self._repository = repository
        self._publish = publish
        self._stop_event = stop_event
        self._metrics = metrics
        self._poll_interval_seconds = poll_interval_seconds
        self._error_backoff_seconds = error_backoff_seconds

    def run(self) -> None:
        while not self._stop_event.is_set():
            if self.tick():
                self._stop_event.wait(self._poll_interval_seconds)
            else:
                self._stop_event.wait(self._error_backoff_seconds)

    def tick(self) -> bool:
        """Publish what is pending. Returns False when the attempt failed."""
        try:
            published = self._repository.process_outbox(self._publish)
            pending = self._repository.pending_events()
        except Exception as exc:
            self._metrics.inc_outbox_event("failed")
            logger.warning("Outbox relay failed: %s: %s", type(exc).__name__, exc)
            logger.debug("Outbox relay failure", exc_info=True)
            return False

        self._metrics.inc_outbox_event("published", published)
        self._metrics.set_gauge(OUTBOX_PENDING, pending)
        return True
