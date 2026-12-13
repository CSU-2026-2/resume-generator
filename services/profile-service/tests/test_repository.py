"""Storage tests for profiles, resumes and the outbox, run against memory and PostgreSQL."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings, build_postgres_conninfo, load_settings, validate_schema_name
from app.repository import DatabaseUnavailableError, InMemoryProfileRepository, OutboxEvent, StoredResume
from app.schemas import ProfileForm

USER_A = "550e8400-e29b-41d4-a716-446655440000"
USER_B = "11111111-2222-4333-8444-555555555555"
RESUME_1 = "c7a9f2d4-1234-4abc-8def-112233445566"
RESUME_2 = "d8b0f3e5-2345-4bcd-9ef0-213314455677"
RESUME_B = "99999999-8888-4777-8666-555555555555"
T0 = datetime(2026, 12, 13, 7, 12, tzinfo=timezone.utc)
T1 = T0 + timedelta(seconds=1)


def form(title: str) -> ProfileForm:
    return ProfileForm.model_validate({"full_name": "Иван Петров", "title": title, "email": "ivan@example.com"})


def outbox_event(resume_id: str = RESUME_1, *, payload: dict | None = None, created_at: datetime = T0) -> OutboxEvent:
    event_id = str(uuid.uuid4())
    return OutboxEvent(
        event_id=event_id,
        resume_id=resume_id,
        topic="resume.generate",
        key=USER_A,
        payload=payload if payload is not None else {"event_id": event_id, "resume_id": resume_id},
        created_at=created_at,
    )


def create(repo, resume_id: str = RESUME_1, user_id: str = USER_A, created_at: datetime = T0) -> StoredResume:
    return repo.create_resume_request(
        user_id,
        resume_id=resume_id,
        template="modern",
        fmt="html",
        created_at=created_at,
        event=outbox_event(resume_id, created_at=created_at),
    )


def test_profile_is_saved_and_replaced(repo):
    assert repo.get_profile(USER_A) is None

    repo.save_profile(USER_A, form("Python Developer"))
    repo.save_profile(USER_A, form("Team Lead"))

    stored = repo.get_profile(USER_A)
    assert stored is not None
    assert stored.user_id == USER_A
    assert stored.form.title == "Team Lead"
    assert stored.updated_at.tzinfo is not None


def test_ping_after_schema_init(repo):
    assert repo.ping() is True


def test_unknown_and_malformed_ids_return_none(repo):
    assert repo.get_profile("not-a-uuid") is None
    assert repo.get_resume(USER_A, RESUME_1) is None
    assert repo.get_resume(USER_A, "not-a-uuid") is None
    assert repo.get_resume("not-a-uuid", RESUME_1) is None
    assert repo.list_resumes("not-a-uuid") == []
    assert repo.update_resume_status(RESUME_1, status="ready", content="x") is None
    assert repo.update_resume_status("not-a-uuid", status="ready", content="x") is None


def test_new_resume_is_queued_with_its_event(repo):
    record = create(repo, RESUME_1, created_at=T0)

    assert (record.resume_id, record.user_id) == (RESUME_1, USER_A)
    assert (record.status, record.template, record.format) == ("queued", "modern", "html")
    assert record.content is None
    assert record.error is None
    assert (record.created_at, record.updated_at) == (T0, T0)
    assert repo.pending_events() == 1


def test_resume_reaches_ready_through_processing(repo):
    create(repo)

    processing = repo.update_resume_status(RESUME_1, status="processing")
    assert processing is not None
    assert processing.changed is True
    assert processing.resume.status == "processing"

    ready = repo.update_resume_status(RESUME_1, status="ready", content="<!doctype html>")
    assert ready is not None
    assert ready.changed is True
    assert (ready.resume.status, ready.resume.content, ready.resume.error) == ("ready", "<!doctype html>", None)


@pytest.mark.parametrize("first", [{"status": "ready", "content": "x"}, {"status": "failed", "error": "boom"}])
def test_finished_resume_ignores_later_events(repo, first):
    create(repo)
    repo.update_resume_status(RESUME_1, **first)

    later = repo.update_resume_status(
        RESUME_1, status="failed" if first["status"] == "ready" else "ready", content="late", error="late"
    )

    assert later is not None
    assert later.changed is False
    assert later.resume.status == first["status"]
    assert later.resume.content == first.get("content")
    assert later.resume.error == first.get("error")


def test_unreachable_transitions_leave_resume_unchanged(repo):
    create(repo)

    repeated = repo.update_resume_status(RESUME_1, status="queued")
    assert repeated is not None
    assert (repeated.changed, repeated.resume.status) == (False, "queued")

    repo.update_resume_status(RESUME_1, status="processing")
    backwards = repo.update_resume_status(RESUME_1, status="queued")
    assert backwards is not None
    assert (backwards.changed, backwards.resume.status) == (False, "processing")


def test_resumes_are_isolated_by_user_and_listed_newest_first(repo):
    create(repo, RESUME_1, created_at=T0)
    create(repo, RESUME_2, created_at=T1)
    create(repo, RESUME_B, user_id=USER_B)

    assert [record.resume_id for record in repo.list_resumes(USER_A)] == [RESUME_2, RESUME_1]
    assert [record.resume_id for record in repo.list_resumes(USER_B)] == [RESUME_B]
    assert repo.get_resume(USER_B, RESUME_1) is None
    assert repo.get_resume(USER_A, RESUME_2) is not None


def test_outbox_publishes_pending_events_oldest_first_and_only_once(repo):
    create(repo, RESUME_1, created_at=T1)
    create(repo, RESUME_2, created_at=T0)
    create(repo, RESUME_B, user_id=USER_B, created_at=T0)
    assert repo.pending_events() == 3

    published: list[OutboxEvent] = []
    assert repo.process_outbox(published.append) == 3

    assert [event.created_at for event in published] == [T0, T0, T1]
    assert {event.resume_id for event in published} == {RESUME_1, RESUME_2, RESUME_B}
    assert all(event.topic == "resume.generate" for event in published)
    assert all(event.published_at is None for event in published)
    assert repo.pending_events() == 0

    assert repo.process_outbox(published.append) == 0
    assert len(published) == 3


def test_outbox_respects_the_limit(repo):
    create(repo, RESUME_1, created_at=T0)
    create(repo, RESUME_2, created_at=T1)
    create(repo, RESUME_B, created_at=T1)

    assert repo.process_outbox(lambda event: None, limit=2) == 2
    assert repo.pending_events() == 1
    assert repo.process_outbox(lambda event: None) == 1
    assert repo.pending_events() == 0


def test_failed_publish_leaves_only_that_event_pending(repo):
    create(repo, RESUME_1, created_at=T0)
    create(repo, RESUME_2, created_at=T1)

    published: list[OutboxEvent] = []

    def publish(event: OutboxEvent) -> None:
        if event.resume_id == RESUME_2:
            raise RuntimeError("broker down")
        published.append(event)

    with pytest.raises(RuntimeError, match="broker down"):
        repo.process_outbox(publish)

    assert [event.resume_id for event in published] == [RESUME_1]
    assert repo.pending_events() == 1

    assert repo.process_outbox(published.append) == 1
    assert [event.resume_id for event in published] == [RESUME_1, RESUME_2]
    assert repo.pending_events() == 0


def test_outbox_payload_round_trips(repo):
    payload = {
        "event_id": "8f14e45f-ceea-467f-a8e0-9b1f1c2b3d4e",
        "resume_id": RESUME_1,
        "profile": {"skills": ["Python", "Kafka"], "links": [{"url": "https://example.com"}]},
        "flags": [1, 2.5, True, None],
    }
    event = outbox_event(RESUME_1, payload=payload)
    repo.create_resume_request(
        USER_A,
        resume_id=RESUME_1,
        template="minimal",
        fmt="markdown",
        created_at=T0,
        event=event,
    )

    published: list[OutboxEvent] = []
    repo.process_outbox(published.append)

    assert len(published) == 1
    assert published[0].event_id == event.event_id
    assert published[0].resume_id == RESUME_1
    assert published[0].key == USER_A
    assert published[0].payload == payload


def test_unhealthy_memory_store_reports_not_ready():
    repo = InMemoryProfileRepository()
    repo.healthy = False

    assert repo.ping() is False
    with pytest.raises(DatabaseUnavailableError):
        repo.init_schema()
    with pytest.raises(DatabaseUnavailableError):
        repo.get_profile(USER_A)


def test_config_safety():
    assert validate_schema_name("profile") == "profile"
    for schema in ("profile; DROP TABLE users;--", "Profile", "", "1profile"):
        with pytest.raises(ValueError):
            validate_schema_name(schema)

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
    assert build_postgres_conninfo(Settings(database_url="postgresql://db.example/team1")) == "postgresql://db.example/team1"


def test_load_settings_reads_environment(monkeypatch):
    for name in (
        "APP_ENV",
        "PORT",
        "STORAGE_BACKEND",
        "CORS_ORIGINS",
        "DATABASE_URL",
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
        "DB_SSLMODE",
        "DB_CONNECT_TIMEOUT",
        "DB_SCHEMA",
        "AUTH_BASE_URL",
        "AUTH_VERIFY_TIMEOUT_SECONDS",
        "AUTH_VERIFY_ATTEMPTS",
        "AUTH_RETRY_BACKOFF_SECONDS",
        "AUTH_BREAKER_FAILURE_THRESHOLD",
        "AUTH_BREAKER_RESET_TIMEOUT_SECONDS",
        "KAFKA_BOOTSTRAP_SERVERS",
        "KAFKA_DELIVERY_TIMEOUT_SECONDS",
        "OUTBOX_POLL_INTERVAL_SECONDS",
        "WORKER_ERROR_BACKOFF_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)

    defaults = load_settings()
    assert (defaults.storage_backend, defaults.db_schema) == ("postgres", "profile")
    assert (defaults.db_host, defaults.db_port, defaults.db_name, defaults.db_user) == ("localhost", 5432, "team1", "team1")
    assert defaults.cors_origins == ("*",)
    assert defaults.auth_base_url == "http://team1-auth-service:8080"
    assert defaults.auth_verify_timeout_seconds == 1.0
    assert defaults.auth_verify_attempts == 2
    assert defaults.auth_retry_backoff_seconds == 0.1
    assert defaults.auth_breaker_failure_threshold == 5
    assert defaults.auth_breaker_reset_timeout_seconds == 15.0
    assert defaults.kafka_bootstrap_servers == "team1-kafka.team1-ns.svc.cluster.local:9092"
    assert defaults.kafka_delivery_timeout_seconds == 10.0
    assert defaults.outbox_poll_interval_seconds == 1.0
    assert defaults.worker_error_backoff_seconds == 5.0

    monkeypatch.setenv("STORAGE_BACKEND", "memory")
    monkeypatch.setenv("DB_PORT", "17771")
    monkeypatch.setenv("CORS_ORIGINS", "https://team1.kubepractice.ru, https://example.com")
    monkeypatch.setenv("AUTH_BASE_URL", "http://auth:9000/")
    monkeypatch.setenv("AUTH_VERIFY_ATTEMPTS", "3")
    monkeypatch.setenv("AUTH_BREAKER_RESET_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
    monkeypatch.setenv("OUTBOX_POLL_INTERVAL_SECONDS", "0.5")
    tuned = load_settings()
    assert tuned.storage_backend == "memory"
    assert tuned.db_port == 17771
    assert tuned.cors_origins == ("https://team1.kubepractice.ru", "https://example.com")
    assert tuned.auth_base_url == "http://auth:9000"
    assert tuned.auth_verify_attempts == 3
    assert tuned.auth_breaker_reset_timeout_seconds == 30.0
    assert tuned.kafka_bootstrap_servers == "kafka:9092"
    assert tuned.outbox_poll_interval_seconds == 0.5

    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    with pytest.raises(ValueError):
        load_settings()
    monkeypatch.setenv("STORAGE_BACKEND", "postgres")
    monkeypatch.setenv("DB_SCHEMA", "profile;--")
    with pytest.raises(ValueError):
        load_settings()
    monkeypatch.delenv("DB_SCHEMA", raising=False)

    for name, value in (
        ("AUTH_VERIFY_ATTEMPTS", "0"),
        ("AUTH_VERIFY_TIMEOUT_SECONDS", "0"),
        ("AUTH_RETRY_BACKOFF_SECONDS", "-1"),
        ("AUTH_BREAKER_FAILURE_THRESHOLD", "0"),
        ("AUTH_BREAKER_RESET_TIMEOUT_SECONDS", "soon"),
        ("KAFKA_BOOTSTRAP_SERVERS", " "),
        ("KAFKA_DELIVERY_TIMEOUT_SECONDS", "0"),
        ("OUTBOX_POLL_INTERVAL_SECONDS", "never"),
        ("WORKER_ERROR_BACKOFF_SECONDS", "-5"),
    ):
        monkeypatch.setenv(name, value)
        with pytest.raises(ValueError):
            load_settings()
        monkeypatch.delenv(name, raising=False)
