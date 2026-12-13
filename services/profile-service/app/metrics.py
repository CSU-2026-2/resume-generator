"""Lightweight thread-safe Prometheus text exposition metrics."""
from __future__ import annotations

import threading
from collections import defaultdict

from app.circuit_breaker import OPEN, STATES

OUTBOX_PENDING = "profile_outbox_pending"

GAUGE_HELP = {
    OUTBOX_PENDING: "Outbox events that are written but not yet acknowledged by Kafka.",
}


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    joined = ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels)
    return "{" + joined + "}"


class MetricsRegistry:
    """In-process counters, gauges and duration sums rendered in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self._http_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._http_duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self._auth_verifications: dict[str, int] = defaultdict(int)
        self._breaker_states: dict[str, str] = {}
        self._breaker_opens: dict[str, int] = defaultdict(int)
        self._resume_requests = 0
        self._outbox_events: dict[str, int] = defaultdict(int)
        self._resume_events: dict[str, int] = defaultdict(int)
        self._gauges: dict[str, float] = {}

    def observe_http(self, method: str, path: str, status_code: int, duration_seconds: float) -> None:
        with self._lock:
            self._http_requests[(method, path, str(status_code))] += 1
            self._http_duration_sum[(method, path)] += duration_seconds
            self._http_duration_count[(method, path)] += 1

    def inc_auth_verification(self, outcome: str) -> None:
        with self._lock:
            self._auth_verifications[outcome] += 1

    def inc_resume_request(self) -> None:
        with self._lock:
            self._resume_requests += 1

    def inc_outbox_event(self, outcome: str, count: int = 1) -> None:
        with self._lock:
            self._outbox_events[outcome] += count

    def inc_resume_event(self, outcome: str) -> None:
        with self._lock:
            self._resume_events[outcome] += 1

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def observe_breaker(self, name: str, state: str) -> None:
        """Record the current state of a circuit breaker and count each time it opens."""
        with self._lock:
            self._breaker_states[name] = state
            if state == OPEN:
                self._breaker_opens[name] += 1

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            lines.append("# HELP profile_http_requests_total Total HTTP requests processed by profile-service.")
            lines.append("# TYPE profile_http_requests_total counter")
            for (method, path, status), count in sorted(self._http_requests.items()):
                labels = _format_labels((("method", method), ("path", path), ("status", status)))
                lines.append(f"profile_http_requests_total{labels} {count}")

            lines.append("# HELP profile_http_request_duration_seconds_sum Total HTTP request duration in seconds.")
            lines.append("# TYPE profile_http_request_duration_seconds_sum counter")
            for (method, path), total in sorted(self._http_duration_sum.items()):
                labels = _format_labels((("method", method), ("path", path)))
                lines.append(f"profile_http_request_duration_seconds_sum{labels} {total:.6f}")

            lines.append("# HELP profile_http_request_duration_seconds_count Total timed HTTP requests.")
            lines.append("# TYPE profile_http_request_duration_seconds_count counter")
            for (method, path), count in sorted(self._http_duration_count.items()):
                labels = _format_labels((("method", method), ("path", path)))
                lines.append(f"profile_http_request_duration_seconds_count{labels} {count}")

            lines.append("# HELP profile_auth_verifications_total Access token verifications requested by profile-service.")
            lines.append("# TYPE profile_auth_verifications_total counter")
            for outcome, count in sorted(self._auth_verifications.items()):
                labels = _format_labels((("outcome", outcome),))
                lines.append(f"profile_auth_verifications_total{labels} {count}")

            lines.append("# HELP profile_circuit_breaker_state Circuit breaker state: 1 for the current state.")
            lines.append("# TYPE profile_circuit_breaker_state gauge")
            for name, current in sorted(self._breaker_states.items()):
                for state in STATES:
                    labels = _format_labels((("breaker", name), ("state", state)))
                    lines.append(f"profile_circuit_breaker_state{labels} {1 if state == current else 0}")

            lines.append("# HELP profile_circuit_breaker_opens_total Times the circuit breaker tripped open.")
            lines.append("# TYPE profile_circuit_breaker_opens_total counter")
            for name, count in sorted(self._breaker_opens.items()):
                labels = _format_labels((("breaker", name),))
                lines.append(f"profile_circuit_breaker_opens_total{labels} {count}")

            lines.append("# HELP profile_resume_requests_total Resume generation requests accepted by profile-service.")
            lines.append("# TYPE profile_resume_requests_total counter")
            lines.append(f"profile_resume_requests_total {self._resume_requests}")

            lines.append("# HELP profile_outbox_events_total Outbox events handled by the relay, by outcome.")
            lines.append("# TYPE profile_outbox_events_total counter")
            for outcome, count in sorted(self._outbox_events.items()):
                labels = _format_labels((("outcome", outcome),))
                lines.append(f"profile_outbox_events_total{labels} {count}")

            lines.append("# HELP profile_resume_events_total resume.generated events read by the worker, by outcome.")
            lines.append("# TYPE profile_resume_events_total counter")
            for outcome, count in sorted(self._resume_events.items()):
                labels = _format_labels((("outcome", outcome),))
                lines.append(f"profile_resume_events_total{labels} {count}")

            for name, help_text in GAUGE_HELP.items():
                if name in self._gauges:
                    lines.append(f"# HELP {name} {help_text}")
                    lines.append(f"# TYPE {name} gauge")
                    lines.append(f"{name} {self._gauges[name]:g}")

        return "\n".join(lines) + "\n"
