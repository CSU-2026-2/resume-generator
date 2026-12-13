"""Pydantic request and response models for auth-service."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    """Payload for user registration."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    full_name: str = Field(min_length=1, max_length=120)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("full_name")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("full_name must not be blank")
        return stripped

    @field_validator("password")
    @classmethod
    def check_password_utf8_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("password must be at most 72 UTF-8 bytes")
        return value


class LoginRequest(BaseModel):
    """Payload for user login."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=72)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class UserResponse(BaseModel):
    """Public representation of a user account."""

    id: str
    email: EmailStr
    full_name: str
    role: str
    created_at: datetime


class TokenResponse(BaseModel):
    """Access token paired with user details."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse


class VerifyRequest(BaseModel):
    """Optional JSON body for POST /api/v1/auth/verify."""

    token: str | None = None


class VerifyResponse(BaseModel):
    """Verification result returned to downstream microservices."""

    valid: bool = True
    user_id: str
    email: EmailStr
    full_name: str
    role: str
    exp: int
