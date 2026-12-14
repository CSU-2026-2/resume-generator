"""Load test of the resume generation path.

Logs in (or registers a throwaway user), fills the profile, sends generation requests at a
fixed rate and reports request latency plus how many resumes became ready.
"""
from __future__ import annotations

import argparse
import asyncio
import random
import sys
import time
import uuid

import httpx

TEMPLATES = ("modern", "classic", "minimal")
FORMATS = ("html", "markdown")

PROFILE = {
    "full_name": "Иван Петров",
    "title": "Backend Engineer",
    "email": "load@example.com",
    "phone": "+7 900 123-45-67",
    "location": "Челябинск",
    "summary": "Опыт разработки распределённых сервисов, CI/CD и Kubernetes.",
    "experience": [
        {
            "company": "Acme Corp",
            "role": "Python Developer",
            "period": "2024 — настоящее время",
            "description": "Разработка микросервисов на FastAPI, Kafka и PostgreSQL.",
        }
    ],
    "education": [{"institution": "ЧелГУ", "degree": "Магистратура, Прикладная информатика", "period": "2025 — 2027"}],
    "skills": ["Python", "FastAPI", "PostgreSQL", "Kafka", "Kubernetes", "Helm"],
    "links": [{"label": "GitHub", "url": "https://github.com/example"}],
}


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(int(len(ordered) * fraction), len(ordered) - 1)]


class Report:
    def __init__(self) -> None:
        self.started_at = time.monotonic()
        self.sent = 0
        self.ok = 0
        self.errors: dict[str, int] = {}
        self.latencies: list[float] = []
        self.resume_ids: list[str] = []
        self.load_seconds = 0.0
        self._last_progress = self.started_at

    def record_ok(self, latency: float, resume_id: str) -> None:
        self.sent += 1
        self.ok += 1
        self.latencies.append(latency)
        self.resume_ids.append(resume_id)
        self.progress()

    def record_error(self, reason: str) -> None:
        self.sent += 1
        self.errors[reason] = self.errors.get(reason, 0) + 1
        self.progress()

    def progress(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_progress >= 5:
            self._last_progress = now
            elapsed = now - self.started_at
            failed = sum(self.errors.values())
            print(
                f"[{elapsed:6.1f}s] sent {self.sent} ok {self.ok} failed {failed} "
                f"rps {self.sent / max(elapsed, 1e-6):.2f} p95 {percentile(self.latencies, 0.95) * 1000:.0f} ms",
                flush=True,
            )

    def summary(self) -> str:
        failed = sum(self.errors.values())
        lines = [
            f"requests: sent {self.sent}, ok {self.ok}, failed {failed} ({failed / max(self.sent, 1):.1%}), "
            f"{self.sent / max(self.load_seconds, 1e-6):.2f} rps",
            "latency ms: "
            + ", ".join(
                f"p{int(fraction * 100)} {percentile(self.latencies, fraction) * 1000:.0f}"
                for fraction in (0.5, 0.95, 0.99)
            ),
        ]
        if self.errors:
            lines.append("errors: " + ", ".join(f"{reason} x{count}" for reason, count in sorted(self.errors.items())))
        return "\n".join(lines)


async def get_token(client: httpx.AsyncClient, email: str, password: str) -> str:
    response = await client.post("/api/v1/auth/register", json={"email": email, "password": password, "full_name": "Иван Петров"})
    if response.status_code == 409:
        response = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    response.raise_for_status()
    return response.json()["access_token"]


async def send_one(client: httpx.AsyncClient, token: str, report: Report) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    body = {"template": random.choice(TEMPLATES), "format": random.choice(FORMATS)}
    started = time.monotonic()
    try:
        response = await client.post("/api/v1/resumes/generate", json=body, headers=headers)
    except httpx.HTTPError as exc:
        report.record_error(type(exc).__name__)
        return
    if response.status_code in (200, 201, 202):
        report.record_ok(time.monotonic() - started, response.json()["resume_id"])
    else:
        report.record_error(f"HTTP {response.status_code}")


async def run_load(client: httpx.AsyncClient, token: str, report: Report, *, rate: float, duration: float, concurrency: int) -> None:
    semaphore = asyncio.Semaphore(concurrency)
    tasks: set[asyncio.Task] = set()

    async def guarded() -> None:
        try:
            await send_one(client, token, report)
        finally:
            semaphore.release()

    end_at = time.monotonic() + duration
    next_start = time.monotonic()
    while time.monotonic() < end_at:
        await semaphore.acquire()
        task = asyncio.create_task(guarded())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        next_start += 1 / rate
        await asyncio.sleep(max(0.0, next_start - time.monotonic()))
    if tasks:
        await asyncio.wait(tasks)
    report.load_seconds = time.monotonic() - report.started_at


async def settle(client: httpx.AsyncClient, token: str, report: Report, *, timeout: float) -> dict[str, int]:
    """Poll the resume list until every requested resume is ready or failed."""
    wanted = set(report.resume_ids)
    headers = {"Authorization": f"Bearer {token}"}
    deadline = time.monotonic() + timeout
    while True:
        response = await client.get("/api/v1/resumes", headers=headers)
        response.raise_for_status()
        statuses: dict[str, int] = {}
        for item in response.json()["items"]:
            if item["resume_id"] in wanted:
                statuses[item["status"]] = statuses.get(item["status"], 0) + 1
        pending = len(wanted) - statuses.get("ready", 0) - statuses.get("failed", 0)
        if pending == 0 or time.monotonic() > deadline:
            statuses["pending"] = pending
            return statuses
        print(f"[settle] pending {pending}, {statuses}", flush=True)
        await asyncio.sleep(2)


async def main(args: argparse.Namespace) -> int:
    email = args.email or f"load-{uuid.uuid4().hex[:8]}@example.com"
    password = args.password or f"Load-{uuid.uuid4().hex}"
    report = Report()
    async with httpx.AsyncClient(base_url=args.base_url, timeout=httpx.Timeout(args.timeout)) as client:
        token = await get_token(client, email, password)
        profile = dict(PROFILE, email=email)
        response = await client.put("/api/v1/profile", json=profile, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        print(f"user {email}, rate {args.rate} rps for {args.duration}s, concurrency {args.concurrency}", flush=True)
        await run_load(client, token, report, rate=args.rate, duration=args.duration, concurrency=args.concurrency)
        report.progress(force=True)
        if not args.no_settle:
            statuses = await settle(client, token, report, timeout=args.settle_timeout)
            print("resumes: " + ", ".join(f"{status} {count}" for status, count in sorted(statuses.items())), flush=True)
    print(report.summary(), flush=True)
    return 1 if report.errors else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--base-url", default="https://team1.kubepractice.ru")
    parser.add_argument("--rate", type=float, default=5.0, help="requests per second")
    parser.add_argument("--duration", type=float, default=60.0, help="seconds")
    parser.add_argument("--concurrency", type=int, default=32, help="max requests in flight")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout, seconds")
    parser.add_argument("--settle-timeout", type=float, default=120.0, help="seconds to wait for resumes to become ready")
    parser.add_argument("--no-settle", action="store_true", help="do not wait for the resumes")
    parser.add_argument("--email", help="existing account; by default a throwaway user is registered")
    parser.add_argument("--password", help="password of the existing account")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
