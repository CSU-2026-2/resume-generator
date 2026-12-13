"""FastAPI application for auth-service."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import Settings, build_postgres_conninfo, load_settings
from app.metrics import MetricsRegistry
from app.repository import (
    DatabaseUnavailableError,
    InMemoryUserRepository,
    PostgresUserRepository,
    UserAlreadyExistsError,
    UserRecord,
    UserRepository,
)
from app.schemas import (
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
    VerifyRequest,
    VerifyResponse,
)
from app.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

logger = logging.getLogger("auth-service")


def _build_repository(settings: Settings) -> UserRepository:
    if settings.storage_backend == "memory":
        return InMemoryUserRepository()
    return PostgresUserRepository(
        conninfo=build_postgres_conninfo(settings),
        schema=settings.db_schema,
    )


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _user_to_response(user: UserRecord) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        created_at=user.created_at,
    )


def create_app(
    settings: Settings | None = None,
    repository: UserRepository | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application without side effects at import time."""
    cfg = settings or load_settings()
    repo = repository or _build_repository(cfg)
    metrics = MetricsRegistry()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if cfg.app_env != "test" and not cfg.jwt_secret:
            raise RuntimeError("JWT_SECRET environment variable must be set")
        try:
            repo.init_schema()
            logger.info("Auth storage initialized (backend=%s, schema=%s)", cfg.storage_backend, cfg.db_schema)
        except DatabaseUnavailableError as exc:
            # Keep /health alive so Kubernetes reports unready via /ready rather than CrashLoopBackOff.
            logger.warning("Database unavailable during startup; readiness probe will report 503: %s", exc)
        yield
        repo.close()

    app = FastAPI(
        title="Resume Generator — Auth Service",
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
        metrics.observe_http(request.method, path_label, response.status_code, duration)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(DatabaseUnavailableError)
    async def handle_db_unavailable(_: Request, __: DatabaseUnavailableError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database temporarily unavailable"},
        )

    def _issue_token_response(user: UserRecord) -> TokenResponse:
        token, expires_in = create_access_token(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            secret=cfg.jwt_secret,
            algorithm=cfg.jwt_algorithm,
            expire_minutes=cfg.jwt_expire_minutes,
        )
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            expires_in=expires_in,
            user=_user_to_response(user),
        )

    def _verify_token_or_401(token: str | None) -> VerifyResponse:
        if not token:
            metrics.inc_verification("missing")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing bearer token",
            )
        try:
            payload = decode_access_token(
                token,
                secret=cfg.jwt_secret,
                algorithm=cfg.jwt_algorithm,
            )
        except InvalidTokenError as exc:
            metrics.inc_verification("invalid")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc

        metrics.inc_verification("valid")
        return VerifyResponse(
            valid=True,
            user_id=str(payload["sub"]),
            email=str(payload["email"]),
            full_name=str(payload.get("full_name", "")),
            role=str(payload["role"]),
            exp=int(payload["exp"]),
        )

    @app.get("/health", tags=["probes"])
    @app.get("/healthz", tags=["probes"])
    def health():
        return {"status": "ok", "service": "auth-service"}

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
            metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.post(
        "/api/v1/auth/register",
        response_model=TokenResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["auth"],
    )
    def register(payload: RegisterRequest):
        password_hash = hash_password(payload.password, rounds=cfg.bcrypt_rounds)
        try:
            user = repo.create_user(
                email=payload.email,
                full_name=payload.full_name,
                password_hash=password_hash,
                role="user",
            )
        except UserAlreadyExistsError as exc:
            metrics.inc_registration("conflict")
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User with this email already exists",
            ) from exc

        metrics.inc_registration("success")
        return _issue_token_response(user)

    @app.post("/api/v1/auth/login", response_model=TokenResponse, tags=["auth"])
    def login(payload: LoginRequest):
        user = repo.get_by_email(payload.email)
        if user is None or not verify_password(payload.password, user.password_hash):
            metrics.inc_login("invalid_credentials")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        metrics.inc_login("success")
        return _issue_token_response(user)

    @app.get("/api/v1/auth/me", response_model=UserResponse, tags=["auth"])
    def get_me(authorization: str | None = Header(default=None)):
        token = _extract_bearer_token(authorization)
        verified = _verify_token_or_401(token)
        user = repo.get_by_id(verified.user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
            )
        return _user_to_response(user)

    @app.get("/api/v1/auth/verify", response_model=VerifyResponse, tags=["auth"])
    def verify_get(authorization: str | None = Header(default=None)):
        return _verify_token_or_401(_extract_bearer_token(authorization))

    @app.post("/api/v1/auth/verify", response_model=VerifyResponse, tags=["auth"])
    def verify_post(
        payload: VerifyRequest | None = Body(default=None),
        authorization: str | None = Header(default=None),
    ):
        token = payload.token if payload and payload.token else _extract_bearer_token(authorization)
        return _verify_token_or_401(token)

    return app


app = create_app()
