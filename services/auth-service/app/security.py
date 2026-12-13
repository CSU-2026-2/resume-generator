"""Password hashing and JWT issuance/verification helpers."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt


class InvalidTokenError(Exception):
    """Raised when a JWT is malformed, tampered with, or otherwise invalid."""


class TokenExpiredError(InvalidTokenError):
    """Raised when a JWT has expired."""


def hash_password(password: str, rounds: int = 12) -> str:
    """Hash a UTF-8 password using bcrypt."""
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > 72:
        raise ValueError("Password exceeds 72 UTF-8 bytes")
    salt = bcrypt.gensalt(rounds=rounds)
    return bcrypt.hashpw(password_bytes, salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > 72 or not password_hash:
        return False
    try:
        return bcrypt.checkpw(password_bytes, password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(
    *,
    user_id: str,
    email: str,
    full_name: str,
    role: str,
    secret: str,
    algorithm: str = "HS256",
    expire_minutes: int = 60,
) -> tuple[str, int]:
    """Create a signed JWT access token and return (token, expires_in_seconds)."""
    if not secret:
        raise ValueError("JWT_SECRET must be configured")

    now = datetime.now(timezone.utc)
    expires_delta = timedelta(minutes=expire_minutes)
    exp = now + expires_delta
    payload: dict[str, Any] = {
        "sub": user_id,
        "email": email,
        "full_name": full_name,
        "role": role,
        "iss": "auth-service",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, secret, algorithm=algorithm)
    return token, int(expires_delta.total_seconds())


def decode_access_token(
    token: str,
    *,
    secret: str,
    algorithm: str = "HS256",
) -> dict[str, Any]:
    """Decode and validate a JWT access token."""
    if not secret:
        raise InvalidTokenError("JWT verification is not configured")
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[algorithm],
            issuer="auth-service",
            options={"require": ["sub", "email", "role", "exp", "iat", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpiredError("Token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise InvalidTokenError("Invalid token") from exc
    return payload
