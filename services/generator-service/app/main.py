"""generator-service process: the Kafka consumer thread plus probes and metrics."""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from typing import Callable

import uvicorn
from fastapi import FastAPI, status
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import Settings, load_settings
from app.consumer import GenerateConsumer
from app.generator import ResumeGenerator, default_renderer
from app.kafka import KafkaHealth, KafkaResultPublisher
from app.metrics import MetricsRegistry

logger = logging.getLogger("generator-service")


def _run_loop(run: Callable[[], None]) -> None:
    try:
        run()
    except Exception:
        # The loop handles its own errors; getting here means it is broken. The thread ends
        # and the liveness probe fails, so Kubernetes restarts the pod.
        logger.exception("Consumer loop crashed")


def create_app(
    settings: Settings | None = None,
    *,
    consumer: Callable[[], None] | None = None,
    on_shutdown: Callable[[], None] | None = None,
    kafka_health: KafkaHealth | None = None,
    metrics: MetricsRegistry | None = None,
) -> FastAPI:
    """Build the application without side effects at import time.

    `consumer` and `on_shutdown` replace the Kafka consumer loop and the producer shutdown,
    so tests can run the probes without a broker.
    """
    cfg = settings or load_settings()
    registry = metrics or MetricsRegistry()
    health_check = kafka_health or KafkaHealth(bootstrap_servers=cfg.kafka_bootstrap_servers)
    stop_event = threading.Event()

    if consumer is None:
        publisher = KafkaResultPublisher(
            bootstrap_servers=cfg.kafka_bootstrap_servers,
            delivery_timeout_ms=int(cfg.kafka_delivery_timeout_seconds * 1000),
            client_id="generator-service",
        )
        generator = ResumeGenerator(
            default_renderer(avatar_size=cfg.avatar_size, avatar_font=cfg.avatar_font),
            publisher.publish,
            registry,
        )
        consumer = GenerateConsumer(
            generator,
            bootstrap_servers=cfg.kafka_bootstrap_servers,
            stop_event=stop_event,
            metrics=registry,
            error_backoff_seconds=cfg.worker_error_backoff_seconds,
            kafka_reachable=health_check.reachable,
        ).run
        on_shutdown = on_shutdown or publisher.close
    thread = threading.Thread(target=_run_loop, args=(consumer,), name="generate-consumer", daemon=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        thread.start()
        try:
            yield
        finally:
            stop_event.set()
            thread.join(timeout=cfg.shutdown_timeout_seconds)
            if on_shutdown is not None:
                on_shutdown()

    app = FastAPI(title="Resume Generator — Generator Service", version="1.0.0", lifespan=lifespan)
    app.state.stop_event = stop_event
    app.state.threads = [thread]

    @app.get("/health", tags=["probes"])
    @app.get("/healthz", tags=["probes"])
    def health():
        running = thread.is_alive()
        if running:
            return {"status": "ok", "service": "generator", "consumer": running}
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "error", "service": "generator", "consumer": running},
        )

    @app.get("/ready", tags=["probes"])
    @app.get("/readyz", tags=["probes"])
    def ready():
        kafka_ok = not stop_event.is_set() and health_check.reachable()
        body = {"status": "ready" if kafka_ok else "not_ready", "kafka": "ok" if kafka_ok else "error"}
        if kafka_ok:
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


app = create_app()


if __name__ == "__main__":
    main()
