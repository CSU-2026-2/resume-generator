"""Environment-driven configuration for auth-service."""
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


def _parse_cors_origins(raw: str) -> list[str]:
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    return origins or ["*"]


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    port: int = 8080
    app_env: str = "production"
    storage_backend: str = "postgres"
    database_url: str = ""
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "team1"
    db_user: str = "team1"
    db_password: str = ""
    db_sslmode: str = "prefer"
    db_connect_timeout: int = 3
    db_schema: str = "auth"
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60
    cors_origins: tuple[str, ...] = ("*",)
    bcrypt_rounds: int = 12


def load_settings() -> Settings:
    """Load settings from process environment variables."""
    schema = validate_schema_name(os.environ.get("DB_SCHEMA", "auth"))
    storage_backend = os.environ.get("STORAGE_BACKEND", "postgres").strip().lower()
    if storage_backend not in ("postgres", "memory"):
        raise ValueError(f"Unsupported STORAGE_BACKEND: {storage_backend!r}")

    return Settings(
        port=int(os.environ.get("PORT", "8080")),
        app_env=os.environ.get("APP_ENV", "production").strip().lower(),
        storage_backend=storage_backend,
        database_url=os.environ.get("DATABASE_URL", "").strip(),
        db_host=os.environ.get("DB_HOST", "localhost").strip(),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=os.environ.get("DB_NAME", "team1").strip(),
        db_user=os.environ.get("DB_USER", "team1").strip(),
        db_password=os.environ.get("DB_PASSWORD", ""),
        db_sslmode=os.environ.get("DB_SSLMODE", "prefer").strip(),
        db_connect_timeout=int(os.environ.get("DB_CONNECT_TIMEOUT", "3")),
        db_schema=schema,
        jwt_secret=os.environ.get("JWT_SECRET", ""),
        jwt_algorithm=os.environ.get("JWT_ALGORITHM", "HS256").strip(),
        jwt_expire_minutes=int(os.environ.get("JWT_EXPIRE_MINUTES", "60")),
        cors_origins=tuple(_parse_cors_origins(os.environ.get("CORS_ORIGINS", "*"))),
        bcrypt_rounds=int(os.environ.get("BCRYPT_ROUNDS", "12")),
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
