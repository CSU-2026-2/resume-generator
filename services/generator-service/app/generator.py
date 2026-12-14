"""Turns one `resume.generate` event into one `resume.generated` event."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Callable

from app.avatar import avatar_data_uri
from app.events import GENERATE_TOPIC, GeneratedEvent, GenerateEvent, build_generated_event, parse_generate_event
from app.metrics import MetricsRegistry
from app.render import render_resume

logger = logging.getLogger("generator-service")

READY = "ready"
FAILED = "failed"
SKIPPED = "skipped"

Renderer = Callable[[GenerateEvent], str]
Publisher = Callable[[GeneratedEvent], None]


def default_renderer(*, avatar_size: int, avatar_font: str) -> Renderer:
    def render(event: GenerateEvent) -> str:
        avatar_uri = avatar_data_uri(event.profile.full_name, size=avatar_size, font_path=avatar_font)
        return render_resume(event.profile, template=event.template, fmt=event.format, avatar_uri=avatar_uri)

    return render


class ResumeGenerator:
    """Renders one request and publishes the result.

    A publish failure propagates: the consumer then leaves the offset uncommitted and the
    record is processed again. Repeating a record is safe, profile-service ignores a result
    for a resume that is already ready or failed.
    """

    def __init__(
        self,
        render: Renderer,
        publish: Publisher,
        metrics: MetricsRegistry,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._render = render
        self._publish = publish
        self._metrics = metrics
        self._now = now

    def handle(self, value: bytes | None) -> str:
        """Process one record and return its outcome: ready, failed or skipped."""
        event = parse_generate_event(value)
        if event is None:
            logger.warning("Skipping a malformed %s event", GENERATE_TOPIC)
            self._metrics.inc_event(SKIPPED)
            return SKIPPED

        started = time.monotonic()
        try:
            content: str | None = self._render(event)
            outcome, error = READY, None
        except Exception as exc:
            content, outcome, error = None, FAILED, str(exc) or type(exc).__name__
        self._metrics.observe_render(event.template, event.format, time.monotonic() - started)

        self._publish(
            build_generated_event(
                resume_id=event.resume_id,
                user_id=event.user_id,
                fmt=event.format,
                status=outcome,
                content=content,
                error=error,
                generated_at=self._now(),
            )
        )
        self._metrics.inc_event(outcome)
        logger.info("Resume %s is %s (%s/%s)", event.resume_id, outcome, event.template, event.format)
        return outcome
