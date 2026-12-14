"""Reads resume.generate events from Kafka and hands them to the generator."""
from __future__ import annotations

import logging
import threading
from typing import Callable

from kafka import KafkaConsumer
from kafka.structs import OffsetAndMetadata

from app.events import GENERATE_TOPIC
from app.generator import ResumeGenerator
from app.metrics import MetricsRegistry

logger = logging.getLogger("generator-service")

CONSUMER_GROUP = "generator-service"
FAILED = "error"


class GenerateConsumer:
    """Reads `resume.generate`, publishes each result, then commits its offset.

    Offsets are committed per partition, once every record of that partition from one poll is
    published. After any failure the consumer is replaced: the new one starts from the
    committed offsets, so records whose result was not acknowledged are rendered again.
    On shutdown the loop ends after the record being processed and the consumer leaves the
    group, which hands its partitions over without waiting for the session timeout.
    """

    def __init__(
        self,
        generator: ResumeGenerator,
        *,
        bootstrap_servers: str,
        stop_event: threading.Event,
        metrics: MetricsRegistry,
        error_backoff_seconds: float,
        topic: str = GENERATE_TOPIC,
        group_id: str = CONSUMER_GROUP,
        client_id: str = "generator-service",
        max_poll_records: int = 10,
        poll_timeout_ms: int = 1000,
        commit_timeout_ms: int = 10000,
        kafka_reachable: Callable[[], bool] | None = None,
        consumer_factory: Callable[[], object] | None = None,
    ) -> None:
        self._generator = generator
        self._bootstrap_servers = bootstrap_servers
        self._stop_event = stop_event
        self._metrics = metrics
        self._error_backoff_seconds = error_backoff_seconds
        self._topic = topic
        self._group_id = group_id
        self._client_id = client_id
        self._max_poll_records = max_poll_records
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
            batches = consumer.poll(timeout_ms=self._poll_timeout_ms, max_records=self._max_poll_records)
            for partition, records in batches.items():
                processed = 0
                for record in records:
                    if self._stop_event.is_set():
                        break
                    self._generator.handle(record.value)
                    processed += 1
                if processed:
                    consumer.commit(
                        {partition: OffsetAndMetadata(records[processed - 1].offset + 1)},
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
            max_poll_records=self._max_poll_records,
            allow_auto_create_topics=False,
            bootstrap_timeout_ms=10000,
        )

    def _pause(self) -> None:
        self._stop_event.wait(self._error_backoff_seconds)

    def _fail(self, message: str) -> None:
        self._metrics.inc_event(FAILED)
        logger.warning("%s; retrying in %.0f s", message, self._error_backoff_seconds)
        self._pause()

    def _close(self, consumer) -> None:
        try:
            consumer.close(autocommit=False, timeout_ms=self._commit_timeout_ms)
        except Exception:
            logger.warning("Could not close the Kafka consumer cleanly", exc_info=True)
