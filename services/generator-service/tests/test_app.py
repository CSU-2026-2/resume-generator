"""Tests for the application: probes, metrics and shutdown."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.metrics import MetricsRegistry

WAIT_SECONDS = 2.0


@pytest.fixture()
def kafka_up() -> SimpleNamespace:
    return SimpleNamespace(value=True)


def start(kafka_up, *, loop=None, on_shutdown=None, metrics=None, settings=None) -> TestClient:
    state = SimpleNamespace(finished=False)

    def waiting() -> None:
        app_stop = app.state.stop_event
        app_stop.wait(WAIT_SECONDS)
        state.finished = True

    metrics = metrics or MetricsRegistry()
    app = create_app(
        settings or Settings(shutdown_timeout_seconds=WAIT_SECONDS),
        consumer=loop or waiting,
        on_shutdown=on_shutdown,
        kafka_health=SimpleNamespace(reachable=lambda: kafka_up.value),
        metrics=metrics,
    )
    app.state.loop_state = state
    return TestClient(app)


def wait_for(probe, is_done, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if is_done(result) or time.monotonic() > deadline:
            return result
        time.sleep(0.01)


def test_health_is_ok_while_the_consumer_runs(kafka_up):
    with start(kafka_up) as client:
        for path in ("/health", "/healthz"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert resp.json() == {"status": "ok", "service": "generator", "consumer": True}


def test_crashed_consumer_fails_the_liveness_probe(kafka_up):
    def crash() -> None:
        raise RuntimeError("loop is broken")

    with start(kafka_up, loop=crash) as client:
        resp = wait_for(lambda: client.get("/health"), lambda response: response.status_code == 503)

    assert resp.json() == {"status": "error", "service": "generator", "consumer": False}


@pytest.mark.parametrize(
    ("kafka_available", "status_code", "body"),
    [
        (True, 200, {"status": "ready", "kafka": "ok"}),
        (False, 503, {"status": "not_ready", "kafka": "error"}),
    ],
)
def test_readiness_needs_kafka(kafka_up, kafka_available, status_code, body):
    kafka_up.value = kafka_available

    with start(kafka_up) as client:
        for path in ("/ready", "/readyz"):
            resp = client.get(path)
            assert resp.status_code == status_code
            assert resp.json() == body


def test_shutdown_stops_the_consumer_and_closes_the_producer(kafka_up):
    closed: list[str] = []

    with start(kafka_up, on_shutdown=lambda: closed.append("producer")) as client:
        threads = list(client.app.state.threads)
        state = client.app.state.loop_state

    assert state.finished is True
    assert closed == ["producer"]
    assert not any(thread.is_alive() for thread in threads)


def test_metrics_endpoint(kafka_up):
    metrics = MetricsRegistry()
    metrics.inc_event("ready")

    with start(kafka_up, metrics=metrics) as client:
        resp = client.get("/metrics")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert 'generator_events_total{outcome="ready"} 1' in resp.text
