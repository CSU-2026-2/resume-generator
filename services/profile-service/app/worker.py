"""Worker process of profile-service: the outbox relay and the resume result consumer."""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Callable

import uvicorn
from fastapi import FastAPI, status
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import Settings, load_settings
from app.consumer import ResumeResultConsumer, ResumeResultHandler
from app.kafka import KafkaEventPublisher, KafkaHealth
from app.metrics import MetricsRegistry
from app.repository import ProfileRepository, build_repository
from app.relay import OutboxRelay

logger = logging.getLogger("profile-service")


@dataclass(frozen=True)
class WorkerLoop:
    """One background loop of the worker and the resource it owns."""

    name: str
    run: Callable[[], None]
    close: Callable[[], None] = lambda: None


def _build_loops(
    cfg: Settings,
    repo: ProfileRepository,
    metrics: MetricsRegistry,
    kafka_health: KafkaHealth,
    stop_event: threading.Event,
) -> list[WorkerLoop]:
    publisher = KafkaEventPublisher(
        bootstrap_servers=cfg.kafka_bootstrap_servers,
        delivery_timeout_ms=int(cfg.kafka_delivery_timeout_seconds * 1000),
        client_id="profile-service-relay",
    )
    relay = OutboxRelay(
        repo,
        publisher.publish,
        stop_event=stop_event,
        metrics=metrics,
        poll_interval_seconds=cfg.outbox_poll_interval_seconds,
        error_backoff_seconds=cfg.worker_error_backoff_seconds,
    )
    consumer = ResumeResultConsumer(
        ResumeResultHandler(repo, metrics),
        bootstrap_servers=cfg.kafka_bootstrap_servers,
        stop_event=stop_event,
        metrics=metrics,
        error_backoff_seconds=cfg.worker_error_backoff_seconds,
        kafka_reachable=kafka_health.reachable,
    )
    return [
        WorkerLoop(name="outbox-relay", run=relay.run, close=publisher.close),
        WorkerLoop(name="resume-consumer", run=consumer.run),
    ]


def _run_loop(loop: WorkerLoop) -> None:
    try:
        loop.run()
    except Exception:
        # A loop handles its own errors; getting here means it is broken. The thread ends
        # and the liveness probe fails, so Kubernetes restarts the pod.
        logger.exception("Worker loop %s crashed", loop.name)


def create_worker_app(
    settings: Settings | None = None,
    repository: ProfileRepository | None = None,
    loops: list[WorkerLoop] | None = None,
    metrics: MetricsRegistry | None = None,
    kafka_health: KafkaHealth | None = None,
    shutdown_timeout_seconds: float = 20.0,
) -> FastAPI:
    """Build the worker application without side effects at import time."""
    cfg = settings or load_settings()
    repo = repository or build_repository(cfg)
    registry = metrics or MetricsRegistry()
    health_check = kafka_health or KafkaHealth(bootstrap_servers=cfg.kafka_bootstrap_servers)
    stop_event = threading.Event()
    tasks = loops if loops is not None else _build_loops(cfg, repo, registry, health_check, stop_event)
    threads = [threading.Thread(target=_run_loop, args=(task,), name=task.name, daemon=True) for task in tasks]

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            repo.init_schema()
            logger.info("Profile storage initialized (backend=%s, schema=%s)", cfg.storage_backend, cfg.db_schema)
        except Exception as exc:
            # Keep /health alive so Kubernetes reports unready via /ready rather than CrashLoopBackOff.
            logger.warning("Database unavailable during startup; readiness probe will report 503: %s", exc)

        for thread in threads:
            thread.start()
        try:
            yield
        finally:
            stop_event.set()
            for thread in threads:
                thread.join(timeout=shutdown_timeout_seconds)
            for task in tasks:
                task.close()

    app = FastAPI(
        title="Resume Generator — Profile Worker",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.stop_event = stop_event
    app.state.threads = threads

    @app.get("/health", tags=["probes"])
    @app.get("/healthz", tags=["probes"])
    def health():
        running = {task.name: thread.is_alive() for task, thread in zip(tasks, threads)}
        if all(running.values()):
            return {"status": "ok", "service": "profile-worker", "loops": running}
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "error", "service": "profile-worker", "loops": running},
        )

    @app.get("/ready", tags=["probes"])
    @app.get("/readyz", tags=["probes"])
    def ready():
        database_ok = repo.ping()
        kafka_ok = health_check.reachable()
        body = {
            "status": "ready" if database_ok and kafka_ok else "not_ready",
            "database": "ok" if database_ok else "error",
            "kafka": "ok" if kafka_ok else "error",
        }
        if database_ok and kafka_ok:
            return body
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=body)

    @app.get("/metrics", tags=["observability"])
    def get_metrics():
        return PlainTextResponse(
            registry.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    uvicorn.run(app, host="0.0.0.0", port=settings.port)


app = create_worker_app()


if __name__ == "__main__":
    main()
