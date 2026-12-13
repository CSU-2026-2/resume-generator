"""Tests for the outbox relay."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.metrics import OUTBOX_PENDING, MetricsRegistry
from app.repository import InMemoryProfileRepository, OutboxEvent
from app.relay import OutboxRelay

USER_ID = "550e8400-e29b-41d4-a716-446655440000"
T0 = datetime(2026, 12, 13, 7, 12, tzinfo=timezone.utc)


def request(repo: InMemoryProfileRepository, created_at: datetime) -> str:
    resume_id = str(uuid.uuid4())
    repo.create_resume_request(
        USER_ID,
        resume_id=resume_id,
        template="modern",
        fmt="html",
        created_at=created_at,
        event=OutboxEvent(
            event_id=str(uuid.uuid4()),
            resume_id=resume_id,
            topic="resume.generate",
            key=USER_ID,
            payload={"resume_id": resume_id},
            created_at=created_at,
        ),
    )
    return resume_id


@pytest.fixture()
def repo() -> InMemoryProfileRepository:
    repo = InMemoryProfileRepository()
    request(repo, T0 + timedelta(seconds=1))
    request(repo, T0)
    return repo


@pytest.fixture()
def metrics() -> MetricsRegistry:
    return MetricsRegistry()


def build(repo, metrics, publish, stop_event=None, **kwargs) -> OutboxRelay:
    return OutboxRelay(
        repo,
        publish,
        stop_event=stop_event or threading.Event(),
        metrics=metrics,
        poll_interval_seconds=kwargs.pop("poll_interval_seconds", 0.01),
        error_backoff_seconds=kwargs.pop("error_backoff_seconds", 0.01),
        **kwargs,
    )


def test_tick_publishes_pending_events_oldest_first(repo, metrics):
    published: list[OutboxEvent] = []

    assert build(repo, metrics, published.append).tick() is True

    assert [event.created_at for event in published] == [T0, T0 + timedelta(seconds=1)]
    assert repo.pending_events() == 0
    text = metrics.render_prometheus()
    assert 'profile_outbox_events_total{outcome="published"} 2' in text
    assert f"{OUTBOX_PENDING} 0" in text


def test_second_tick_has_nothing_to_publish(repo, metrics):
    published: list[OutboxEvent] = []
    relay = build(repo, metrics, published.append)
    relay.tick()

    relay.tick()

    assert len(published) == 2
    assert 'profile_outbox_events_total{outcome="published"} 2' in metrics.render_prometheus()


def test_failed_publish_keeps_events_and_is_retried(repo, metrics):
    attempts: list[OutboxEvent] = []

    def failing(event: OutboxEvent) -> None:
        attempts.append(event)
        raise RuntimeError("broker down")

    assert build(repo, metrics, failing).tick() is False

    assert len(attempts) == 1
    assert repo.pending_events() == 2
    assert 'profile_outbox_events_total{outcome="failed"} 1' in metrics.render_prometheus()

    published: list[OutboxEvent] = []
    assert build(repo, metrics, published.append).tick() is True
    assert len(published) == 2
    assert repo.pending_events() == 0


def test_database_failure_is_reported(repo, metrics):
    repo.healthy = False

    assert build(repo, metrics, lambda event: None).tick() is False

    assert 'profile_outbox_events_total{outcome="failed"} 1' in metrics.render_prometheus()


def test_run_returns_once_stopped_after_finishing_its_batch(repo, metrics):
    stop_event = threading.Event()
    published: list[OutboxEvent] = []

    def publish(event: OutboxEvent) -> None:
        published.append(event)
        stop_event.set()

    build(repo, metrics, publish, stop_event).run()

    assert len(published) == 2
    assert repo.pending_events() == 0


def test_run_keeps_going_through_failures(repo, metrics):
    stop_event = threading.Event()
    calls: list[OutboxEvent] = []

    def publish(event: OutboxEvent) -> None:
        calls.append(event)
        if len(calls) <= 2:
            raise RuntimeError("broker down")
        stop_event.set()

    build(repo, metrics, publish, stop_event).run()

    assert len(calls) == 4
    assert repo.pending_events() == 0
    text = metrics.render_prometheus()
    assert 'profile_outbox_events_total{outcome="failed"} 2' in text
    assert 'profile_outbox_events_total{outcome="published"} 2' in text
