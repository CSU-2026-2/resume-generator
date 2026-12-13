"""Lightweight thread-safe Prometheus text exposition metrics."""
from __future__ import annotations

import threading
from collections import defaultdict


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    joined = ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels)
    return "{" + joined + "}"


class MetricsRegistry:
    """In-process counters and duration sums rendered in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self._http_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._http_duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self._registrations: dict[str, int] = defaultdict(int)
        self._logins: dict[str, int] = defaultdict(int)
        self._verifications: dict[str, int] = defaultdict(int)

    def observe_http(self, method: str, path: str, status_code: int, duration_seconds: float) -> None:
        with self._lock:
            self._http_requests[(method, path, str(status_code))] += 1
            self._http_duration_sum[(method, path)] += duration_seconds
            self._http_duration_count[(method, path)] += 1

    def inc_registration(self, outcome: str) -> None:
        with self._lock:
            self._registrations[outcome] += 1

    def inc_login(self, outcome: str) -> None:
        with self._lock:
            self._logins[outcome] += 1

    def inc_verification(self, outcome: str) -> None:
        with self._lock:
            self._verifications[outcome] += 1

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            lines.append("# HELP auth_http_requests_total Total HTTP requests processed by auth-service.")
            lines.append("# TYPE auth_http_requests_total counter")
            for (method, path, status), count in sorted(self._http_requests.items()):
                labels = _format_labels((("method", method), ("path", path), ("status", status)))
                lines.append(f"auth_http_requests_total{labels} {count}")

            lines.append("# HELP auth_http_request_duration_seconds_sum Total HTTP request duration in seconds.")
            lines.append("# TYPE auth_http_request_duration_seconds_sum counter")
            for (method, path), total in sorted(self._http_duration_sum.items()):
                labels = _format_labels((("method", method), ("path", path)))
                lines.append(f"auth_http_request_duration_seconds_sum{labels} {total:.6f}")

            lines.append("# HELP auth_http_request_duration_seconds_count Total timed HTTP requests.")
            lines.append("# TYPE auth_http_request_duration_seconds_count counter")
            for (method, path), count in sorted(self._http_duration_count.items()):
                labels = _format_labels((("method", method), ("path", path)))
                lines.append(f"auth_http_request_duration_seconds_count{labels} {count}")

            lines.append("# HELP auth_registrations_total Registration attempts by outcome.")
            lines.append("# TYPE auth_registrations_total counter")
            for outcome, count in sorted(self._registrations.items()):
                labels = _format_labels((("outcome", outcome),))
                lines.append(f"auth_registrations_total{labels} {count}")

            lines.append("# HELP auth_logins_total Login attempts by outcome.")
            lines.append("# TYPE auth_logins_total counter")
            for outcome, count in sorted(self._logins.items()):
                labels = _format_labels((("outcome", outcome),))
                lines.append(f"auth_logins_total{labels} {count}")

            lines.append("# HELP auth_verifications_total Token verification attempts by outcome.")
            lines.append("# TYPE auth_verifications_total counter")
            for outcome, count in sorted(self._verifications.items()):
                labels = _format_labels((("outcome", outcome),))
                lines.append(f"auth_verifications_total{labels} {count}")

        return "\n".join(lines) + "\n"
