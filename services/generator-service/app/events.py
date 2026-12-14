"""Kafka events of generator-service: the request it reads and the result it emits."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

GENERATE_TOPIC = "resume.generate"
GENERATED_TOPIC = "resume.generated"
TEMPLATES = ("modern", "classic", "minimal")
FORMATS = ("html", "markdown")


class _Lenient(BaseModel):
    """Ignores unknown fields, so the event may carry more than this service needs."""

    model_config = ConfigDict(extra="ignore")


class ExperienceItem(_Lenient):
    company: str = ""
    role: str = ""
    period: str = ""
    description: str = ""


class EducationItem(_Lenient):
    institution: str = ""
    degree: str = ""
    period: str = ""


class LinkItem(_Lenient):
    label: str = ""
    url: str = ""


class ProfileData(_Lenient):
    """Profile copy carried by the event; profile-service validates the original."""

    full_name: str = Field(min_length=1, max_length=120)
    title: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    summary: str = ""
    experience: list[ExperienceItem] = Field(default_factory=list, max_length=30)
    education: list[EducationItem] = Field(default_factory=list, max_length=20)
    skills: list[str] = Field(default_factory=list, max_length=60)
    links: list[LinkItem] = Field(default_factory=list, max_length=20)


class GenerateEvent(BaseModel):
    """Body of a `resume.generate` event, as agreed in the contract."""

    model_config = ConfigDict(extra="ignore")

    event_id: str = Field(min_length=1, max_length=64)
    resume_id: str = Field(min_length=1, max_length=64)
    user_id: str = Field(min_length=1, max_length=64)
    template: str = Field(min_length=1, max_length=32)
    format: str = Field(min_length=1, max_length=16)
    profile: ProfileData
    requested_at: str | None = None


@dataclass(frozen=True)
class GeneratedEvent:
    """A `resume.generated` message ready to be published, keyed by resume."""

    key: str
    payload: dict[str, object]
    topic: str = GENERATED_TOPIC


def parse_generate_event(value: bytes | None) -> GenerateEvent | None:
    if value is None:
        return None
    try:
        return GenerateEvent.model_validate_json(value)
    except ValidationError:
        return None


def build_generated_event(
    *,
    resume_id: str,
    user_id: str,
    fmt: str,
    status: Literal["ready", "failed"],
    content: str | None,
    error: str | None,
    generated_at: datetime,
    event_id_factory: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> GeneratedEvent:
    moment = generated_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return GeneratedEvent(
        key=resume_id,
        payload={
            "event_id": event_id_factory(),
            "resume_id": resume_id,
            "user_id": user_id,
            "status": status,
            "format": fmt,
            "content": content,
            "error": error,
            "generated_at": moment,
        },
    )
