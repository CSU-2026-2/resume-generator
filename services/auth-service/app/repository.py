"""User persistence abstraction with PostgreSQL and in-memory implementations."""
from __future__ import annotations

import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone

import psycopg
from psycopg import sql
from psycopg.errors import UniqueViolation
from psycopg_pool import ConnectionPool

from app.config import validate_schema_name


class UserAlreadyExistsError(Exception):
    """Raised when registering an email that already exists."""


class DatabaseUnavailableError(Exception):
    """Raised when the database cannot be reached."""


@dataclass(frozen=True)
class UserRecord:
    """Stored user entity."""

    id: str
    email: str
    full_name: str
    password_hash: str
    role: str
    created_at: datetime


class UserRepository(ABC):
    """Abstract storage interface for users."""

    @abstractmethod
    def init_schema(self) -> None:
        """Create schema and tables if they do not exist."""

    @abstractmethod
    def ping(self) -> bool:
        """Return True if the backing store is reachable."""

    @abstractmethod
    def create_user(
        self,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        role: str = "user",
    ) -> UserRecord:
        """Persist a new user and return the created record."""

    @abstractmethod
    def get_by_email(self, email: str) -> UserRecord | None:
        """Look up a user by email."""

    @abstractmethod
    def get_by_id(self, user_id: str) -> UserRecord | None:
        """Look up a user by UUID string."""

    @abstractmethod
    def close(self) -> None:
        """Release any held resources."""


class InMemoryUserRepository(UserRepository):
    """Thread-safe in-memory repository for unit and integration tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_id: dict[str, UserRecord] = {}
        self._id_by_email: dict[str, str] = {}
        self.healthy = True

    def init_schema(self) -> None:
        if not self.healthy:
            raise DatabaseUnavailableError("In-memory store marked unhealthy")

    def ping(self) -> bool:
        return self.healthy

    def create_user(
        self,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        role: str = "user",
    ) -> UserRecord:
        if not self.healthy:
            raise DatabaseUnavailableError("In-memory store marked unhealthy")
        normalized_email = email.strip().lower()
        with self._lock:
            if normalized_email in self._id_by_email:
                raise UserAlreadyExistsError(normalized_email)
            record = UserRecord(
                id=str(uuid.uuid4()),
                email=normalized_email,
                full_name=full_name,
                password_hash=password_hash,
                role=role,
                created_at=datetime.now(timezone.utc),
            )
            self._by_id[record.id] = record
            self._id_by_email[normalized_email] = record.id
            return record

    def get_by_email(self, email: str) -> UserRecord | None:
        if not self.healthy:
            raise DatabaseUnavailableError("In-memory store marked unhealthy")
        normalized_email = email.strip().lower()
        with self._lock:
            user_id = self._id_by_email.get(normalized_email)
            return self._by_id.get(user_id) if user_id else None

    def get_by_id(self, user_id: str) -> UserRecord | None:
        if not self.healthy:
            raise DatabaseUnavailableError("In-memory store marked unhealthy")
        with self._lock:
            return self._by_id.get(user_id)

    def close(self) -> None:
        return None


class PostgresUserRepository(UserRepository):
    """PostgreSQL-backed user repository isolated to a dedicated schema."""

    def __init__(self, conninfo: str, schema: str = "auth") -> None:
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

    def init_schema(self) -> None:
        try:
            self._ensure_pool()
            schema_ident = sql.Identifier(self._schema)
            table_ident = sql.Identifier(self._schema, "users")
            with self._pool.connection(timeout=3.0) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema_ident))
                    cur.execute(
                        sql.SQL(
                            """
                            CREATE TABLE IF NOT EXISTS {} (
                                id UUID PRIMARY KEY,
                                email VARCHAR(255) UNIQUE NOT NULL,
                                full_name VARCHAR(120) NOT NULL,
                                password_hash TEXT NOT NULL,
                                role VARCHAR(32) NOT NULL DEFAULT 'user',
                                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                            )
                            """
                        ).format(table_ident)
                    )
                conn.commit()
            self._schema_initialized = True
        except Exception as exc:
            raise DatabaseUnavailableError("Failed to initialize auth schema") from exc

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

    def create_user(
        self,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        role: str = "user",
    ) -> UserRecord:
        normalized_email = email.strip().lower()
        user_id = uuid.uuid4()
        table_ident = sql.Identifier(self._schema, "users")
        try:
            self._ensure_pool()
            if not self._schema_initialized:
                self.init_schema()
            with self._pool.connection(timeout=3.0) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {} (id, email, full_name, password_hash, role)
                            VALUES (%s, %s, %s, %s, %s)
                            RETURNING id, email, full_name, password_hash, role, created_at
                            """
                        ).format(table_ident),
                        (user_id, normalized_email, full_name, password_hash, role),
                    )
                    row = cur.fetchone()
                conn.commit()
        except UniqueViolation as exc:
            raise UserAlreadyExistsError(normalized_email) from exc
        except DatabaseUnavailableError:
            raise
        except psycopg.Error as exc:
            raise DatabaseUnavailableError("Database error while creating user") from exc

        return _row_to_user(row)

    def get_by_email(self, email: str) -> UserRecord | None:
        normalized_email = email.strip().lower()
        table_ident = sql.Identifier(self._schema, "users")
        try:
            self._ensure_pool()
            if not self._schema_initialized:
                self.init_schema()
            with self._pool.connection(timeout=3.0) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            """
                            SELECT id, email, full_name, password_hash, role, created_at
                            FROM {}
                            WHERE email = %s
                            """
                        ).format(table_ident),
                        (normalized_email,),
                    )
                    row = cur.fetchone()
        except DatabaseUnavailableError:
            raise
        except psycopg.Error as exc:
            raise DatabaseUnavailableError("Database error while fetching user") from exc

        return _row_to_user(row) if row else None

    def get_by_id(self, user_id: str) -> UserRecord | None:
        try:
            parsed_id = uuid.UUID(user_id)
        except ValueError:
            return None

        table_ident = sql.Identifier(self._schema, "users")
        try:
            self._ensure_pool()
            if not self._schema_initialized:
                self.init_schema()
            with self._pool.connection(timeout=3.0) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            """
                            SELECT id, email, full_name, password_hash, role, created_at
                            FROM {}
                            WHERE id = %s
                            """
                        ).format(table_ident),
                        (parsed_id,),
                    )
                    row = cur.fetchone()
        except DatabaseUnavailableError:
            raise
        except psycopg.Error as exc:
            raise DatabaseUnavailableError("Database error while fetching user") from exc

        return _row_to_user(row) if row else None

    def close(self) -> None:
        with self._pool_lock:
            if self._pool_opened:
                self._pool.close()
                self._pool_opened = False


def _row_to_user(row: tuple) -> UserRecord:
    return UserRecord(
        id=str(row[0]),
        email=row[1],
        full_name=row[2],
        password_hash=row[3],
        role=row[4],
        created_at=row[5],
    )
