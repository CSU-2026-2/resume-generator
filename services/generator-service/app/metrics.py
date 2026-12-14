"""Lightweight thread-safe Prometheus text exposition metrics."""
from __future__ import annotations

import threading
from collections import defaultdict


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{v}"' for k, v in labels) + "}"


class MetricsRegistry:
    """In-process counters and duration sums rendered in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, int] = defaultdict(int)
        self._render_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._render_count: dict[tuple[str, str], int] = defaultdict(int)

    def inc_event(self, outcome: str) -> None:
        with self._lock:
            self._events[outcome] += 1

    def observe_render(self, template: str, fmt: str, duration_seconds: float) -> None:
        with self._lock:
            self._render_sum[(template, fmt)] += duration_seconds
            self._render_count[(template, fmt)] += 1

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            lines.append("# HELP generator_events_total resume.generate events read by generator-service, by outcome.")
            lines.append("# TYPE generator_events_total counter")
            for outcome, count in sorted(self._events.items()):
                lines.append(f"generator_events_total{_format_labels((('outcome', outcome),))} {count}")

            lines.append("# HELP generator_render_seconds_sum Total time spent rendering resumes in seconds.")
            lines.append("# TYPE generator_render_seconds_sum counter")
            for key, total in sorted(self._render_sum.items()):
                labels = _format_labels((("template", key[0]), ("format", key[1])))
                lines.append(f"generator_render_seconds_sum{labels} {total:.6f}")

            lines.append("# HELP generator_render_seconds_count Resumes rendered.")
            lines.append("# TYPE generator_render_seconds_count counter")
            for key, count in sorted(self._render_count.items()):
                labels = _format_labels((("template", key[0]), ("format", key[1])))
                lines.append(f"generator_render_seconds_count{labels} {count}")

        return "\n".join(lines) + "\n"
