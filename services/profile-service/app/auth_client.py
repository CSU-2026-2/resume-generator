"""Access token verification through auth-service."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.circuit_breaker import CircuitBreaker, CircuitOpenError

logger = logging.getLogger("profile-service")

VERIFY_PATH = "/api/v1/auth/verify"


class AuthError(Exception):
    """Base error for token verification."""


class InvalidTokenError(AuthError):
    """The token is missing, damaged, or expired: auth-service answered 401."""


class AuthUnavailableError(AuthError):
    """auth-service could not be reached, answered wrongly, or the circuit breaker is open."""


class _UpstreamError(Exception):
    """Internal marker: this attempt failed in a way a retry may fix."""


class _VerifyResponse(BaseModel):
    """Body of a successful `POST /api/v1/auth/verify`."""

    valid: Literal[True]
    user_id: str = Field(min_length=1)


@dataclass(frozen=True)
class Principal:
    """Identity behind a verified access token."""

    user_id: str


class AuthClient:
    """Verifies access tokens by calling auth-service, with retries and a circuit breaker.

    Timeouts, connection errors and 5xx responses are retried up to `attempts` times in
    total and each counts as a failure for the breaker. A 401 is a valid answer and is
    neither retried nor counted.
    """

    def __init__(
        self,
        *,
        base_url: str,
        breaker: CircuitBreaker,
        timeout: float = 1.0,
        attempts: int = 2,
        backoff: float = 0.1,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be >= 1")
        self._breaker = breaker
        self._attempts = attempts
        self._backoff = backoff
        self._sleep = sleep
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def verify(self, token: str) -> Principal:
        """Return the identity behind a token.

        Raises InvalidTokenError when auth-service rejects the token and AuthUnavailableError
        when auth-service cannot be used.
        """
        if not token:
            raise InvalidTokenError("Missing bearer token")

        for attempt in range(1, self._attempts + 1):
            try:
                return self._call(token)
            except CircuitOpenError as exc:
                raise AuthUnavailableError("auth-service circuit breaker is open") from exc
            except _UpstreamError as exc:
                if attempt == self._attempts:
                    logger.error("auth-service failed on all %d attempt(s): %s", attempt, exc)
                    raise AuthUnavailableError("auth-service is unavailable") from exc
                logger.warning("auth-service attempt %d of %d failed: %s", attempt, self._attempts, exc)
                self._sleep(self._backoff)
        raise AssertionError("unreachable")

    def close(self) -> None:
        self._client.close()

    def _call(self, token: str) -> Principal:
        with self._breaker.request():
            try:
                response = self._client.post(VERIFY_PATH, json={"token": token})
            except httpx.HTTPError as exc:
                raise _UpstreamError(f"{type(exc).__name__}") from exc
            if response.status_code >= 500:
                raise _UpstreamError(f"HTTP {response.status_code}")

        if response.status_code == 401:
            raise InvalidTokenError("Invalid or expired token")
        if response.status_code != 200:
            raise AuthUnavailableError(f"auth-service answered with HTTP {response.status_code}")
        try:
            body = _VerifyResponse.model_validate_json(response.content)
        except ValidationError as exc:
            logger.error("auth-service returned an unexpected response body")
            raise AuthUnavailableError("auth-service returned an unexpected response") from exc
        return Principal(user_id=body.user_id)
