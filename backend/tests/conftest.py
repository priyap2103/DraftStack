"""Shared database fixtures for the DB-phase tests (test_db_*.py).

Both fixtures work inside a throw-away schema that is dropped at the end, on the database named by TEST_DATABASE_URL
(never DATABASE_URL, which is your real Supabase project). Without TEST_DATABASE_URL the tests that use them are skipped.
"""
import os
import uuid

import pytest
from psycopg import sql

from app.database.connection import connect
from app.database.migrate import apply_migrations

TEST_URL = os.environ.get("TEST_DATABASE_URL")


def _fresh_schema(migrate: bool):
    if not TEST_URL:
        pytest.skip("set TEST_DATABASE_URL to run database tests")
    c = connect(TEST_URL)
    schema = f"draftstack_test_{uuid.uuid4().hex[:10]}"
    c.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))
    c.execute(sql.SQL("set search_path to {}, public, extensions").format(sql.Identifier(schema)))
    if migrate:
        apply_migrations(c)
    return c, schema


@pytest.fixture
def dbconn():
    """A connection to a fresh schema with EVERY migration applied."""
    c, schema = _fresh_schema(migrate=True)
    yield c
    c.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(schema)))
    c.close()


@pytest.fixture
def emptyconn():
    """A connection to a fresh schema with NO migrations applied (the test chooses how far to go)."""
    c, schema = _fresh_schema(migrate=False)
    yield c
    c.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(schema)))
    c.close()
