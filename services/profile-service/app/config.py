"""Environment-driven configuration for profile-service."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from psycopg.conninfo import make_conninfo

SCHEMA_PATTERN = re.compile(r"^[a-z_][a-z0-9_]*$")


def validate_schema_name(schema: str) -> str:
    """Validate PostgreSQL schema identifier to prevent SQL injection."""
    if not SCHEMA_PATTERN.fullmatch(schema):
        raise ValueError(f"Invalid PostgreSQL schema name: {schema!r}")
    return schema


def _positive_int(name: str, raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise ValueError(f"{name} must be >= 1")
    return value


def _positive_float(name: str, raw: str) -> float:
    value = float(raw)
    if value <= 0:
        raise ValueError(f"{name} must be > 0")
    return value


def _parse_cors_origins(raw: str) -> tuple[str, ...]:
    origins = tuple(item.strip() for item in raw.split(",") if item.strip())
    return origins or ("*",)


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    port: int = 8080
    app_env: str = "production"
    storage_backend: str = "postgres"
    cors_origins: tuple[str, ...] = ("*",)
    database_url: str = ""
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "team1"
    db_user: str = "team1"
    db_password: str = ""
    db_sslmode: str = "prefer"
    db_connect_timeout: int = 3
    db_schema: str = "profile"
    auth_base_url: str = "http://team1-auth-service:8080"
    auth_verify_timeout_seconds: float = 1.0
    auth_verify_attempts: int = 2
    auth_retry_backoff_seconds: float = 0.1
    auth_breaker_failure_threshold: int = 5
    auth_breaker_reset_timeout_seconds: float = 15.0
    kafka_bootstrap_servers: str = "team1-kafka.team1-ns.svc.cluster.local:9092"
    kafka_delivery_timeout_seconds: float = 10.0
    outbox_poll_interval_seconds: float = 1.0
    worker_error_backoff_seconds: float = 5.0


def load_settings() -> Settings:
    """Load settings from process environment variables."""
    schema = validate_schema_name(os.environ.get("DB_SCHEMA", "profile"))
    storage_backend = os.environ.get("STORAGE_BACKEND", "postgres").strip().lower()
    if storage_backend not in ("postgres", "memory"):
        raise ValueError(f"Unsupported STORAGE_BACKEND: {storage_backend!r}")
    kafka_bootstrap_servers = os.environ.get(
        "KAFKA_BOOTSTRAP_SERVERS", "team1-kafka.team1-ns.svc.cluster.local:9092"
    ).strip()
    if not kafka_bootstrap_servers:
        raise ValueError("KAFKA_BOOTSTRAP_SERVERS must not be empty")

    return Settings(
        port=int(os.environ.get("PORT", "8080")),
        app_env=os.environ.get("APP_ENV", "production").strip().lower(),
        storage_backend=storage_backend,
        cors_origins=_parse_cors_origins(os.environ.get("CORS_ORIGINS", "*")),
        database_url=os.environ.get("DATABASE_URL", "").strip(),
        db_host=os.environ.get("DB_HOST", "localhost").strip(),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=os.environ.get("DB_NAME", "team1").strip(),
        db_user=os.environ.get("DB_USER", "team1").strip(),
        db_password=os.environ.get("DB_PASSWORD", ""),
        db_sslmode=os.environ.get("DB_SSLMODE", "prefer").strip(),
        db_connect_timeout=int(os.environ.get("DB_CONNECT_TIMEOUT", "3")),
        db_schema=schema,
        auth_base_url=os.environ.get("AUTH_BASE_URL", "http://team1-auth-service:8080").strip().rstrip("/"),
        auth_verify_timeout_seconds=_positive_float(
            "AUTH_VERIFY_TIMEOUT_SECONDS", os.environ.get("AUTH_VERIFY_TIMEOUT_SECONDS", "1.0")
        ),
        auth_verify_attempts=_positive_int("AUTH_VERIFY_ATTEMPTS", os.environ.get("AUTH_VERIFY_ATTEMPTS", "2")),
        auth_retry_backoff_seconds=_positive_float(
            "AUTH_RETRY_BACKOFF_SECONDS", os.environ.get("AUTH_RETRY_BACKOFF_SECONDS", "0.1")
        ),
        auth_breaker_failure_threshold=_positive_int(
            "AUTH_BREAKER_FAILURE_THRESHOLD", os.environ.get("AUTH_BREAKER_FAILURE_THRESHOLD", "5")
        ),
        auth_breaker_reset_timeout_seconds=_positive_float(
            "AUTH_BREAKER_RESET_TIMEOUT_SECONDS", os.environ.get("AUTH_BREAKER_RESET_TIMEOUT_SECONDS", "15.0")
        ),
        kafka_bootstrap_servers=kafka_bootstrap_servers,
        kafka_delivery_timeout_seconds=_positive_float(
            "KAFKA_DELIVERY_TIMEOUT_SECONDS", os.environ.get("KAFKA_DELIVERY_TIMEOUT_SECONDS", "10.0")
        ),
        outbox_poll_interval_seconds=_positive_float(
            "OUTBOX_POLL_INTERVAL_SECONDS", os.environ.get("OUTBOX_POLL_INTERVAL_SECONDS", "1.0")
        ),
        worker_error_backoff_seconds=_positive_float(
            "WORKER_ERROR_BACKOFF_SECONDS", os.environ.get("WORKER_ERROR_BACKOFF_SECONDS", "5.0")
        ),
    )


def build_postgres_conninfo(settings: Settings) -> str:
    """Build a libpq conninfo string safely without URL-interpolating special characters."""
    if settings.database_url:
        return settings.database_url
    return make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        sslmode=settings.db_sslmode,
        connect_timeout=settings.db_connect_timeout,
    )
