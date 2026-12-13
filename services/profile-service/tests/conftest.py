"""Shared fixtures for profile-service tests."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app.repository import InMemoryProfileRepository, PostgresProfileRepository  # noqa: E402

TEST_SCHEMA = "profile_test"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


def _drop_test_schema() -> None:
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(TEST_SCHEMA)))


@pytest.fixture(params=["memory", "postgres"])
def repo(request):
    """Run storage scenarios against both backends.

    The PostgreSQL variant needs TEST_DATABASE_URL and is skipped otherwise.
    """
    if request.param == "memory":
        yield InMemoryProfileRepository()
        return

    if not TEST_DATABASE_URL:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests")
    _drop_test_schema()
    repository = PostgresProfileRepository(conninfo=TEST_DATABASE_URL, schema=TEST_SCHEMA)
    yield repository
    repository.close()
    _drop_test_schema()
