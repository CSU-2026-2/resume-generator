"""Profile, resume and outbox persistence with PostgreSQL and in-memory implementations."""
from __future__ import annotations

import threading
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable, Iterator

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import Settings, build_postgres_conninfo, validate_schema_name
from app.schemas import ProfileForm, ResumeStatus

RESUME_COLUMNS = "resume_id, user_id, status, template, format, content, error, created_at, updated_at"
OUTBOX_COLUMNS = "event_id, resume_id, topic, message_key, payload, created_at, published_at"

# Lifecycle from the contract: queued -> processing -> ready | failed.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"processing", "ready", "failed"}),
    "processing": frozenset({"ready", "failed"}),
    "ready": frozenset(),
    "failed": frozenset(),
}


class DatabaseUnavailableError(Exception):
    """Raised when the database cannot be reached."""


@dataclass(frozen=True)
class StoredProfile:
    """Questionnaire stored for one user."""

    user_id: str
    form: ProfileForm
    updated_at: datetime


@dataclass(frozen=True)
class StoredResume:
    """Resume job stored for one user."""

    resume_id: str
    user_id: str
    status: ResumeStatus
    template: str
    format: str
    content: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class OutboxEvent:
    """Event stored in the same transaction as the data change that caused it."""

    event_id: str
    resume_id: str
    topic: str
    key: str
    payload: dict
    created_at: datetime
    published_at: datetime | None = None


@dataclass(frozen=True)
class ResumeUpdate:
    """Outcome of a status update: the record as it is now and whether the call changed it."""

    resume: StoredResume
    changed: bool


class ProfileRepository(ABC):
    """Storage interface for user profiles, resume jobs and the outbox."""

    @abstractmethod
    def init_schema(self) -> None:
        """Create schema and tables if they do not exist."""

    @abstractmethod
    def ping(self) -> bool:
        """Return True if the backing store is reachable."""

    @abstractmethod
    def get_profile(self, user_id: str) -> StoredProfile | None:
        """Return the stored profile of a user, or None."""

    @abstractmethod
    def save_profile(self, user_id: str, form: ProfileForm) -> StoredProfile:
        """Create or replace the profile of a user."""

    @abstractmethod
    def create_resume_request(
        self,
        user_id: str,
        *,
        resume_id: str,
        template: str,
        fmt: str,
        created_at: datetime,
        event: OutboxEvent,
    ) -> StoredResume:
        """Register a new resume job in status `queued` together with its outgoing event."""

    @abstractmethod
    def get_resume(self, user_id: str, resume_id: str) -> StoredResume | None:
        """Return one resume if it belongs to the user, or None."""

    @abstractmethod
    def list_resumes(self, user_id: str) -> list[StoredResume]:
        """Return the resumes of a user, newest first."""

    @abstractmethod
    def update_resume_status(
        self,
        resume_id: str,
        *,
        status: ResumeStatus,
        content: str | None = None,
        error: str | None = None,
    ) -> ResumeUpdate | None:
        """Move a resume to the next lifecycle status.

        A status that is not reachable from the current one, including any change of
        a finished resume, leaves the record untouched and reports `changed` as False.
        Returns None when the resume is unknown.
        """

    @abstractmethod
    def process_outbox(self, publish: Callable[[OutboxEvent], None], *, limit: int = 50) -> int:
        """Hand unpublished events to `publish`, oldest first, one at a time.

        An event is marked published only after `publish` returns for it. When `publish`
        raises, the call stops with that exception and the event stays unpublished.
        Returns the number of events published.
        """

    @abstractmethod
    def pending_events(self) -> int:
        """Return the number of unpublished outbox events."""

    @abstractmethod
    def close(self) -> None:
        """Release any held resources."""


