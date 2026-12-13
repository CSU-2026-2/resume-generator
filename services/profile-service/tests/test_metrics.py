"""Tests for the Prometheus text exposition."""
from __future__ import annotations

from app.metrics import MetricsRegistry


def test_http_metrics_are_labelled_and_rendered():
    metrics = MetricsRegistry()
    metrics.observe_http("GET", "/api/v1/profile", 200, 0.01)
    metrics.observe_http("GET", "/api/v1/profile", 200, 0.03)
    metrics.observe_http("GET", "/api/v1/resumes", 503, 0.5)

    text = metrics.render_prometheus()

    assert 'profile_http_requests_total{method="GET",path="/api/v1/profile",status="200"} 2' in text
    assert 'profile_http_requests_total{method="GET",path="/api/v1/resumes",status="503"} 1' in text
    assert 'profile_http_request_duration_seconds_count{method="GET",path="/api/v1/profile"} 2' in text
    assert 'profile_http_request_duration_seconds_sum{method="GET",path="/api/v1/profile"} 0.040000' in text


def test_labels_with_special_characters_are_escaped():
    metrics = MetricsRegistry()
    metrics.observe_http("GET", '/api/v1/resumes/a"b\\c', 200, 0.0)

    text = metrics.render_prometheus()

    assert 'path="/api/v1/resumes/a\\"b\\\\c"' in text


def test_auth_and_breaker_metrics():
    metrics = MetricsRegistry()
    metrics.observe_breaker("auth", "closed")
    metrics.inc_auth_verification("remote")
    metrics.inc_auth_verification("remote")
    metrics.inc_auth_verification("invalid")

    metrics.observe_breaker("auth", "open")
    metrics.observe_breaker("auth", "half_open")
    metrics.observe_breaker("auth", "open")

    text = metrics.render_prometheus()

    assert 'profile_auth_verifications_total{outcome="remote"} 2' in text
    assert 'profile_auth_verifications_total{outcome="invalid"} 1' in text
    assert 'profile_circuit_breaker_state{breaker="auth",state="closed"} 0' in text
    assert 'profile_circuit_breaker_state{breaker="auth",state="open"} 1' in text
    assert 'profile_circuit_breaker_state{breaker="auth",state="half_open"} 0' in text
    assert 'profile_circuit_breaker_opens_total{breaker="auth"} 2' in text
