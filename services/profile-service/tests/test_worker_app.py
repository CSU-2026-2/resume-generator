"""Tests for the worker application: probes, metrics and shutdown."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.metrics import MetricsRegistry
from app.repository import InMemoryProfileRepository
from app.worker import WorkerLoop, create_worker_app

WAIT_SECONDS = 2.0


@pytest.fixture()
def kafka_up() -> SimpleNamespace:
    return SimpleNamespace(value=True)


def waiting_loops() -> SimpleNamespace:
    """Loops that run until the worker stops and record what happened to them."""
    state = SimpleNamespace(stop=threading.Event(), started=[], finished=[], closed=[])

    def make(name: str) -> WorkerLoop:
        def run() -> None:
            state.started.append(name)
            state.stop.wait(WAIT_SECONDS)
            state.finished.append(name)

        return WorkerLoop(name=name, run=run, close=lambda: state.closed.append(name))

    state.make = make
    return state


def start(loops, state, kafka_up, repo=None, metrics=None) -> TestClient:
    app = create_worker_app(
        settings=Settings(app_env="test", storage_backend="memory"),
        repository=repo or InMemoryProfileRepository(),
        loops=loops,
        metrics=metrics or MetricsRegistry(),
        kafka_health=SimpleNamespace(reachable=lambda: kafka_up.value),
        shutdown_timeout_seconds=WAIT_SECONDS,
    )
    state.stop = app.state.stop_event
    return TestClient(app)


def wait_for(probe, is_done, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if is_done(result) or time.monotonic() > deadline:
            return result
        time.sleep(0.01)


def test_health_is_ok_while_every_loop_runs(kafka_up):
    state = waiting_loops()

    with start([state.make("a"), state.make("b")], state, kafka_up) as client:
        for path in ("/health", "/healthz"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert resp.json() == {"status": "ok", "service": "profile-worker", "loops": {"a": True, "b": True}}


def test_finished_loop_fails_the_liveness_probe(kafka_up):
    state = waiting_loops()

    with start([WorkerLoop(name="finished", run=lambda: None), state.make("alive")], state, kafka_up) as client:
        resp = wait_for(lambda: client.get("/health"), lambda response: response.status_code == 503)

        assert resp.json() == {"status": "error", "service": "profile-worker", "loops": {"finished": False, "alive": True}}


def test_crashed_loop_fails_the_liveness_probe(kafka_up):
    state = waiting_loops()

    def crash() -> None:
        raise RuntimeError("loop is broken")

    with start([WorkerLoop(name="crashed", run=crash), state.make("alive")], state, kafka_up) as client:
        resp = wait_for(lambda: client.get("/health"), lambda response: response.status_code == 503)

        assert resp.json()["loops"] == {"crashed": False, "alive": True}


@pytest.mark.parametrize(
    ("database_up", "kafka_available", "status_code", "body"),
    [
        (True, True, 200, {"status": "ready", "database": "ok", "kafka": "ok"}),
        (False, True, 503, {"status": "not_ready", "database": "error", "kafka": "ok"}),
        (True, False, 503, {"status": "not_ready", "database": "ok", "kafka": "error"}),
        (False, False, 503, {"status": "not_ready", "database": "error", "kafka": "error"}),
    ],
)
def test_readiness_needs_the_database_and_kafka(kafka_up, database_up, kafka_available, status_code, body):
    state = waiting_loops()
    repo = InMemoryProfileRepository()
    repo.healthy = database_up
    kafka_up.value = kafka_available

    with start([state.make("a")], state, kafka_up, repo=repo) as client:
        for path in ("/ready", "/readyz"):
            resp = client.get(path)
            assert resp.status_code == status_code
            assert resp.json() == body


def test_shutdown_stops_loops_and_closes_their_resources(kafka_up):
    state = waiting_loops()

    with start([state.make("relay"), state.make("consumer")], state, kafka_up) as client:
        threads = list(client.app.state.threads)
        assert sorted(state.started) == ["consumer", "relay"]

    assert sorted(state.finished) == ["consumer", "relay"]
    assert sorted(state.closed) == ["consumer", "relay"]
    assert not any(thread.is_alive() for thread in threads)


def test_metrics_endpoint(kafka_up):
    state = waiting_loops()
    metrics = MetricsRegistry()
    metrics.set_gauge("profile_outbox_pending", 3)

    with start([state.make("a")], state, kafka_up, metrics=metrics) as client:
        resp = client.get("/metrics")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert "profile_outbox_pending 3" in resp.text
