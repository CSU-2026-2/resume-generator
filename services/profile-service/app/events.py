"""Outgoing event of profile-service: the resume generation request."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from app.repository import OutboxEvent
from app.schemas import ProfileForm

GENERATE_TOPIC = "resume.generate"


def build_generate_event(
    *,
    user_id: str,
    resume_id: str,
    template: str,
    fmt: str,
    profile: ProfileForm,
    requested_at: datetime,
) -> OutboxEvent:
    """Build the `resume.generate` event from the contract, keyed by user."""
    event_id = str(uuid.uuid4())
    payload = {
        "event_id": event_id,
        "resume_id": resume_id,
        "user_id": user_id,
        "template": template,
        "format": fmt,
        "profile": profile.model_dump(mode="json"),
        "requested_at": _iso_utc(requested_at),
    }
    return OutboxEvent(
        event_id=event_id,
        resume_id=resume_id,
        topic=GENERATE_TOPIC,
        key=user_id,
        payload=payload,
        created_at=requested_at,
    )


def _iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
