"""Tests for the resume.generated handler and consumer loop, run against a fake broker."""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from kafka.structs import OffsetAndMetadata, TopicPartition

from app.consumer import APPLIED, IGNORED, SKIPPED, ResumeResultConsumer, ResumeResultHandler
from app.metrics import MetricsRegistry
from app.repository import DatabaseUnavailableError, InMemoryProfileRepository, OutboxEvent

USER_ID = "550e8400-e29b-41d4-a716-446655440000"
NOW = datetime(2026, 12, 13, 7, 12, tzinfo=timezone.utc)
PARTITION_0 = TopicPartition("resume.generated", 0)
PARTITION_1 = TopicPartition("resume.generated", 1)


def queued_resume(repo: InMemoryProfileRepository) -> str:
    resume_id = str(uuid.uuid4())
    repo.create_resume_request(
        USER_ID,
        resume_id=resume_id,
        template="modern",
        fmt="html",
        created_at=NOW,
        event=OutboxEvent(
            event_id=str(uuid.uuid4()),
            resume_id=resume_id,
            topic="resume.generate",
            key=USER_ID,
            payload={"resume_id": resume_id},
            created_at=NOW,
        ),
    )
    return resume_id


def generated(resume_id: str, status: str = "ready", **fields) -> bytes:
    body = {
        "event_id": str(uuid.uuid4()),
        "resume_id": resume_id,
        "user_id": USER_ID,
        "status": status,
        "format": "html",
        "content": None,
        "error": None,
        "generated_at": "2026-12-13T07:12:03.000Z",
    }
    body.update(fields)
    if status == "ready" and body["content"] is None:
        body["content"] = "<!doctype html><p>Resume</p>"
    return json.dumps(body).encode("utf-8")


@pytest.fixture()
def repo() -> InMemoryProfileRepository:
    return InMemoryProfileRepository()


@pytest.fixture()
def metrics() -> MetricsRegistry:
    return MetricsRegistry()


@pytest.fixture()
def handler(repo, metrics) -> ResumeResultHandler:
    return ResumeResultHandler(repo, metrics)


def test_ready_event_applies_content(repo, handler, metrics):
    resume_id = queued_resume(repo)

    assert handler.handle(generated(resume_id)) == APPLIED

    stored = repo.get_resume(USER_ID, resume_id)
    assert (stored.status, stored.content, stored.error) == ("ready", "<!doctype html><p>Resume</p>", None)
    assert f'profile_resume_events_total{{outcome="{APPLIED}"}} 1' in metrics.render_prometheus()


def test_failed_event_applies_error(repo, handler):
    resume_id = queued_resume(repo)

    assert handler.handle(generated(resume_id, "failed", error="LLM quota exceeded")) == APPLIED

    stored = repo.get_resume(USER_ID, resume_id)
    assert (stored.status, stored.content, stored.error) == ("failed", None, "LLM quota exceeded")

    other = queued_resume(repo)
    handler.handle(generated(other, "failed"))
    assert repo.get_resume(USER_ID, other).error == "Generation failed"


def test_processing_event_moves_the_resume(repo, handler):
    resume_id = queued_resume(repo)

    assert handler.handle(generated(resume_id, "processing")) == APPLIED

    stored = repo.get_resume(USER_ID, resume_id)
    assert (stored.status, stored.content) == ("processing", None)


def test_repeated_and_late_events_change_nothing(repo, handler, metrics):
    resume_id = queued_resume(repo)

    assert handler.handle(generated(resume_id)) == APPLIED
    assert handler.handle(generated(resume_id, content="<!doctype html><p>Other</p>")) == IGNORED
    assert handler.handle(generated(resume_id, "processing")) == IGNORED
    assert handler.handle(generated(resume_id, "failed", error="late")) == IGNORED

    stored = repo.get_resume(USER_ID, resume_id)
    assert (stored.status, stored.content, stored.error) == ("ready", "<!doctype html><p>Resume</p>", None)
    assert f'profile_resume_events_total{{outcome="{IGNORED}"}} 3' in metrics.render_prometheus()


def test_out_of_order_ready_wins_over_processing(repo, handler):
    resume_id = queued_resume(repo)

    handler.handle(generated(resume_id))
    handler.handle(generated(resume_id, "processing"))

    assert repo.get_resume(USER_ID, resume_id).status == "ready"


