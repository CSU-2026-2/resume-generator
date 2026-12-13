"""Tests for the Kafka reachability check."""
from __future__ import annotations

import socket
from contextlib import nullcontext

from app.kafka import KafkaHealth


def test_unreachable_broker_is_reported():
    health = KafkaHealth(bootstrap_servers="127.0.0.1:59999", connect_timeout=0.2)

    assert health.reachable() is False


def test_listening_broker_is_reachable():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        assert KafkaHealth(bootstrap_servers=f"127.0.0.1:{port}", connect_timeout=0.2).reachable() is True
    finally:
        server.close()


def test_any_bootstrap_server_is_enough():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        health = KafkaHealth(bootstrap_servers=f"127.0.0.1:59999, 127.0.0.1:{port}", connect_timeout=0.2)

        assert health.reachable() is True
    finally:
        server.close()


def test_result_is_reused_until_it_expires(monkeypatch):
    now = [0.0]
    up = [False]
    probes: list[tuple[str, int]] = []

    def connect(endpoint, timeout):
        probes.append(endpoint)
        if not up[0]:
            raise OSError("connection refused")
        return nullcontext()

    monkeypatch.setattr("app.kafka.socket.create_connection", connect)
    health = KafkaHealth(bootstrap_servers="127.0.0.1:9092", cache_seconds=5.0, clock=lambda: now[0])

    assert health.reachable() is False
    up[0] = True
    now[0] = 4.0
    assert health.reachable() is False
    now[0] = 5.0
    assert health.reachable() is True
    assert probes == [("127.0.0.1", 9092)] * 2
