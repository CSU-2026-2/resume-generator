"""Integration tests against a real Kafka, enabled with TEST_KAFKA_BOOTSTRAP_SERVERS."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from kafka import KafkaConsumer, KafkaProducer
from kafka.admin import KafkaAdminClient
from kafka.structs import TopicPartition

from app.consumer import APPLIED, IGNORED, SKIPPED, ResumeResultConsumer, ResumeResultHandler
from app.kafka import CONTENT_TYPE_HEADER, KafkaEventPublisher
from app.metrics import MetricsRegistry
from app.repository import DatabaseUnavailableError, InMemoryProfileRepository, OutboxEvent
from app.relay import OutboxRelay

BOOTSTRAP = os.environ.get("TEST_KAFKA_BOOTSTRAP_SERVERS", "").strip()
USER_ID = "550e8400-e29b-41d4-a716-446655440000"
T0 = datetime(2026, 12, 13, 7, 12, tzinfo=timezone.utc)
TIMEOUT_SECONDS = 40.0


def wait_until(condition, timeout: float = TIMEOUT_SECONDS) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition was not reached in time")
        time.sleep(0.05)


@pytest.fixture()
def kafka():
    if not BOOTSTRAP:
        pytest.skip("Set TEST_KAFKA_BOOTSTRAP_SERVERS to run Kafka integration tests")
    suffix = uuid.uuid4().hex[:10]
    topics = {"generate": f"test-resume-generate-{suffix}", "generated": f"test-resume-generated-{suffix}"}
    admin = KafkaAdminClient(bootstrap_servers=BOOTSTRAP, client_id="profile-service-test")
    admin.create_topics(
        {
            topics["generate"]: {"num_partitions": 1, "replication_factor": 1},
            topics["generated"]: {"num_partitions": 2, "replication_factor": 1},
        }
    )
    try:
        yield SimpleNamespace(bootstrap=BOOTSTRAP, **topics)
    finally:
        admin.delete_topics(list(topics.values()))
        admin.close()


def request(repo: InMemoryProfileRepository, created_at: datetime = T0, topic: str = "resume.generate") -> str:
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
            topic=topic,
            key=USER_ID,
            payload={"resume_id": resume_id, "user_id": USER_ID, "template": "modern", "format": "html"},
            created_at=created_at,
        ),
    )
    return resume_id


def generated(resume_id: str, content: str = "<!doctype html><p>Resume</p>") -> bytes:
    return json.dumps(
        {
            "event_id": str(uuid.uuid4()),
            "resume_id": resume_id,
            "user_id": USER_ID,
            "status": "ready",
            "format": "html",
            "content": content,
            "error": None,
            "generated_at": "2026-12-13T07:12:03.000Z",
        }
    ).encode("utf-8")


def plain_producer() -> KafkaProducer:
    return KafkaProducer(bootstrap_servers=BOOTSTRAP, acks="all", allow_auto_create_topics=False)


def send(producer: KafkaProducer, topic: str, keys: list[str], values: list[bytes]) -> None:
    """Produce records in order. Records with one key land in one partition, so their order holds."""
    for key, value in zip(keys, values):
        producer.send(topic, key=key.encode("utf-8"), value=value).get(timeout=15)


def read_all(topic: str, count: int) -> list:
    consumer = KafkaConsumer(
        topic,
        bootstrap_servers=BOOTSTRAP,
        group_id=f"test-reader-{uuid.uuid4().hex[:8]}",
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        allow_auto_create_topics=False,
        bootstrap_timeout_ms=15000,
    )
    records = []
    try:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        while len(records) < count and time.monotonic() < deadline:
            for partition_records in consumer.poll(timeout_ms=1000).values():
                records.extend(partition_records)
    finally:
        consumer.close(autocommit=False)
    return records


def test_publisher_sends_the_contract_message(kafka):
    payload = {"resume_id": "r1", "profile": {"full_name": "Иван Петров"}}
    event = OutboxEvent(
        event_id=str(uuid.uuid4()),
        resume_id="r1",
        topic=kafka.generate,
        key=USER_ID,
        payload=payload,
        created_at=T0,
    )
    publisher = KafkaEventPublisher(bootstrap_servers=kafka.bootstrap, delivery_timeout_ms=10000, client_id="test-publisher")
    try:
        publisher.publish(event)
    finally:
        publisher.close()

    [record] = read_all(kafka.generate, 1)
    assert record.key == USER_ID.encode("utf-8")
    assert json.loads(record.value) == payload
    assert record.headers == [CONTENT_TYPE_HEADER]


def test_relay_drains_the_outbox_into_kafka(kafka):
    repo = InMemoryProfileRepository()
    first = request(repo, topic=kafka.generate)
    second = request(repo, T0 + timedelta(seconds=1), topic=kafka.generate)
    publisher = KafkaEventPublisher(bootstrap_servers=kafka.bootstrap, delivery_timeout_ms=10000, client_id="test-relay")
    relay = OutboxRelay(
        repo,
        publisher.publish,
        stop_event=threading.Event(),
        metrics=MetricsRegistry(),
        poll_interval_seconds=0.01,
        error_backoff_seconds=0.1,
    )
    try:
        wait_until(lambda: relay.tick() and repo.pending_events() == 0)
    finally:
        publisher.close()

    records = read_all(kafka.generate, 2)
    assert [json.loads(record.value)["resume_id"] for record in records] == [first, second]
    assert all(record.key == USER_ID.encode("utf-8") for record in records)


def run_worker_consumer(repo, metrics, kafka, group_id: str, **kwargs) -> tuple[threading.Thread, threading.Event]:
    stop_event = threading.Event()
    consumer = ResumeResultConsumer(
        ResumeResultHandler(repo, metrics),
        bootstrap_servers=kafka.bootstrap,
        stop_event=stop_event,
        metrics=metrics,
        error_backoff_seconds=0.2,
        topic=kafka.generated,
        group_id=group_id,
        poll_timeout_ms=300,
        **kwargs,
    )
    thread = threading.Thread(target=consumer.run, daemon=True)
    thread.start()
    return thread, stop_event


def test_consumer_applies_results_and_commits_every_partition(kafka):
    repo = InMemoryProfileRepository()
    known = request(repo)
    unknown = str(uuid.uuid4())
    # Keyed like the generator would: results of one resume stay in order within one partition.
    producer = plain_producer()
    send(
        producer,
        kafka.generated,
        keys=[known, "malformed", known, unknown],
        values=[generated(known), b"not json", generated(known, "<p>second</p>"), generated(unknown)],
    )
    producer.close()

    metrics = MetricsRegistry()
    group_id = f"test-profile-{uuid.uuid4().hex[:8]}"
    thread, stop_event = run_worker_consumer(repo, metrics, kafka, group_id)
    reader = KafkaConsumer(
        bootstrap_servers=kafka.bootstrap,
        group_id=group_id,
        enable_auto_commit=False,
        allow_auto_create_topics=False,
        bootstrap_timeout_ms=15000,
    )
    try:
        end_offsets = topic_end_offsets(kafka.generated)
        wait_until(lambda: all(reader.committed(partition) == end for partition, end in end_offsets.items()))
    finally:
        reader.close(autocommit=False)
    stop_event.set()
    thread.join(timeout=10)
    assert not thread.is_alive()

    stored = repo.get_resume(USER_ID, known)
    assert (stored.status, stored.content) == ("ready", "<!doctype html><p>Resume</p>")
    assert repo.get_resume(USER_ID, unknown) is None
    text = metrics.render_prometheus()
    assert f'profile_resume_events_total{{outcome="{APPLIED}"}} 1' in text
    assert f'profile_resume_events_total{{outcome="{IGNORED}"}} 1' in text
    assert f'profile_resume_events_total{{outcome="{SKIPPED}"}} 2' in text


def test_consumer_recovers_from_a_storage_failure(kafka, monkeypatch):
    repo = InMemoryProfileRepository()
    resumes = [request(repo, T0 + timedelta(seconds=index)) for index in range(4)]
    producer = plain_producer()
    send(producer, kafka.generated, keys=resumes, values=[generated(resume_id) for resume_id in resumes])
    producer.close()

    original = repo.update_resume_status
    failures = [1]

    def flaky(*args, **kwargs):
        if failures[0]:
            failures[0] -= 1
            raise DatabaseUnavailableError("database is down")
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "update_resume_status", flaky)

    metrics = MetricsRegistry()
    group_id = f"test-profile-{uuid.uuid4().hex[:8]}"
    thread, stop_event = run_worker_consumer(repo, metrics, kafka, group_id)

    wait_until(lambda: all(repo.get_resume(USER_ID, resume_id).status == "ready" for resume_id in resumes))
    stop_event.set()
    thread.join(timeout=10)
    assert not thread.is_alive()

    assert f'profile_resume_events_total{{outcome="error"}} 1' in metrics.render_prometheus()
    assert f'profile_resume_events_total{{outcome="{APPLIED}"}} 4' in metrics.render_prometheus()


def test_consumer_leaves_the_outbox_and_events_in_place_when_kafka_is_away(kafka):
    """The relay keeps events when no broker acknowledges them."""
    repo = InMemoryProfileRepository()
    request(repo)
    metrics = MetricsRegistry()
    relay = OutboxRelay(
        repo,
        KafkaEventPublisher(bootstrap_servers="127.0.0.1:59999", delivery_timeout_ms=1500, client_id="test").publish,
        stop_event=threading.Event(),
        metrics=metrics,
        poll_interval_seconds=0.01,
        error_backoff_seconds=0.01,
    )

    relay.tick()

    assert repo.pending_events() == 1
    assert 'profile_outbox_events_total{outcome="failed"} 1' in metrics.render_prometheus()


def topic_end_offsets(topic: str) -> dict[TopicPartition, int]:
    consumer = KafkaConsumer(bootstrap_servers=BOOTSTRAP, allow_auto_create_topics=False, bootstrap_timeout_ms=15000)
    try:
        count = len(consumer.partitions_for_topic(topic))
        return dict(consumer.end_offsets([TopicPartition(topic, index) for index in range(count)]))
    finally:
        consumer.close(autocommit=False)
