"""Tests for the outgoing resume.generate event."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.events import GENERATE_TOPIC, build_generate_event
from app.repository import OutboxEvent
from app.schemas import ProfileForm

USER_ID = "550e8400-e29b-41d4-a716-446655440000"
RESUME_ID = "c7a9f2d4-1234-4abc-8def-112233445566"
REQUESTED_AT = datetime(2026, 12, 13, 7, 12, 0, 123456, tzinfo=timezone.utc)

CONTRACT_FIELDS = {"event_id", "resume_id", "user_id", "template", "format", "profile", "requested_at"}


def profile() -> ProfileForm:
    return ProfileForm.model_validate(
        {
            "full_name": "Иван Петров",
            "title": "Backend Engineer",
            "email": "ivan@example.com",
            "skills": ["Python", "Kafka"],
            "links": [{"label": "GitHub", "url": "https://github.com/example"}],
        }
    )


def build(**overrides) -> OutboxEvent:
    args = {
        "user_id": USER_ID,
        "resume_id": RESUME_ID,
        "template": "modern",
        "fmt": "html",
        "profile": profile(),
        "requested_at": REQUESTED_AT,
    }
    args.update(overrides)
    return build_generate_event(**args)


def test_event_matches_the_contract():
    form = profile()

    event = build(profile=form)

    assert event.topic == GENERATE_TOPIC == "resume.generate"
    assert event.key == USER_ID
    assert event.resume_id == RESUME_ID
    assert event.created_at == REQUESTED_AT
    assert event.published_at is None
    assert set(event.payload) == CONTRACT_FIELDS
    assert event.payload["event_id"] == event.event_id
    uuid.UUID(event.event_id)
    assert event.payload["resume_id"] == RESUME_ID
    assert event.payload["user_id"] == USER_ID
    assert (event.payload["template"], event.payload["format"]) == ("modern", "html")
    assert event.payload["profile"] == form.model_dump(mode="json")
    assert event.payload["requested_at"] == "2026-12-13T07:12:00.123Z"


def test_request_time_is_serialized_in_utc():
    local_time = datetime(2026, 12, 13, 12, 12, tzinfo=timezone(timedelta(hours=5)))

    event = build(requested_at=local_time)

    assert event.payload["requested_at"] == "2026-12-13T07:12:00.000Z"


def test_each_request_gets_its_own_event_id():
    assert build().event_id != build().event_id
