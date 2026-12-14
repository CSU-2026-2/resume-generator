"""Tests for the generator: one request in, one result out."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.events import GeneratedEvent
from app.generator import FAILED, READY, SKIPPED, ResumeGenerator
from app.metrics import MetricsRegistry
from app.render import UnsupportedRenderError

NOW = datetime(2026, 12, 13, 7, 12, 3, tzinfo=timezone.utc)


def request(**overrides) -> bytes:
    body = {
        "event_id": "e1",
        "resume_id": "r1",
        "user_id": "u1",
        "template": "modern",
        "format": "html",
        "profile": {"full_name": "Иван Петров"},
    }
    body.update(overrides)
    return json.dumps(body).encode("utf-8")


class Recorder:
    """Stands in for the publisher and keeps every event."""

    def __init__(self) -> None:
        self.events: list[GeneratedEvent] = []

    def __call__(self, event: GeneratedEvent) -> None:
        self.events.append(event)

    @property
    def last(self) -> dict:
        return self.events[-1].payload


@pytest.fixture()
def published() -> Recorder:
    return Recorder()


def make_generator(published: Recorder, render=lambda event: "DOC", metrics=None) -> ResumeGenerator:
    return ResumeGenerator(render, published, metrics or MetricsRegistry(), now=lambda: NOW)


def test_ready_result_is_published(published):
    metrics = MetricsRegistry()

    assert make_generator(published, metrics=metrics).handle(request()) == READY

    assert published.events[0].key == "r1"
    assert published.last == {
        "event_id": published.last["event_id"],
        "resume_id": "r1",
        "user_id": "u1",
        "status": "ready",
        "format": "html",
        "content": "DOC",
        "error": None,
        "generated_at": "2026-12-13T07:12:03.000Z",
    }
    assert 'generator_events_total{outcome="ready"} 1' in metrics.render_prometheus()
    assert 'generator_render_seconds_count{template="modern",format="html"} 1' in metrics.render_prometheus()


def test_unsupported_template_becomes_a_failed_result(published):
    def render(event):
        raise UnsupportedRenderError("unsupported template 'fancy'")

    assert make_generator(published, render).handle(request(template="fancy")) == FAILED
    assert (published.last["status"], published.last["content"], published.last["error"]) == (
        "failed",
        None,
        "unsupported template 'fancy'",
    )


def test_rendering_crash_becomes_a_failed_result(published):
    def render(event):
        raise RuntimeError("pillow is broken")

    assert make_generator(published, render).handle(request()) == FAILED
    assert published.last["error"] == "pillow is broken"


def test_malformed_event_is_skipped_without_publishing(published):
    assert make_generator(published).handle(b"not json") == SKIPPED
    assert published.events == []


def test_publish_failure_propagates(published):
    def failing(event: GeneratedEvent) -> None:
        raise RuntimeError("broker down")

    generator = ResumeGenerator(lambda event: "DOC", failing, MetricsRegistry(), now=lambda: NOW)

    with pytest.raises(RuntimeError, match="broker down"):
        generator.handle(request())
