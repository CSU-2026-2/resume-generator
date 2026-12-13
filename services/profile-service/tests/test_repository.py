"""Storage tests for profiles and resumes, run against memory and PostgreSQL."""
from __future__ import annotations

import time

import pytest

from app.config import Settings, build_postgres_conninfo, load_settings, validate_schema_name
from app.repository import DatabaseUnavailableError, InMemoryProfileRepository
from app.schemas import ProfileForm

USER_A = "550e8400-e29b-41d4-a716-446655440000"
USER_B = "11111111-2222-4333-8444-555555555555"
RESUME_1 = "c7a9f2d4-1234-4abc-8def-112233445566"
RESUME_2 = "d8b0f3e5-2345-4bcd-9ef0-213314455677"
RESUME_B = "99999999-8888-4777-8666-555555555555"


def form(title: str) -> ProfileForm:
    return ProfileForm.model_validate({"full_name": "Иван Петров", "title": title, "email": "ivan@example.com"})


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


def test_new_resume_is_queued(repo):
    record = repo.create_resume(USER_A, resume_id=RESUME_1, template="modern", fmt="html")

    assert (record.resume_id, record.user_id) == (RESUME_1, USER_A)
    assert (record.status, record.template, record.format) == ("queued", "modern", "html")
    assert record.content is None
    assert record.error is None
    assert record.created_at == record.updated_at


def test_resume_reaches_ready_through_processing(repo):
    repo.create_resume(USER_A, resume_id=RESUME_1, template="modern", fmt="html")

    processing = repo.update_resume_status(RESUME_1, status="processing")
    assert processing is not None
    assert processing.status == "processing"

    ready = repo.update_resume_status(RESUME_1, status="ready", content="<!doctype html>")
    assert ready is not None
    assert (ready.status, ready.content, ready.error) == ("ready", "<!doctype html>", None)


@pytest.mark.parametrize("first", [{"status": "ready", "content": "x"}, {"status": "failed", "error": "boom"}])
def test_finished_resume_ignores_later_events(repo, first):
    repo.create_resume(USER_A, resume_id=RESUME_1, template="classic", fmt="markdown")
    repo.update_resume_status(RESUME_1, **first)

    later = repo.update_resume_status(RESUME_1, status="failed" if first["status"] == "ready" else "ready", content="late", error="late")

    assert later is not None
    assert later.status == first["status"]
    assert later.content == first.get("content")
    assert later.error == first.get("error")


def test_unreachable_transitions_leave_resume_unchanged(repo):
    repo.create_resume(USER_A, resume_id=RESUME_1, template="modern", fmt="html")

    repeated = repo.update_resume_status(RESUME_1, status="queued")
    assert repeated is not None
    assert repeated.status == "queued"

    repo.update_resume_status(RESUME_1, status="processing")
    backwards = repo.update_resume_status(RESUME_1, status="queued")
    assert backwards is not None
    assert backwards.status == "processing"


def test_resumes_are_isolated_by_user_and_listed_newest_first(repo):
    first = repo.create_resume(USER_A, resume_id=RESUME_1, template="modern", fmt="html")
    time.sleep(0.01)
    second = repo.create_resume(USER_A, resume_id=RESUME_2, template="minimal", fmt="markdown")
    repo.create_resume(USER_B, resume_id=RESUME_B, template="classic", fmt="html")

    assert first.created_at < second.created_at
    assert [record.resume_id for record in repo.list_resumes(USER_A)] == [RESUME_2, RESUME_1]
    assert [record.resume_id for record in repo.list_resumes(USER_B)] == [RESUME_B]
    assert repo.get_resume(USER_B, RESUME_1) is None
    assert repo.get_resume(USER_A, RESUME_2) is not None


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
    ):
        monkeypatch.delenv(name, raising=False)

    defaults = load_settings()
    assert (defaults.storage_backend, defaults.db_schema) == ("postgres", "profile")
    assert (defaults.db_host, defaults.db_port, defaults.db_name, defaults.db_user) == ("localhost", 5432, "team1", "team1")
    assert defaults.auth_base_url == "http://team1-auth-service:8080"
    assert defaults.auth_verify_timeout_seconds == 1.0
    assert defaults.auth_verify_attempts == 2
    assert defaults.auth_retry_backoff_seconds == 0.1
    assert defaults.auth_breaker_failure_threshold == 5
    assert defaults.auth_breaker_reset_timeout_seconds == 15.0

    monkeypatch.setenv("STORAGE_BACKEND", "memory")
    monkeypatch.setenv("DB_PORT", "17771")
    monkeypatch.setenv("AUTH_BASE_URL", "http://auth:9000/")
    monkeypatch.setenv("AUTH_VERIFY_ATTEMPTS", "3")
    monkeypatch.setenv("AUTH_BREAKER_RESET_TIMEOUT_SECONDS", "30")
    tuned = load_settings()
    assert tuned.storage_backend == "memory"
    assert tuned.db_port == 17771
    assert tuned.auth_base_url == "http://auth:9000"
    assert tuned.auth_verify_attempts == 3
    assert tuned.auth_breaker_reset_timeout_seconds == 30.0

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
    ):
        monkeypatch.setenv(name, value)
        with pytest.raises(ValueError):
            load_settings()
        monkeypatch.delenv(name, raising=False)
