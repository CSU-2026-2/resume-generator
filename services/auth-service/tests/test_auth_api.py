"""Unit and API integration tests for auth-service."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app.config import Settings, build_postgres_conninfo, validate_schema_name  # noqa: E402
from app.main import create_app  # noqa: E402
from app.repository import InMemoryUserRepository  # noqa: E402
from app.security import create_access_token  # noqa: E402


@pytest.fixture()
def test_context():
    repo = InMemoryUserRepository()
    settings = Settings(
        app_env="test",
        storage_backend="memory",
        jwt_secret="unit-test-jwt-secret-key-at-least-32-bytes",
        jwt_expire_minutes=60,
        bcrypt_rounds=4,
    )
    app = create_app(settings=settings, repository=repo)
    with TestClient(app) as client:
        yield client, repo, settings


def _register_user(client: TestClient, email: str = "ivan@example.com", password: str = "StrongPass123", full_name: str = "Иван Петров"):
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )


def test_health_and_readiness_probes(test_context):
    client, repo, _ = test_context

    for path in ("/health", "/healthz"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    for path in ("/ready", "/readyz"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.json() == {"status": "ready", "database": "ok"}

    repo.healthy = False
    for path in ("/ready", "/readyz"):
        resp = client.get(path)
        assert resp.status_code == 503
        assert resp.json() == {"status": "not_ready", "database": "error"}


def test_register_success_and_duplicate_conflict(test_context):
    client, _, _ = test_context

    resp = _register_user(client, email="  Ivan@Example.com ", full_name="  Иван Петров  ")
    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 3600
    assert body["access_token"]
    assert body["user"]["email"] == "ivan@example.com"
    assert body["user"]["full_name"] == "Иван Петров"
    assert body["user"]["role"] == "user"

    dup = _register_user(client, email="ivan@example.com")
    assert dup.status_code == 409


def test_register_validation_rules(test_context):
    client, _, _ = test_context

    assert _register_user(client, password="short").status_code == 422
    assert _register_user(client, password="я" * 40).status_code == 422  # 80 UTF-8 bytes > 72
    assert _register_user(client, email="not-an-email").status_code == 422
    assert _register_user(client, full_name="   ").status_code == 422


def test_login_and_me_flow(test_context):
    client, _, _ = test_context
    reg = _register_user(client)
    assert reg.status_code == 201

    login_ok = client.post(
        "/api/v1/auth/login",
        json={"email": "IVAN@EXAMPLE.COM", "password": "StrongPass123"},
    )
    assert login_ok.status_code == 200
    token = login_ok.json()["access_token"]

    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "ivan@example.com"

    bad_pw = client.post(
        "/api/v1/auth/login",
        json={"email": "ivan@example.com", "password": "WrongPassword"},
    )
    assert bad_pw.status_code == 401

    unknown = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "StrongPass123"},
    )
    assert unknown.status_code == 401


def test_verify_endpoints_and_token_failures(test_context):
    client, _, settings = test_context
    reg = _register_user(client)
    token = reg.json()["access_token"]
    user_id = reg.json()["user"]["id"]

    # GET /verify via Bearer header
    get_ok = client.get("/api/v1/auth/verify", headers={"Authorization": f"Bearer {token}"})
    assert get_ok.status_code == 200
    assert get_ok.json()["valid"] is True
    assert get_ok.json()["user_id"] == user_id
    assert get_ok.json()["email"] == "ivan@example.com"

    # POST /verify via JSON body
    post_body_ok = client.post("/api/v1/auth/verify", json={"token": token})
    assert post_body_ok.status_code == 200
    assert post_body_ok.json()["user_id"] == user_id

    # POST /verify via Bearer header
    post_hdr_ok = client.post("/api/v1/auth/verify", headers={"Authorization": f"Bearer {token}"})
    assert post_hdr_ok.status_code == 200

    # Missing, tampered, and expired tokens
    assert client.get("/api/v1/auth/verify").status_code == 401
    assert client.post("/api/v1/auth/verify", json={}).status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/verify", headers={"Authorization": "Bearer invalid.jwt.value"}).status_code == 401

    expired_token, _ = create_access_token(
        user_id=user_id,
        email="ivan@example.com",
        full_name="Иван Петров",
        role="user",
        secret=settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
        expire_minutes=-5,
    )
    expired_resp = client.get("/api/v1/auth/verify", headers={"Authorization": f"Bearer {expired_token}"})
    assert expired_resp.status_code == 401
    assert "expired" in expired_resp.json()["detail"].lower()


def test_metrics_endpoint_exposes_prometheus_counters(test_context):
    client, _, _ = test_context
    _register_user(client)

    metrics_resp = client.get("/metrics")
    assert metrics_resp.status_code == 200
    text = metrics_resp.text
    assert "auth_http_requests_total" in text
    assert 'auth_registrations_total{outcome="success"} 1' in text


def test_postgres_config_safety():
    assert validate_schema_name("auth") == "auth"
    with pytest.raises(ValueError):
        validate_schema_name("auth; DROP TABLE users;--")

    settings = Settings(
        db_host="89.108.101.46",
        db_port=17771,
        db_name="team1",
        db_user="team1",
        db_password="synthetic)pass!123",
        db_sslmode="prefer",
    )
    conninfo = build_postgres_conninfo(settings)
    assert "89.108.101.46" in conninfo
    assert "17771" in conninfo
    assert "synthetic)pass!123" in conninfo
