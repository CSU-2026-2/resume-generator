"""Tests for token verification through auth-service."""
from __future__ import annotations

import json

import httpx
import pytest

from app.auth_client import AuthClient, AuthUnavailableError, InvalidTokenError
from app.circuit_breaker import CLOSED, OPEN, CircuitBreaker

TOKEN = "eyJhbGciOiJIUzI1NiJ9eyJzdWIiOiJ1c2VyIn0.signature"  # content is never inspected by profile-service
USER_ID = "550e8400-e29b-41d4-a716-446655440000"


@pytest.fixture()
def now() -> list[float]:
    return [0.0]


@pytest.fixture()
def sleeps() -> list[float]:
    return []


@pytest.fixture()
def breaker(now) -> CircuitBreaker:
    return CircuitBreaker(failure_threshold=3, reset_timeout=15.0, clock=lambda: now[0])


def build(breaker, handler, sleeps, **kwargs) -> AuthClient:
    return AuthClient(
        base_url="http://team1-auth-service:8080",
        breaker=breaker,
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
        **kwargs,
    )


def valid_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "valid": True,
            "user_id": USER_ID,
            "email": "ivan@example.com",
            "full_name": "Иван Петров",
            "role": "user",
            "exp": 1797152400,
        },
    )


def test_valid_token_is_verified_by_auth_service(breaker, sleeps):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return valid_response()

    principal = build(breaker, handler, sleeps).verify(TOKEN)

    assert principal.user_id == USER_ID
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == f"http://team1-auth-service:8080/api/v1/auth/verify"
    assert json.loads(seen[0].content) == {"token": TOKEN}
    assert breaker.state == CLOSED


def test_rejected_token_is_invalid_and_not_retried(breaker, sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"detail": "Invalid token"})

    with pytest.raises(InvalidTokenError):
        build(breaker, handler, sleeps).verify(TOKEN)

    assert len(calls) == 1
    assert sleeps == []
    assert breaker.failures == 0
    assert breaker.state == CLOSED


def test_missing_token_is_rejected_without_a_network_call(breaker, sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return valid_response()

    with pytest.raises(InvalidTokenError):
        build(breaker, handler, sleeps).verify("")

    assert calls == []


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_error_is_retried(breaker, sleeps, status):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, text="upstream failure") if len(calls) == 1 else valid_response()

    principal = build(breaker, handler, sleeps).verify(TOKEN)

    assert principal.user_id == USER_ID
    assert len(calls) == 2
    assert sleeps == [0.1]
    assert breaker.state == CLOSED
    assert breaker.failures == 0


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout, httpx.RemoteProtocolError])
def test_network_error_is_retried(breaker, sleeps, error):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise error("transport failure", request=request)
        return valid_response()

    principal = build(breaker, handler, sleeps).verify(TOKEN)

    assert principal.user_id == USER_ID
    assert len(calls) == 2
    assert sleeps == [0.1]
    assert breaker.failures == 0


def test_attempts_are_exhausted(breaker, sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(AuthUnavailableError):
        build(breaker, handler, sleeps).verify(TOKEN)

    assert len(calls) == 2
    assert sleeps == [0.1]
    assert breaker.failures == 2
    assert breaker.state == CLOSED


def test_single_attempt_when_configured(breaker, sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503)

    with pytest.raises(AuthUnavailableError):
        build(breaker, handler, sleeps, attempts=1).verify(TOKEN)

    assert len(calls) == 1
    assert sleeps == []


def test_custom_backoff_is_waited(breaker, sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503) if len(calls) == 1 else valid_response()

    build(breaker, handler, sleeps, backoff=0.5).verify(TOKEN)

    assert sleeps == [0.5]


@pytest.mark.parametrize("status", [403, 404])
def test_unexpected_client_error_is_not_retried_and_not_a_failure(breaker, sleeps, status):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status)

    with pytest.raises(AuthUnavailableError):
        build(breaker, handler, sleeps).verify(TOKEN)

    assert len(calls) == 1
    assert sleeps == []
    assert breaker.failures == 0


@pytest.mark.parametrize(
    "body",
    [b"not json", b"", b'{"valid": false}', b'{"valid": true}', b'{"valid": true, "user_id": ""}', b"[]"],
)
def test_unexpected_success_body_is_unavailable_and_not_a_failure(breaker, sleeps, body):
    with pytest.raises(AuthUnavailableError):
        build(breaker, lambda request: httpx.Response(200, content=body), sleeps).verify(TOKEN)

    assert breaker.failures == 0
    assert breaker.state == CLOSED


def test_open_breaker_fails_fast(breaker, sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503)

    client = build(breaker, handler, sleeps)

    with pytest.raises(AuthUnavailableError):
        client.verify(TOKEN)
    assert len(calls) == 2
    assert breaker.state == CLOSED

    with pytest.raises(AuthUnavailableError):
        client.verify(TOKEN)
    assert len(calls) == 3
    assert breaker.state == OPEN
    assert sleeps == [0.1, 0.1]

    sleeps.clear()
    with pytest.raises(AuthUnavailableError):
        client.verify(TOKEN)
    assert len(calls) == 3
    assert sleeps == []


def test_breaker_recovers_after_the_reset_timeout(breaker, now, sleeps):
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = build(breaker, down, sleeps)
    for _ in range(2):
        with pytest.raises(AuthUnavailableError):
            client.verify(TOKEN)
    assert breaker.state == OPEN

    now[0] += 15.0
    assert build(breaker, lambda request: valid_response(), sleeps).verify(TOKEN).user_id == USER_ID
    assert breaker.state == CLOSED


def test_invalid_attempts_are_rejected(breaker, sleeps):
    with pytest.raises(ValueError):
        build(breaker, lambda request: valid_response(), sleeps, attempts=0)
