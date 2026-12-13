"""API tests for profile-service, run against the in-memory repository."""
from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.auth_client import AuthUnavailableError, InvalidTokenError, Principal
from app.config import Settings
from app.main import create_app
from app.repository import InMemoryProfileRepository, OutboxEvent
from app.schemas import ResumeStatus

USER_ID = "550e8400-e29b-41d4-a716-446655440000"
TOKEN = "token-of-user-a"
OTHER_USER_ID = "11111111-2222-4333-8444-555555555555"
OTHER_TOKEN = "token-of-user-b"

CONTRACT_EVENT_FIELDS = {"event_id", "resume_id", "user_id", "template", "format", "profile", "requested_at"}


class FakeAuthClient:
    """Stands in for auth-service: maps tokens to users or raises like the real client."""

    def __init__(self) -> None:
        self.tokens = {TOKEN: USER_ID, OTHER_TOKEN: OTHER_USER_ID}
        self.calls: list[str] = []
        self.available = True

    def verify(self, token: str) -> Principal:
        if not self.available:
            raise AuthUnavailableError("auth-service is unavailable")
        if not token:
            raise InvalidTokenError("Missing bearer token")
        self.calls.append(token)
        user_id = self.tokens.get(token)
        if user_id is None:
            raise InvalidTokenError("Invalid or expired token")
        return Principal(user_id=user_id)

    def close(self) -> None:
        return None


def sample_profile(**overrides) -> dict:
    data = {
        "full_name": "Иван Петров",
        "title": "Backend Engineer (Python / Kubernetes)",
        "email": "ivan@example.com",
        "skills": ["Python", "Kafka"],
        "links": [{"label": "GitHub", "url": "https://github.com/example"}],
    }
    data.update(overrides)
    return data