def test_unknown_resume_is_skipped(repo, handler, metrics):
    assert handler.handle(generated(str(uuid.uuid4()))) == SKIPPED

    assert f'profile_resume_events_total{{outcome="{SKIPPED}"}} 1' in metrics.render_prometheus()


@pytest.mark.parametrize(
    "value",
    [
        None,
        b"",
        b"not json",
        b"[]",
        b"{}",
        b'{"event_id": "e", "resume_id": "r", "user_id": "u", "status": "done"}',
        b'{"event_id": "e", "resume_id": "r", "user_id": "u", "status": "ready"}',
    ],
)
def test_malformed_events_are_skipped(repo, handler, value):
    resume_id = queued_resume(repo)

    assert handler.handle(value) == SKIPPED

    assert repo.get_resume(USER_ID, resume_id).status == "queued"


def test_storage_error_propagates(repo, handler):
    resume_id = queued_resume(repo)
    repo.healthy = False

    with pytest.raises(DatabaseUnavailableError):
        handler.handle(generated(resume_id))


class FakeBroker:
    """Stands in for Kafka: hands out records per partition, starting from committed offsets."""

    def __init__(self, records: dict[TopicPartition, list[bytes]]):
        self.records = records
        self.committed: dict[TopicPartition, int] = {}
        self.opened = 0
        self.on_idle = lambda: None
        self.first_commit_error: Exception | None = None
        self.consumers: list[FakeConsumer] = []

    def consumer(self) -> FakeConsumer:
        self.opened += 1
        consumer = FakeConsumer(self)
        self.consumers.append(consumer)
        return consumer


class FakeConsumer:
    """Follows the kafka-python calls the worker makes. Like the real one, a poll moves the
    read position past the returned records while only a commit moves the committed offset."""

    def __init__(self, broker: FakeBroker):
        self._broker = broker
        self._positions = dict(broker.committed)
        self._idle_polls = 0
        self.closed = False
        self.commits: list[dict] = []

    def poll(self, timeout_ms=0, max_records=None, update_offsets=True):
        batches = {}
        for partition, values in self._broker.records.items():
            start = self._positions.get(partition, 0)
            if start < len(values):
                batches[partition] = [
                    SimpleNamespace(topic=partition.topic, partition=partition.partition, offset=offset, value=value)
                    for offset, value in enumerate(values)
                    if offset >= start
                ]
                self._positions[partition] = len(values)
        if not batches:
            self._idle_polls += 1
            if self._idle_polls >= 2:
                self._broker.on_idle()
        return batches

    def commit(self, offsets=None, timeout_ms=None):
        if self._broker.first_commit_error is not None:
            error, self._broker.first_commit_error = self._broker.first_commit_error, None
            raise error
        self.commits.append(dict(offsets or {}))
        for partition, position in (offsets or {}).items():
            self._broker.committed[partition] = position.offset
            self._positions[partition] = position.offset

    def close(self, autocommit=True, timeout_ms=None):
        self.closed = True


def run_consumer(handler, broker, metrics, stop_event, **kwargs) -> threading.Thread:
    consumer = ResumeResultConsumer(
        handler,
        bootstrap_servers="unused:9092",
        stop_event=stop_event,
        metrics=metrics,
        error_backoff_seconds=0.01,
        consumer_factory=kwargs.pop("consumer_factory", broker.consumer),
        **kwargs,
    )
    thread = threading.Thread(target=consumer.run, daemon=True)
    thread.start()
    return thread


def stop_when_idle(broker, stop_event) -> None:
    broker.on_idle = stop_event.set


def finish(thread: threading.Thread) -> None:
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_reads_every_partition_and_commits_per_partition(metrics):
    broker = FakeBroker({PARTITION_0: [b"", b""], PARTITION_1: [b"", b"", b""]})
    handled: list[bytes] = []
    stop_event = threading.Event()
    stop_when_idle(broker, stop_event)

    class Counting:
        def handle(self, value: bytes) -> str:
            handled.append(value)
            return SKIPPED

    thread = run_consumer(Counting(), broker, metrics, stop_event)
    finish(thread)

    assert len(handled) == 5
    assert broker.committed == {PARTITION_0: 2, PARTITION_1: 3}
    [consumer] = broker.consumers
    assert consumer.commits == [
        {PARTITION_0: OffsetAndMetadata(2)},
        {PARTITION_1: OffsetAndMetadata(3)},
    ]
    assert consumer.closed is True


