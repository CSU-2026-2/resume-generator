"""Tests for the consumer loop, run against a fake broker."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

from kafka.structs import OffsetAndMetadata, TopicPartition

from app.consumer import GenerateConsumer
from app.generator import ResumeGenerator
from app.metrics import MetricsRegistry

PARTITION_0 = TopicPartition("resume.generate", 0)
PARTITION_1 = TopicPartition("resume.generate", 1)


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
    """Follows the kafka-python calls the service makes. Like the real one, a poll moves the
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


def recording_generator(published: list[bytes], metrics: MetricsRegistry | None = None) -> ResumeGenerator:
    def render(event) -> str:
        published.append(event.resume_id)
        return "DOC"

    return ResumeGenerator(render, lambda event: None, metrics or MetricsRegistry())


def run_consumer(generator: ResumeGenerator, broker: FakeBroker, metrics: MetricsRegistry, stop_event: threading.Event, **kwargs) -> threading.Thread:
    consumer = GenerateConsumer(
        generator,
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


def stop_when_idle(broker: FakeBroker, stop_event: threading.Event) -> None:
    broker.on_idle = stop_event.set


def finish(thread: threading.Thread) -> None:
    thread.join(timeout=5)
    assert not thread.is_alive()


def request(resume_id: str) -> bytes:
    return json.dumps(
        {
            "event_id": f"e-{resume_id}",
            "resume_id": resume_id,
            "user_id": "u1",
            "template": "modern",
            "format": "html",
            "profile": {"full_name": "Иван Петров"},
        }
    ).encode("utf-8")


def test_reads_every_partition_and_commits_per_partition():
    metrics = MetricsRegistry()
    broker = FakeBroker({PARTITION_0: [request("a"), request("b")], PARTITION_1: [request("c"), request("d"), request("e")]})
    rendered: list[str] = []
    stop_event = threading.Event()
    stop_when_idle(broker, stop_event)

    thread = run_consumer(recording_generator(rendered, metrics), broker, metrics, stop_event)
    finish(thread)

    assert sorted(rendered) == ["a", "b", "c", "d", "e"]
    assert broker.committed == {PARTITION_0: 2, PARTITION_1: 3}
    [consumer] = broker.consumers
    assert consumer.commits == [
        {PARTITION_0: OffsetAndMetadata(2)},
        {PARTITION_1: OffsetAndMetadata(3)},
    ]
    assert consumer.closed is True


def test_publish_failure_replaces_the_consumer_and_nothing_is_skipped():
    metrics = MetricsRegistry()
    broker = FakeBroker({PARTITION_0: [request("a"), request("b"), b"not json"], PARTITION_1: [request("c")]})
    calls: list[bytes] = []

    class FailingOnce:
        def __init__(self, inner: ResumeGenerator):
            self._inner = inner
            self.calls = 0

        def handle(self, value: bytes) -> str:
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("broker down")
            return self._inner.handle(value)

    stop_event = threading.Event()
    stop_when_idle(broker, stop_event)
    thread = run_consumer(FailingOnce(recording_generator([], metrics)), broker, metrics, stop_event)
    finish(thread)

    assert broker.opened == 2
    assert broker.committed == {PARTITION_0: 3, PARTITION_1: 1}
    assert 'generator_events_total{outcome="error"} 1' in metrics.render_prometheus()


def test_commit_failure_replaces_the_consumer():
    metrics = MetricsRegistry()
    broker = FakeBroker({PARTITION_0: [request("a")]})
    broker.first_commit_error = RuntimeError("coordinator moved")
    stop_event = threading.Event()
    stop_when_idle(broker, stop_event)

    thread = run_consumer(recording_generator([], metrics), broker, metrics, stop_event)
    finish(thread)

    assert broker.opened == 2
    assert broker.committed == {PARTITION_0: 1}
    assert 'generator_events_total{outcome="error"} 1' in metrics.render_prometheus()


def test_stop_in_the_middle_of_a_batch_commits_what_was_published():
    metrics = MetricsRegistry()
    broker = FakeBroker({PARTITION_0: [request("a"), request("b")], PARTITION_1: [request("c")]})
    stop_event = threading.Event()

    class StopAfterFirst:
        def __init__(self, inner: ResumeGenerator):
            self._inner = inner
            self.seen: list[bytes] = []

        def handle(self, value: bytes) -> str:
            self.seen.append(value)
            outcome = self._inner.handle(value)
            stop_event.set()
            return outcome

    stopping = StopAfterFirst(recording_generator([], metrics))
    thread = run_consumer(stopping, broker, metrics, stop_event)
    finish(thread)

    assert len(stopping.seen) == 1
    assert broker.committed == {PARTITION_0: 1}
    assert broker.consumers[0].closed is True


def test_unreachable_kafka_is_waited_for_without_creating_a_consumer():
    metrics = MetricsRegistry()
    broker = FakeBroker({PARTITION_0: [request("a")]})
    stop_event = threading.Event()
    checks: list[bool] = []

    def unreachable() -> bool:
        checks.append(True)
        if len(checks) == 3:
            stop_event.set()
        return False

    thread = run_consumer(recording_generator([], metrics), broker, metrics, stop_event, kafka_reachable=unreachable)
    finish(thread)

    assert len(checks) == 3
    assert broker.opened == 0


def test_consumer_start_failure_is_retried():
    metrics = MetricsRegistry()
    stop_event = threading.Event()
    broker = FakeBroker({PARTITION_0: []})
    stop_when_idle(broker, stop_event)
    attempts: list[int] = []

    def factory():
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise RuntimeError("no brokers available")
        return broker.consumer()

    thread = run_consumer(recording_generator([], metrics), broker, metrics, stop_event, consumer_factory=factory)
    finish(thread)

    assert len(attempts) == 2
    assert 'generator_events_total{outcome="error"} 1' in metrics.render_prometheus()
