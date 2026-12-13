"""Reads resume.generated events from Kafka and applies them to storage."""
from __future__ import annotations

import logging
import threading
from typing import Callable, Literal

from kafka import KafkaConsumer
from kafka.structs import OffsetAndMetadata
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.metrics import MetricsRegistry
from app.repository import ProfileRepository

logger = logging.getLogger("profile-service")

GENERATED_TOPIC = "resume.generated"
CONSUMER_GROUP = "profile-service"

APPLIED = "applied"
IGNORED = "ignored"
SKIPPED = "skipped"
FAILED = "error"


class ResumeGeneratedEvent(BaseModel):
    """Body of a `resume.generated` event, as agreed in the contract."""

    model_config = ConfigDict(extra="ignore")

    event_id: str = Field(min_length=1, max_length=64)
    resume_id: str = Field(min_length=1, max_length=64)
    user_id: str = Field(min_length=1, max_length=64)
    status: Literal["processing", "ready", "failed"]
    format: str | None = Field(default=None, max_length=16)
    content: str | None = None
    error: str | None = None
    generated_at: str | None = None

    @model_validator(mode="after")
    def _ready_requires_content(self) -> ResumeGeneratedEvent:
        if self.status == "ready" and not self.content:
            raise ValueError("a ready resume must carry content")
        return self


class ResumeResultHandler:
    """Applies one `resume.generated` event to storage.

    Storage guards the resume lifecycle, so an event that is repeated, late or out of
    order changes nothing. Malformed events and events for unknown resumes are skipped.
    Storage errors propagate, so that the record is read again later.
    """

    def __init__(self, repository: ProfileRepository, metrics: MetricsRegistry) -> None:
        self._repository = repository
        self._metrics = metrics

    def handle(self, value: bytes | None) -> str:
        """Apply one record and return its outcome: applied, ignored or skipped."""
        event = _parse_event(value)
        if event is None:
            logger.warning("Skipping a malformed %s event", GENERATED_TOPIC)
            self._metrics.inc_resume_event(SKIPPED)
            return SKIPPED

        content = event.content if event.status == "ready" else None
        error = (event.error or "Generation failed") if event.status == "failed" else None
        update = self._repository.update_resume_status(
            event.resume_id,
            status=event.status,
            content=content,
            error=error,
        )
        if update is None:
            logger.warning("Skipping event %s: resume %s is unknown", event.event_id, event.resume_id)
            self._metrics.inc_resume_event(SKIPPED)
            return SKIPPED

        if update.changed:
            self._metrics.inc_resume_event(APPLIED)
            return APPLIED
        logger.info("Ignoring event %s: resume %s is already %s", event.event_id, event.resume_id, update.resume.status)
        self._metrics.inc_resume_event(IGNORED)
        return IGNORED


def _parse_event(value: bytes | None) -> ResumeGeneratedEvent | None:
    if value is None:
        return None
    try:
        return ResumeGeneratedEvent.model_validate_json(value)
    except ValidationError:
        return None


class ResumeResultConsumer:
    """Reads `resume.generated` and applies each record before committing its offset.

    Offsets are committed per partition, once all records of that partition from one poll
    are applied. After any failure the consumer is replaced: the new one starts from the
    committed offsets, so records that were not applied or not committed are read again.
    """

    def __init__(
        self,
        handler: ResumeResultHandler,
        *,
        bootstrap_servers: str,
        stop_event: threading.Event,
        metrics: MetricsRegistry,
        error_backoff_seconds: float,
        topic: str = GENERATED_TOPIC,
        group_id: str = CONSUMER_GROUP,
        client_id: str = "profile-service-worker",
        poll_timeout_ms: int = 1000,
        commit_timeout_ms: int = 10000,
        kafka_reachable: Callable[[], bool] | None = None,
        consumer_factory: Callable[[], object] | None = None,
    ) -> None:
        self._handler = handler
        self._bootstrap_servers = bootstrap_servers
        self._stop_event = stop_event
        self._metrics = metrics
        self._error_backoff_seconds = error_backoff_seconds
        self._topic = topic
        self._group_id = group_id
        self._client_id = client_id
        self._poll_timeout_ms = poll_timeout_ms
        self._commit_timeout_ms = commit_timeout_ms
        self._kafka_reachable = kafka_reachable or (lambda: True)
        self._consumer_factory = consumer_factory

    def run(self) -> None:
        while not self._stop_event.is_set():
            if not self._kafka_reachable():
                self._pause()
                continue
            try:
                consumer = self._open_consumer()
            except Exception as exc:
                self._fail(f"cannot start the Kafka consumer: {type(exc).__name__}: {exc}")
                continue
            try:
                self._read(consumer)
                return
            except Exception as exc:
                self._fail(f"reading {self._topic} stopped: {type(exc).__name__}: {exc}")
            finally:
                self._close(consumer)

    def _read(self, consumer) -> None:
        while not self._stop_event.is_set():
            batches = consumer.poll(timeout_ms=self._poll_timeout_ms)
            for partition, records in batches.items():
                applied = 0
                for record in records:
                    if self._stop_event.is_set():
                        break
                    self._handler.handle(record.value)
                    applied += 1
                if applied:
                    consumer.commit(
                        {partition: OffsetAndMetadata(records[applied - 1].offset + 1)},
                        timeout_ms=self._commit_timeout_ms,
                    )

    def _open_consumer(self):
        if self._consumer_factory is not None:
            return self._consumer_factory()
        return KafkaConsumer(
            self._topic,
            bootstrap_servers=self._bootstrap_servers,
            client_id=self._client_id,
            group_id=self._group_id,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            max_poll_records=100,
            allow_auto_create_topics=False,
            bootstrap_timeout_ms=10000,
        )

    def _pause(self) -> None:
        self._stop_event.wait(self._error_backoff_seconds)

    def _fail(self, message: str) -> None:
        self._metrics.inc_resume_event(FAILED)
        logger.warning("%s; retrying in %.0f s", message, self._error_backoff_seconds)
        self._pause()

    def _close(self, consumer) -> None:
        try:
            consumer.close(autocommit=False, timeout_ms=self._commit_timeout_ms)
        except Exception:
            logger.warning("Could not close the Kafka consumer cleanly", exc_info=True)