class InMemoryProfileRepository(ProfileRepository):
    """Thread-safe in-memory repository for unit and integration tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._profiles: dict[str, StoredProfile] = {}
        self._resumes: dict[str, StoredResume] = {}
        self._outbox: dict[str, OutboxEvent] = {}
        self.healthy = True

    def _check(self) -> None:
        if not self.healthy:
            raise DatabaseUnavailableError("In-memory store marked unhealthy")

    def init_schema(self) -> None:
        self._check()

    def ping(self) -> bool:
        return self.healthy

    def get_profile(self, user_id: str) -> StoredProfile | None:
        self._check()
        with self._lock:
            return self._profiles.get(user_id)

    def save_profile(self, user_id: str, form: ProfileForm) -> StoredProfile:
        self._check()
        record = StoredProfile(
            user_id=user_id,
            form=form,
            updated_at=datetime.now(timezone.utc),
        )
        with self._lock:
            self._profiles[user_id] = record
        return record

    def create_resume_request(
        self,
        user_id: str,
        *,
        resume_id: str,
        template: str,
        fmt: str,
        created_at: datetime,
        event: OutboxEvent,
    ) -> StoredResume:
        self._check()
        record = StoredResume(
            resume_id=resume_id,
            user_id=user_id,
            status="queued",
            template=template,
            format=fmt,
            content=None,
            error=None,
            created_at=created_at,
            updated_at=created_at,
        )
        with self._lock:
            self._resumes[resume_id] = record
            self._outbox[event.event_id] = replace(event, resume_id=resume_id, published_at=None)
        return record

    def get_resume(self, user_id: str, resume_id: str) -> StoredResume | None:
        self._check()
        with self._lock:
            record = self._resumes.get(resume_id)
        return record if record is not None and record.user_id == user_id else None

    def list_resumes(self, user_id: str) -> list[StoredResume]:
        self._check()
        with self._lock:
            records = [record for record in self._resumes.values() if record.user_id == user_id]
        return sorted(records, key=lambda record: (record.created_at, record.resume_id), reverse=True)

    def update_resume_status(
        self,
        resume_id: str,
        *,
        status: ResumeStatus,
        content: str | None = None,
        error: str | None = None,
    ) -> StoredResume | None:
        self._check()
        with self._lock:
            current = self._resumes.get(resume_id)
            if current is None:
                return None
            if status == current.status or status not in ALLOWED_TRANSITIONS[current.status]:
                return ResumeUpdate(current, changed=False)
            updated = replace(
                current,
                status=status,
                content=content,
                error=error,
                updated_at=datetime.now(timezone.utc),
            )
            self._resumes[resume_id] = updated
            return ResumeUpdate(updated, changed=True)

    def process_outbox(self, publish: Callable[[OutboxEvent], None], *, limit: int = 50) -> int:
        self._check()
        processed = 0
        while processed < limit:
            with self._lock:
                pending = [event for event in self._outbox.values() if event.published_at is None]
                if not pending:
                    break
                event = min(pending, key=lambda item: (item.created_at, item.event_id))
            publish(event)
            with self._lock:
                self._outbox[event.event_id] = replace(event, published_at=datetime.now(timezone.utc))
            processed += 1
        return processed

    def pending_events(self) -> int:
        self._check()
        with self._lock:
            return sum(1 for event in self._outbox.values() if event.published_at is None)

    def close(self) -> None:
        return None


class PostgresProfileRepository(ProfileRepository):
    """PostgreSQL-backed repository isolated to a dedicated schema."""

    def __init__(self, conninfo: str, schema: str = "profile") -> None:
        self._schema = validate_schema_name(schema)
        self._pool = ConnectionPool(
            conninfo=conninfo,
            min_size=1,
            max_size=5,
            open=False,
            timeout=3.0,
        )
        self._pool_lock = threading.Lock()
        self._pool_opened = False
        self._schema_initialized = False

    def _ensure_pool(self) -> None:
        if self._pool_opened:
            return
        with self._pool_lock:
            if not self._pool_opened:
                self._pool.open(wait=True, timeout=3.0)
                self._pool_opened = True

    @contextmanager
    def _session(self, operation: str, timeout: float = 3.0) -> Iterator[psycopg.Cursor]:
        try:
            self._ensure_pool()
            if not self._schema_initialized:
                self.init_schema()
            with self._pool.connection(timeout=timeout) as conn:
                with conn.cursor() as cur:
                    yield cur
                conn.commit()
        except DatabaseUnavailableError:
            raise
        except psycopg.Error as exc:
            raise DatabaseUnavailableError(f"Database error while {operation}") from exc

    def init_schema(self) -> None:
        try:
            self._ensure_pool()
            schema = sql.Identifier(self._schema)
            with self._pool.connection(timeout=3.0) as conn:
                with conn.cursor() as cur:
                    # Replicas start together and share one database: let one of them create the tables.
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"profile-service:{self._schema}",))
                    cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
                    cur.execute(
                        sql.SQL(
                            """
                            CREATE TABLE IF NOT EXISTS {}.profiles (
                                user_id UUID PRIMARY KEY,
                                data JSONB NOT NULL,
                                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                            )
                            """
                        ).format(schema)
                    )
                    cur.execute(
                        sql.SQL(
                            """
                            CREATE TABLE IF NOT EXISTS {}.resumes (
                                resume_id UUID PRIMARY KEY,
                                user_id UUID NOT NULL,
                                status VARCHAR(16) NOT NULL,
                                template VARCHAR(32) NOT NULL,
                                format VARCHAR(16) NOT NULL,
                                content TEXT,
                                error TEXT,
                                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                            )
                            """
                        ).format(schema)
                    )
                    cur.execute(
                        sql.SQL("CREATE INDEX IF NOT EXISTS resumes_by_user ON {} (user_id, created_at DESC)").format(
                            sql.Identifier(self._schema, "resumes")
                        )
                    )
                    cur.execute(
                        sql.SQL(
                            """
                            CREATE TABLE IF NOT EXISTS {}.outbox (
                                event_id UUID PRIMARY KEY,
                                resume_id UUID NOT NULL,
                                topic VARCHAR(128) NOT NULL,
                                message_key VARCHAR(64) NOT NULL,
                                payload JSONB NOT NULL,
                                created_at TIMESTAMPTZ NOT NULL,
                                published_at TIMESTAMPTZ
                            )
                            """
                        ).format(schema)
                    )
                    cur.execute(
                        sql.SQL(
                            "CREATE INDEX IF NOT EXISTS outbox_unpublished ON {} (created_at, event_id) WHERE published_at IS NULL"
                        ).format(sql.Identifier(self._schema, "outbox"))
                    )
                conn.commit()
            self._schema_initialized = True
        except Exception as exc:
            raise DatabaseUnavailableError("Failed to initialize profile schema") from exc

    def ping(self) -> bool:
        try:
            if not self._schema_initialized:
                self.init_schema()
            with self._pool.connection(timeout=2.0) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            return True
        except Exception:
            return False

    def get_profile(self, user_id: str) -> StoredProfile | None:
        key = _as_uuid(user_id)
        if key is None:
            return None
        with self._session("fetching profile") as cur:
            cur.execute(
                sql.SQL("SELECT data, updated_at FROM {} WHERE user_id = %s").format(
                    sql.Identifier(self._schema, "profiles")
                ),
                (key,),
            )
            row = cur.fetchone()
        return _row_to_profile(user_id, row) if row else None

    def save_profile(self, user_id: str, form: ProfileForm) -> StoredProfile:
        key = uuid.UUID(user_id)
        payload = Jsonb(form.model_dump(mode="json"))
        with self._session("saving profile") as cur:
            cur.execute(
                sql.SQL(
                    """
                    INSERT INTO {} (user_id, data, updated_at)
                    VALUES (%s, %s, NOW())
                    ON CONFLICT (user_id) DO UPDATE
                    SET data = EXCLUDED.data, updated_at = NOW()
                    RETURNING data, updated_at
                    """
                ).format(sql.Identifier(self._schema, "profiles")),
                (key, payload),
            )
            row = cur.fetchone()
        return _row_to_profile(user_id, row)

    def create_resume_request(
        self,
        user_id: str,
        *,
        resume_id: str,
        template: str,
        fmt: str,
        created_at: datetime,
        event: OutboxEvent,
    ) -> StoredResume:
        owner, key = uuid.UUID(user_id), uuid.UUID(resume_id)
        with self._session("creating resume request") as cur:
            cur.execute(
                sql.SQL(
                    """
                    INSERT INTO {} (resume_id, user_id, status, template, format, created_at, updated_at)
                    VALUES (%s, %s, 'queued', %s, %s, %s, %s)
                    RETURNING {}
                    """
                ).format(sql.Identifier(self._schema, "resumes"), sql.SQL(RESUME_COLUMNS)),
                (key, owner, template, fmt, created_at, created_at),
            )
            row = cur.fetchone()
            cur.execute(
                sql.SQL(
                    """
                    INSERT INTO {} (event_id, resume_id, topic, message_key, payload, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """
                ).format(sql.Identifier(self._schema, "outbox")),
                (uuid.UUID(event.event_id), key, event.topic, event.key, Jsonb(event.payload), event.created_at),
            )
        return _row_to_resume(row)

    def get_resume(self, user_id: str, resume_id: str) -> StoredResume | None:
        owner, key = _as_uuid(user_id), _as_uuid(resume_id)
        if owner is None or key is None:
            return None
        with self._session("fetching resume") as cur:
            cur.execute(
                sql.SQL("SELECT {} FROM {} WHERE resume_id = %s AND user_id = %s").format(
                    sql.SQL(RESUME_COLUMNS), sql.Identifier(self._schema, "resumes")
                ),
                (key, owner),
            )
            row = cur.fetchone()
        return _row_to_resume(row) if row else None

    def list_resumes(self, user_id: str) -> list[StoredResume]:
        owner = _as_uuid(user_id)
        if owner is None:
            return []
        with self._session("listing resumes") as cur:
            cur.execute(
                sql.SQL("SELECT {} FROM {} WHERE user_id = %s ORDER BY created_at DESC, resume_id").format(
                    sql.SQL(RESUME_COLUMNS), sql.Identifier(self._schema, "resumes")
                ),
                (owner,),
            )
            rows = cur.fetchall()
        return [_row_to_resume(row) for row in rows]

    def update_resume_status(
        self,
        resume_id: str,
        *,
        status: ResumeStatus,
        content: str | None = None,
        error: str | None = None,
    ) -> ResumeUpdate | None:
        key = _as_uuid(resume_id)
        if key is None:
            return None
        table = sql.Identifier(self._schema, "resumes")
        sources = sorted(source for source, targets in ALLOWED_TRANSITIONS.items() if status in targets)
        with self._session("updating resume status") as cur:
            cur.execute(
                sql.SQL(
                    """
                    UPDATE {}
                    SET status = %s, content = %s, error = %s, updated_at = NOW()
                    WHERE resume_id = %s AND status = ANY(%s)
                    RETURNING {}
                    """
                ).format(table, sql.SQL(RESUME_COLUMNS)),
                (status, content, error, key, sources),
            )
            row = cur.fetchone()
            changed = row is not None
            if row is None:
                cur.execute(sql.SQL("SELECT {} FROM {} WHERE resume_id = %s").format(sql.SQL(RESUME_COLUMNS), table), (key,))
                row = cur.fetchone()
        if row is None:
            return None
        return ResumeUpdate(_row_to_resume(row), changed=changed)

    def process_outbox(self, publish: Callable[[OutboxEvent], None], *, limit: int = 50) -> int:
        table = sql.Identifier(self._schema, "outbox")
        processed = 0
        for _ in range(limit):
            # One transaction per event: the row lock stops other relay replicas from sending it too,
            # and a failure after publishing leaves exactly that event to be sent again.
            with self._session("processing outbox event") as cur:
                cur.execute(
                    sql.SQL(
                        "SELECT {} FROM {} WHERE published_at IS NULL ORDER BY created_at, event_id LIMIT 1 FOR UPDATE SKIP LOCKED"
                    ).format(sql.SQL(OUTBOX_COLUMNS), table)
                )
                row = cur.fetchone()
                if row is None:
                    break
                event = _row_to_outbox_event(row)
                publish(event)
                cur.execute(sql.SQL("UPDATE {} SET published_at = NOW() WHERE event_id = %s").format(table), (uuid.UUID(event.event_id),))
            processed += 1
        return processed

    def pending_events(self) -> int:
        with self._session("counting outbox events") as cur:
            cur.execute(sql.SQL("SELECT COUNT(*) FROM {} WHERE published_at IS NULL").format(sql.Identifier(self._schema, "outbox")))
            row = cur.fetchone()
        return row[0]

    def close(self) -> None:
        with self._pool_lock:
            if self._pool_opened:
                self._pool.close()
                self._pool_opened = False


def build_repository(settings: Settings) -> ProfileRepository:
    """Build storage from settings: in-memory for tests and local runs, PostgreSQL otherwise."""
    if settings.storage_backend == "memory":
        return InMemoryProfileRepository()
    return PostgresProfileRepository(conninfo=build_postgres_conninfo(settings), schema=settings.db_schema)


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None


def _row_to_profile(user_id: str, row: tuple) -> StoredProfile:
    return StoredProfile(
        user_id=user_id,
        form=ProfileForm.model_validate(row[0]),
        updated_at=row[1],
    )


def _row_to_resume(row: tuple) -> StoredResume:
    return StoredResume(
        resume_id=str(row[0]),
        user_id=str(row[1]),
        status=row[2],
        template=row[3],
        format=row[4],
        content=row[5],
        error=row[6],
        created_at=row[7],
        updated_at=row[8],
    )


def _row_to_outbox_event(row: tuple) -> OutboxEvent:
    return OutboxEvent(
        event_id=str(row[0]),
        resume_id=str(row[1]),
        topic=row[2],
        key=row[3],
        payload=row[4],
        created_at=row[5],
        published_at=row[6],
    )
