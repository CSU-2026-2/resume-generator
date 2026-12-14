"""Tests for parsing `resume.generate` and building `resume.generated`."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.events import GENERATED_TOPIC, build_generated_event, parse_generate_event

NOW = datetime(2026, 12, 13, 7, 12, 3, tzinfo=timezone.utc)


def generate_body(**overrides) -> dict:
    body = {
        "event_id": "e1",
        "resume_id": "r1",
        "user_id": "u1",
        "template": "modern",
        "format": "html",
        "profile": {"full_name": "Иван Петров", "title": "Backend", "skills": ["Python"], "unknown": 1},
        "requested_at": "2026-12-13T07:12:00Z",
    }
    body.update(overrides)
    return body


def test_parses_the_contract_event():
    event = parse_generate_event(json.dumps(generate_body()).encode("utf-8"))

    assert event is not None
    assert (event.resume_id, event.template, event.format) == ("r1", "modern", "html")
    assert (event.profile.full_name, event.profile.skills) == ("Иван Петров", ["Python"])


@pytest.mark.parametrize(
    "value",
    [
        None,
        b"",
        b"not json",
        b"[]",
        b"{}",
        json.dumps(generate_body(profile={"title": "no name"})).encode(),
        json.dumps(generate_body(resume_id="")).encode(),
        json.dumps(generate_body(profile={"full_name": "Иван", "skills": "Python"})).encode(),
    ],
)
def test_malformed_events_are_rejected(value):
    assert parse_generate_event(value) is None


def test_build_generated_event_follows_the_contract():
    event = build_generated_event(
        resume_id="r1",
        user_id="u1",
        fmt="html",
        status="ready",
        content="<p>x</p>",
        error=None,
        generated_at=NOW,
        event_id_factory=lambda: "e2",
    )

    assert event.topic == GENERATED_TOPIC
    assert event.key == "r1"
    assert event.payload == {
        "event_id": "e2",
        "resume_id": "r1",
        "user_id": "u1",
        "status": "ready",
        "format": "html",
        "content": "<p>x</p>",
        "error": None,
        "generated_at": "2026-12-13T07:12:03.000Z",
    }