def test_failure_replaces_the_consumer_and_nothing_is_skipped(repo, metrics):
    resume_0, resume_1 = queued_resume(repo), queued_resume(repo)
    broker = FakeBroker(
        {
            PARTITION_0: [generated(resume_0), generated(resume_0), b"not json"],
            PARTITION_1: [generated(resume_1)],
        }
    )
    calls: list[bytes] = []

    class FailingOnce:
        def __init__(self, inner: ResumeResultHandler):
            self._inner = inner

        def handle(self, value: bytes) -> str:
            calls.append(value)
            if len(calls) == 2:
                raise DatabaseUnavailableError("database is down")
            return self._inner.handle(value)

    stop_event = threading.Event()
    stop_when_idle(broker, stop_event)
    thread = run_consumer(FailingOnce(ResumeResultHandler(repo, metrics)), broker, metrics, stop_event)
    finish(thread)

    assert broker.opened == 2
    assert len(calls) == 2 + 4
    assert repo.get_resume(USER_ID, resume_0).status == "ready"
    assert repo.get_resume(USER_ID, resume_1).status == "ready"
    assert broker.committed == {PARTITION_0: 3, PARTITION_1: 1}
    assert f'profile_resume_events_total{{outcome="error"}} 1' in metrics.render_prometheus()


def test_commit_failure_replaces_the_consumer(repo, metrics):
    resume_0 = queued_resume(repo)
    broker = FakeBroker({PARTITION_0: [generated(resume_0)]})
    broker.first_commit_error = RuntimeError("coordinator moved")
    stop_event = threading.Event()
    stop_when_idle(broker, stop_event)

    thread = run_consumer(ResumeResultHandler(repo, metrics), broker, metrics, stop_event)
    finish(thread)

    assert broker.opened == 2
    assert broker.committed == {PARTITION_0: 1}
    assert f'profile_resume_events_total{{outcome="error"}} 1' in metrics.render_prometheus()
    assert repo.get_resume(USER_ID, resume_0).status == "ready"


def test_stop_in_the_middle_of_a_batch_commits_what_was_applied(repo, metrics):
    resume_0, resume_1 = queued_resume(repo), queued_resume(repo)
    broker = FakeBroker({PARTITION_0: [generated(resume_0), generated(resume_0)], PARTITION_1: [generated(resume_1)]})
    stop_event = threading.Event()

    class StopAfterFirst:
        def __init__(self, inner: ResumeResultHandler):
            self._inner = inner
            self.seen: list[bytes] = []

        def handle(self, value: bytes) -> str:
            self.seen.append(value)
            outcome = self._inner.handle(value)
            stop_event.set()
            return outcome

    stopping = StopAfterFirst(ResumeResultHandler(repo, metrics))
    thread = run_consumer(stopping, broker, metrics, stop_event)
    finish(thread)

    assert len(stopping.seen) == 1
    assert broker.committed == {PARTITION_0: 1}
    assert broker.consumers[0].closed is True


def test_unreachable_kafka_is_waited_for_without_creating_a_consumer(handler, metrics):
    broker = FakeBroker({PARTITION_0: [b""]})
    stop_event = threading.Event()
    checks: list[bool] = []

    def unreachable() -> bool:
        checks.append(True)
        if len(checks) == 3:
            stop_event.set()
        return False

    thread = run_consumer(handler, broker, metrics, stop_event, kafka_reachable=unreachable)
    finish(thread)

    assert len(checks) == 3
    assert broker.opened == 0


def test_consumer_start_failure_is_retried(handler, metrics):
    stop_event = threading.Event()
    broker = FakeBroker({PARTITION_0: []})
    stop_when_idle(broker, stop_event)
    attempts: list[int] = []

    def factory():
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise RuntimeError("no brokers available")
        return broker.consumer()

    thread = run_consumer(handler, broker, metrics, stop_event, consumer_factory=factory)
    finish(thread)

    assert len(attempts) == 2
    assert f'profile_resume_events_total{{outcome="error"}} 1' in metrics.render_prometheus()
