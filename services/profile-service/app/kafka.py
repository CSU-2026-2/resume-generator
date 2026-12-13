"""Kafka clients used by the profile-service worker."""
from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable

from kafka import KafkaProducer

from app.repository import OutboxEvent

CONTENT_TYPE_HEADER = ("content-type", b"application/json")


class KafkaEventPublisher:
    """Publishes outbox events and waits until the broker acknowledges each one.

    The relay marks an event as published only after `publish` returns, so a message the
    broker never acknowledged stays in the outbox and is sent again.
    """

    def __init__(self, *, bootstrap_servers: str, delivery_timeout_ms: int, client_id: str) -> None:
        self._bootstrap_servers = bootstrap_servers
        self._client_id = client_id
        self._delivery_timeout_ms = delivery_timeout_ms
        self._producer: KafkaProducer | None = None

    def publish(self, event: OutboxEvent) -> None:
        producer = self._ensure_producer()
        future = producer.send(
            event.topic,
            key=event.key.encode("utf-8"),
            value=json.dumps(event.payload, ensure_ascii=False).encode("utf-8"),
            headers=[CONTENT_TYPE_HEADER],
        )
        future.get(timeout=self._delivery_timeout_ms / 1000)

    def close(self, timeout_ms: int = 5000) -> None:
        if self._producer is not None:
            self._producer.close(timeout=timeout_ms / 1000)
            self._producer = None

    def _ensure_producer(self) -> KafkaProducer:
        if self._producer is None:
            self._producer = KafkaProducer(
                bootstrap_servers=self._bootstrap_servers,
                client_id=self._client_id,
                acks="all",
                enable_idempotence=True,
                delivery_timeout_ms=self._delivery_timeout_ms,
                request_timeout_ms=self._delivery_timeout_ms // 2,
                max_block_ms=self._delivery_timeout_ms,
                bootstrap_timeout_ms=self._delivery_timeout_ms,
                linger_ms=5,
                allow_auto_create_topics=False,
            )
        return self._producer


class KafkaHealth:
    """Tells whether the Kafka broker accepts connections.

    Kubernetes probes ask often, so a result is reused for `cache_seconds`. The worker also
    consults it before creating a consumer: kafka-python leaves a thread behind when a
    consumer fails to connect while it is being created.
    """

    def __init__(
        self,
        *,
        bootstrap_servers: str,
        cache_seconds: float = 5.0,
        connect_timeout: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._endpoints: list[tuple[str, int]] = []
        for item in bootstrap_servers.split(","):
            host, _, port = item.strip().partition(":")
            self._endpoints.append((host, int(port)))
        self._cache_seconds = cache_seconds
        self._connect_timeout = connect_timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._checked_at: float | None = None
        self._reachable = False

    def reachable(self) -> bool:
        with self._lock:
            if self._checked_at is not None and self._clock() - self._checked_at < self._cache_seconds:
                return self._reachable
            self._reachable = self._probe()
            self._checked_at = self._clock()
            return self._reachable

    def _probe(self) -> bool:
        for endpoint in self._endpoints:
            try:
                with socket.create_connection(endpoint, timeout=self._connect_timeout):
                    return True
            except OSError:
                continue
        return False