def bearer(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def auth() -> FakeAuthClient:
    return FakeAuthClient()


@pytest.fixture()
def repo() -> InMemoryProfileRepository:
    return InMemoryProfileRepository()


@pytest.fixture()
def client(repo, auth) -> TestClient:
    settings = Settings(app_env="test", storage_backend="memory")
    app = create_app(settings=settings, repository=repo, auth_client=auth)
    with TestClient(app) as test_client:
        yield test_client


def save_profile(client: TestClient, **overrides) -> None:
    response = client.put("/api/v1/profile", json=sample_profile(**overrides), headers=bearer())
    assert response.status_code == 200


def generate(client: TestClient, template: str = "modern", fmt: str = "html"):
    return client.post("/api/v1/resumes/generate", json={"template": template, "format": fmt}, headers=bearer())


def take_events(repo: InMemoryProfileRepository) -> list[OutboxEvent]:
    events: list[OutboxEvent] = []
    repo.process_outbox(events.append)
    return events


def test_health_and_readiness_probes(client, repo):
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
    repo.healthy = True


def test_requests_need_a_valid_token(client, auth):
    assert client.get("/api/v1/profile").status_code == 401
    assert client.get("/api/v1/profile", headers={"Authorization": "Basic abc"}).status_code == 401
    assert client.get("/api/v1/profile", headers=bearer("wrong-token")).status_code == 401
    assert client.get("/api/v1/resumes", headers=bearer("wrong-token")).status_code == 401
    assert client.get("/api/v1/profile").json()["detail"] == "Missing bearer token"
    assert auth.calls == ["wrong-token", "wrong-token"]

    assert 'profile_auth_verifications_total{outcome="invalid"} 5' in client.get("/metrics").text


def test_unavailable_auth_service_gives_503(client, auth):
    auth.available = False

    resp = client.get("/api/v1/profile", headers=bearer())

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Authentication service unavailable"
    assert 'profile_auth_verifications_total{outcome="unavailable"} 1' in client.get("/metrics").text
    assert client.get("/health").status_code == 200


def test_profile_is_404_until_saved_then_round_trips(client):
    assert client.get("/api/v1/profile", headers=bearer()).status_code == 404
    assert client.get("/api/v1/profile", headers=bearer()).json()["detail"] == "Profile not found"

    saved = client.put("/api/v1/profile", json=sample_profile(full_name="  Иван Петров  "), headers=bearer())

    assert saved.status_code == 200
    assert saved.json()["user_id"] == USER_ID
    assert saved.json()["full_name"] == "Иван Петров"
    assert datetime.fromisoformat(saved.json()["updated_at"].replace("Z", "+00:00")).tzinfo is not None
    assert client.get("/api/v1/profile", headers=bearer()).json() == saved.json()


def test_invalid_profile_is_not_saved(client, repo):
    resp = client.put("/api/v1/profile", json=sample_profile(full_name="   "), headers=bearer())

    assert resp.status_code == 422
    assert repo.get_profile(USER_ID) is None


def test_generate_needs_a_saved_profile(client):
    resp = generate(client)

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Profile not found. Save the profile before generating a resume."
    assert client.get("/api/v1/resumes", headers=bearer()).json() == {"items": []}


def test_generate_queues_resume_and_outbox_event(client, repo):
    save_profile(client)

    resp = generate(client, template="classic", fmt="markdown")

    assert resp.status_code == 202
    body = resp.json()
    assert set(body) == {"resume_id", "status", "template", "format", "created_at", "updated_at"}
    assert body["status"] == "queued"
    assert (body["template"], body["format"]) == ("classic", "markdown")
    assert body["created_at"] == body["updated_at"]

    [resume] = repo.list_resumes(USER_ID)
    assert resume.resume_id == body["resume_id"]
    assert resume.status == "queued"

    assert repo.pending_events() == 1
    [event] = take_events(repo)
    assert event.topic == "resume.generate"
    assert event.key == USER_ID
    assert set(event.payload) == CONTRACT_EVENT_FIELDS
    assert event.payload["event_id"] == event.event_id
    assert event.payload["resume_id"] == body["resume_id"]
    assert event.payload["user_id"] == USER_ID
    assert (event.payload["template"], event.payload["format"]) == ("classic", "markdown")
    assert event.payload["profile"]["full_name"] == "Иван Петров"
    assert event.payload["profile"]["skills"] == ["Python", "Kafka"]
    assert event.payload["requested_at"][:19] == body["created_at"][:19]
    assert 'profile_resume_requests_total 1' in client.get("/metrics").text


def test_each_generate_request_creates_its_own_resume_and_event(client, repo):
    save_profile(client)

    first = generate(client).json()["resume_id"]
    second = generate(client).json()["resume_id"]

    assert first != second
    assert [item["resume_id"] for item in client.get("/api/v1/resumes", headers=bearer()).json()["items"]] == [second, first]
    assert [event.payload["resume_id"] for event in take_events(repo)] == [first, second]


def test_generate_rejects_unknown_template_and_format(client):
    save_profile(client)

    assert client.post("/api/v1/resumes/generate", json={"template": "fancy"}, headers=bearer()).status_code == 422
    assert client.post("/api/v1/resumes/generate", json={"format": "pdf"}, headers=bearer()).status_code == 422


def test_resumes_are_isolated_between_users(client, repo):
    save_profile(client)
    resume_id = generate(client).json()["resume_id"]

    assert client.get("/api/v1/resumes", headers=bearer(OTHER_TOKEN)).json() == {"items": []}
    assert client.get(f"/api/v1/resumes/{resume_id}", headers=bearer(OTHER_TOKEN)).status_code == 404
    assert client.get(f"/api/v1/resumes/{resume_id}/download", headers=bearer(OTHER_TOKEN)).status_code == 404
    assert client.get(f"/api/v1/resumes/{resume_id}", headers=bearer()).status_code == 200
    assert client.get("/api/v1/resumes/not-a-uuid", headers=bearer()).status_code == 404


def test_resume_detail_follows_the_lifecycle(client, repo):
    save_profile(client)
    resume_id = generate(client).json()["resume_id"]

    queued = client.get(f"/api/v1/resumes/{resume_id}", headers=bearer()).json()
    assert (queued["status"], queued["content"], queued["error"]) == ("queued", None, None)
    assert "content" not in client.get("/api/v1/resumes", headers=bearer()).json()["items"][0]

    repo.update_resume_status(resume_id, status="processing")
    assert client.get(f"/api/v1/resumes/{resume_id}", headers=bearer()).json()["status"] == "processing"

    repo.update_resume_status(resume_id, status="ready", content="# Resume")
    ready = client.get(f"/api/v1/resumes/{resume_id}", headers=bearer()).json()
    assert (ready["status"], ready["content"], ready["error"]) == ("ready", "# Resume", None)


def test_download_is_refused_until_ready(client, repo):
    save_profile(client)
    resume_id = generate(client, fmt="markdown").json()["resume_id"]

    refused = client.get(f"/api/v1/resumes/{resume_id}/download", headers=bearer())
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Resume is not ready for download"

    repo.update_resume_status(resume_id, status="ready", content="# Resume")
    downloaded = client.get(f"/api/v1/resumes/{resume_id}/download", headers=bearer())
    assert downloaded.status_code == 200
    assert downloaded.text == "# Resume"
    assert downloaded.headers["content-type"] == "text/markdown; charset=utf-8"
    assert downloaded.headers["content-disposition"] == f'attachment; filename="resume-{resume_id}.md"'


def test_html_download_uses_html_content_type(client, repo):
    save_profile(client)
    resume_id = generate(client, fmt="html").json()["resume_id"]

    repo.update_resume_status(resume_id, status="ready", content="<!doctype html><p>Resume</p>")

    downloaded = client.get(f"/api/v1/resumes/{resume_id}/download", headers=bearer())
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "text/html; charset=utf-8"
    assert downloaded.headers["content-disposition"] == f'attachment; filename="resume-{resume_id}.html"'


def test_database_outage_gives_503(client, repo):
    save_profile(client)
    repo.healthy = False

    resp = client.get("/api/v1/profile", headers=bearer())

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Database temporarily unavailable"


def test_metrics_and_request_id(client):
    resp = client.get("/api/v1/profile", headers={**bearer(), "X-Request-ID": "request-42"})

    assert resp.headers["X-Request-ID"] == "request-42"
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert metrics.headers["content-type"].startswith("text/plain")
    assert 'profile_http_requests_total{method="GET",path="/api/v1/profile",status="404"} 1' in metrics.text
    assert 'profile_http_request_duration_seconds_count{method="GET",path="/api/v1/profile"} 1' in metrics.text


def test_default_auth_client_registers_its_breaker_in_metrics():
    app = create_app(settings=Settings(app_env="test", storage_backend="memory"), repository=InMemoryProfileRepository())

    with TestClient(app) as standalone:
        metrics = standalone.get("/metrics").text

    assert 'profile_circuit_breaker_state{breaker="auth",state="closed"} 1' in metrics
    assert 'profile_circuit_breaker_state{breaker="auth",state="open"} 0' in metrics


def test_status_type_covers_the_contract_lifecycle():
    assert set(ResumeStatus.__args__) == {"queued", "processing", "ready", "failed"}
