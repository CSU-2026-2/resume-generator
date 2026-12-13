"""FastAPI application for profile-service."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Protocol

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app.auth_client import AuthClient, AuthUnavailableError, InvalidTokenError, Principal
from app.circuit_breaker import CircuitBreaker
from app.config import Settings, build_postgres_conninfo, load_settings
from app.events import build_generate_event
from app.metrics import MetricsRegistry
from app.repository import (
    DatabaseUnavailableError,
    InMemoryProfileRepository,
    PostgresProfileRepository,
    ProfileRepository,
    StoredProfile,
    StoredResume,
)
from app.schemas import GenerateRequest, Profile, ProfileForm, ResumeDetail, ResumeList, ResumeSummary

logger = logging.getLogger("profile-service")

DOWNLOAD_MEDIA_TYPES = {"html": "text/html; charset=utf-8", "markdown": "text/markdown; charset=utf-8"}
DOWNLOAD_FILE_EXTENSIONS = {"html": "html", "markdown": "md"}


class TokenVerifier(Protocol):
    """What the API needs from the auth-service client."""

    def verify(self, token: str) -> Principal: ...

    def close(self) -> None: ...


def _build_repository(settings: Settings) -> ProfileRepository:
    if settings.storage_backend == "memory":
        return InMemoryProfileRepository()
    return PostgresProfileRepository(conninfo=build_postgres_conninfo(settings), schema=settings.db_schema)


def _build_auth_client(settings: Settings, metrics: MetricsRegistry) -> AuthClient:
    breaker = CircuitBreaker(
        failure_threshold=settings.auth_breaker_failure_threshold,
        reset_timeout=settings.auth_breaker_reset_timeout_seconds,
        on_change=lambda state: metrics.observe_breaker("auth", state),
    )
    return AuthClient(
        base_url=settings.auth_base_url,
        breaker=breaker,
        timeout=settings.auth_verify_timeout_seconds,
        attempts=settings.auth_verify_attempts,
        backoff=settings.auth_retry_backoff_seconds,
    )


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        return ""
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def _profile_response(stored: StoredProfile) -> Profile:
    return Profile(user_id=stored.user_id, updated_at=stored.updated_at, **stored.form.model_dump(mode="json"))


def _summary(resume: StoredResume) -> ResumeSummary:
    return ResumeSummary(
        resume_id=resume.resume_id,
        status=resume.status,
        template=resume.template,
        format=resume.format,
        created_at=resume.created_at,
        updated_at=resume.updated_at,
    )


def _detail(resume: StoredResume) -> ResumeDetail:
    return ResumeDetail(content=resume.content, error=resume.error, **_summary(resume).model_dump())


def create_app(
    settings: Settings | None = None,
    repository: ProfileRepository | None = None,
    auth_client: TokenVerifier | None = None,
    metrics: MetricsRegistry | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application without side effects at import time."""
    cfg = settings or load_settings()
    repo = repository or _build_repository(cfg)
    registry = metrics or MetricsRegistry()
    auth = auth_client or _build_auth_client(cfg, registry)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            repo.init_schema()
            logger.info("Profile storage initialized (backend=%s, schema=%s)", cfg.storage_backend, cfg.db_schema)
        except DatabaseUnavailableError as exc:
            # Keep /health alive so Kubernetes reports unready via /ready rather than CrashLoopBackOff.
            logger.warning("Database unavailable during startup; readiness probe will report 503: %s", exc)
        yield
        repo.close()
        auth.close()

    app = FastAPI(
        title="Resume Generator — Profile Service",
        version="1.0.0",
        lifespan=lifespan,
    )

    allow_credentials = "*" not in cfg.cors_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.cors_origins),
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_metrics_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        start = time.perf_counter()
        response = await call_next(request)
        duration = time.perf_counter() - start
        route = request.scope.get("route")
        path_label = route.path if route is not None else "unmatched"
        registry.observe_http(request.method, path_label, response.status_code, duration)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(DatabaseUnavailableError)
    async def handle_db_unavailable(_: Request, __: DatabaseUnavailableError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database temporarily unavailable"},
        )

    def get_current_user(authorization: str | None = Header(default=None)) -> Principal:
        try:
            principal = auth.verify(_extract_bearer_token(authorization))
        except InvalidTokenError as exc:
            registry.inc_auth_verification("invalid")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc
        except AuthUnavailableError as exc:
            registry.inc_auth_verification("unavailable")
            logger.warning("Token verification is unavailable: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service unavailable",
            ) from exc
        registry.inc_auth_verification("remote")
        return principal

    def owned_resume(user_id: str, resume_id: str) -> StoredResume:
        resume = repo.get_resume(user_id, resume_id)
        if resume is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resume not found",
            )
        return resume

    @app.get("/health", tags=["probes"])
    @app.get("/healthz", tags=["probes"])
    def health():
        return {"status": "ok", "service": "profile-service"}

    @app.get("/ready", tags=["probes"])
    @app.get("/readyz", tags=["probes"])
    def ready():
        if repo.ping():
            return {"status": "ready", "database": "ok"}
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not_ready", "database": "error"},
        )

    @app.get("/metrics", tags=["observability"])
    def get_metrics():
        return PlainTextResponse(
            registry.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/api/v1/profile", response_model=Profile, tags=["profile"])
    def read_profile(current: Principal = Depends(get_current_user)):
        stored = repo.get_profile(current.user_id)
        if stored is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Profile not found",
            )
        return _profile_response(stored)

    @app.put("/api/v1/profile", response_model=Profile, tags=["profile"])
    def save_profile(payload: ProfileForm, current: Principal = Depends(get_current_user)):
        return _profile_response(repo.save_profile(current.user_id, payload))

    @app.post(
        "/api/v1/resumes/generate",
        response_model=ResumeSummary,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["resumes"],
    )
    def generate_resume(payload: GenerateRequest, current: Principal = Depends(get_current_user)):
        stored = repo.get_profile(current.user_id)
        if stored is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Profile not found. Save the profile before generating a resume.",
            )

        now = datetime.now(timezone.utc)
        resume_id = str(uuid.uuid4())
        event = build_generate_event(
            user_id=current.user_id,
            resume_id=resume_id,
            template=payload.template,
            fmt=payload.format,
            profile=stored.form,
            requested_at=now,
        )
        resume = repo.create_resume_request(
            current.user_id,
            resume_id=resume_id,
            template=payload.template,
            fmt=payload.format,
            created_at=now,
            event=event,
        )
        registry.inc_resume_request()
        return _summary(resume)

    @app.get("/api/v1/resumes", response_model=ResumeList, tags=["resumes"])
    def list_resumes(current: Principal = Depends(get_current_user)):
        return ResumeList(items=[_summary(resume) for resume in repo.list_resumes(current.user_id)])

    @app.get("/api/v1/resumes/{resume_id}", response_model=ResumeDetail, tags=["resumes"])
    def read_resume(resume_id: str, current: Principal = Depends(get_current_user)):
        return _detail(owned_resume(current.user_id, resume_id))

    @app.get("/api/v1/resumes/{resume_id}/download", tags=["resumes"])
    def download_resume(resume_id: str, current: Principal = Depends(get_current_user)):
        resume = owned_resume(current.user_id, resume_id)
        if resume.status != "ready" or resume.content is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Resume is not ready for download",
            )
        extension = DOWNLOAD_FILE_EXTENSIONS[resume.format]
        return Response(
            content=resume.content,
            media_type=DOWNLOAD_MEDIA_TYPES[resume.format],
            headers={"Content-Disposition": f'attachment; filename="resume-{resume.resume_id}.{extension}"'},
        )

    return app


app = create_app()
