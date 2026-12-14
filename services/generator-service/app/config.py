"""Environment-driven configuration for generator-service."""
from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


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


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    port: int = 8080
    kafka_bootstrap_servers: str = "team1-kafka.team1-ns.svc.cluster.local:9092"
    kafka_delivery_timeout_seconds: float = 10.0
    avatar_size: int = 512
    avatar_font: str = DEFAULT_FONT
    worker_error_backoff_seconds: float = 5.0
    shutdown_timeout_seconds: float = 20.0


def load_settings() -> Settings:
    """Load settings from process environment variables."""
    bootstrap_servers = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "").strip() or Settings.kafka_bootstrap_servers
    return Settings(
        port=_positive_int("PORT", os.environ.get("PORT", "8080")),
        kafka_bootstrap_servers=bootstrap_servers,
        kafka_delivery_timeout_seconds=_positive_float(
            "KAFKA_DELIVERY_TIMEOUT_SECONDS", os.environ.get("KAFKA_DELIVERY_TIMEOUT_SECONDS", "10.0")
        ),
        avatar_size=_positive_int("AVATAR_SIZE", os.environ.get("AVATAR_SIZE", "512")),
        avatar_font=os.environ.get("AVATAR_FONT", "").strip() or DEFAULT_FONT,
        worker_error_backoff_seconds=_positive_float(
            "WORKER_ERROR_BACKOFF_SECONDS", os.environ.get("WORKER_ERROR_BACKOFF_SECONDS", "5.0")
        ),
        shutdown_timeout_seconds=_positive_float(
            "SHUTDOWN_TIMEOUT_SECONDS", os.environ.get("SHUTDOWN_TIMEOUT_SECONDS", "20.0")
        ),
    )
