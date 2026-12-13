"""Pydantic request and response models for profile-service."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)

ResumeStatus = Literal["queued", "processing", "ready", "failed"]
ResumeTemplate = Literal["modern", "classic", "minimal"]
ResumeFormat = Literal["html", "markdown"]

Skill = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class _TrimmedModel(BaseModel):
    """Base model that strips surrounding whitespace from every text field."""

    @field_validator("*", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class ExperienceItem(_TrimmedModel):
    """One work history entry."""

    company: str = Field(default="", max_length=120)
    role: str = Field(default="", max_length=120)
    period: str = Field(default="", max_length=60)
    description: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _require_any_field(self) -> ExperienceItem:
        if not any((self.company, self.role, self.period, self.description)):
            raise ValueError("experience entry must have at least one non-empty field")
        return self


class EducationItem(_TrimmedModel):
    """One education entry."""

    institution: str = Field(default="", max_length=160)
    degree: str = Field(default="", max_length=160)
    period: str = Field(default="", max_length=60)

    @model_validator(mode="after")
    def _require_any_field(self) -> EducationItem:
        if not any((self.institution, self.degree, self.period)):
            raise ValueError("education entry must have at least one non-empty field")
        return self


class LinkItem(_TrimmedModel):
    """One contact link."""

    label: str = Field(default="", max_length=60)
    url: HttpUrl


class ProfileForm(_TrimmedModel):
    """Questionnaire submitted by the user; the stored unit of profile data."""

    full_name: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    email: EmailStr
    phone: str = Field(default="", max_length=40)
    location: str = Field(default="", max_length=120)
    summary: str = Field(default="", max_length=4000)
    experience: list[ExperienceItem] = Field(default_factory=list, max_length=30)
    education: list[EducationItem] = Field(default_factory=list, max_length=20)
    skills: list[Skill] = Field(default_factory=list, max_length=60)
    links: list[LinkItem] = Field(default_factory=list, max_length=20)


class Profile(ProfileForm):
    """Stored questionnaire with owner and update time."""

    user_id: str
    updated_at: datetime


class GenerateRequest(BaseModel):
    """Request to render a resume from the stored profile."""

    template: ResumeTemplate = "modern"
    format: ResumeFormat = "html"


class ResumeSummary(BaseModel):
    """Resume list item without the rendered content."""

    resume_id: str
    status: ResumeStatus
    template: str
    format: str
    created_at: datetime
    updated_at: datetime


class ResumeDetail(ResumeSummary):
    """Resume with its rendered content or failure reason."""

    content: str | None = None
    error: str | None = None


class ResumeList(BaseModel):
    """Resumes of one user."""

    items: list[ResumeSummary]
