"""Integration tests against a real Kafka, enabled with TEST_KAFKA_BOOTSTRAP_SERVERS."""
from __future__ import annotations

import json
import os
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from kafka import KafkaConsumer, KafkaProducer
from kafka.admin import KafkaAdminClient
from kafka.errors import TopicAlreadyExistsError

from app.config import Settings
from app.main import create_app

BOOTSTRAP = os.environ.get("TEST_KAFKA_BOOTSTRAP_SERVERS", "").strip()
GENERATE_TOPIC = "resume.generate"
GENERATED_TOPIC = "resume.generated"
USER_ID = "550e8400-e29b-41d4-a716-446655440000"
TIMEOUT_SECONDS = 60.0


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
    admin = KafkaAdminClient(bootstrap_servers=BOOTSTRAP, client_id="generator-service-test")
    created: list[str] = []
    for topic, partitions in ((GENERATE_TOPIC, 3), (GENERATED_TOPIC, 1)):
        try:
            admin.create_topics({topic: {"num_partitions": partitions, "replication_factor": 1}})
            created.append(topic)
        except TopicAlreadyExistsError:
            pass
    producer = KafkaProducer(bootstrap_servers=BOOTSTRAP, acks="all")
    try:
        yield SimpleNamespace(bootstrap=BOOTSTRAP, producer=producer)
    finally:
        producer.close()
        if created:
            admin.delete_topics(created)
        admin.close()


@pytest.fixture()
def results(kafka):
    return Results()


class Results:
    """Reads every resume.generated record from the beginning under a private group."""

    def __init__(self) -> None:
        self._consumer = KafkaConsumer(
            GENERATED_TOPIC,
            bootstrap_servers=BOOTSTRAP,
            group_id=f"generator-test-{uuid.uuid4().hex[:8]}",
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )
        self.by_resume: dict[str, list[dict]] = {}

    def refresh(self) -> None:
        for batch in self._consumer.poll(timeout_ms=200).values():
            for record in batch:
                payload = json.loads(record.value)
                self.by_resume.setdefault(payload["resume_id"], []).append(payload)

    def has(self, resume_id: str, status: str) -> bool:
        self.refresh()
        return any(item["status"] == status for item in self.by_resume.get(resume_id, []))

    def count(self, status: str) -> int:
        self.refresh()
        return sum(1 for items in self.by_resume.values() for item in items if item["status"] == status)

    def close(self) -> None:
        self._consumer.close()


def publish(kafka, resume_id: str, **overrides) -> None:
    body = {
        "event_id": str(uuid.uuid4()),
        "resume_id": resume_id,
        "user_id": USER_ID,
        "template": "modern",
        "format": "html",
        "profile": {"full_name": "Иван Петров", "title": "Backend Engineer", "skills": ["Python"]},
    }
    body.update(overrides)
    kafka.producer.send(GENERATE_TOPIC, key=USER_ID.encode("utf-8"), value=json.dumps(body).encode("utf-8")).get(timeout=10)


def run_service(kafka) -> TestClient:
    settings = Settings(kafka_bootstrap_servers=kafka.bootstrap, avatar_size=64, shutdown_timeout_seconds=15.0)
    return TestClient(create_app(settings))


@pytest.mark.parametrize(
    ("template", "fmt", "content_start"),
    [("modern", "html", "<!doctype html>"), ("classic", "markdown", "# Иван Петров")],
)
def test_request_becomes_a_ready_result(kafka, results, template, fmt, content_start):
    resume_id = str(uuid.uuid4())
    publish(kafka, resume_id, template=template, format=fmt)

    with run_service(kafka):
        wait_until(lambda: results.has(resume_id, "ready"))

    [result] = results.by_resume[resume_id]
    assert (result["status"], result["format"], result["error"], result["user_id"]) == ("ready", fmt, None, USER_ID)
    assert result["content"].startswith(content_start)
    assert "data:image/png;base64," in result["content"]


def test_shutdown_keeps_unfinished_requests(kafka, results):
    before = [str(uuid.uuid4()) for _ in range(60)]

    for resume_id in before:
        publish(kafka, resume_id)
    with run_service(kafka):
        wait_until(lambda: results.count("ready") >= 5)

    after = [str(uuid.uuid4()) for _ in range(5)]
    for resume_id in after:
        publish(kafka, resume_id)
    with run_service(kafka):
        wait_until(lambda: all(results.has(resume_id, "ready") for resume_id in before + after))

    assert results.count("ready") >= len(before) + len(after)
