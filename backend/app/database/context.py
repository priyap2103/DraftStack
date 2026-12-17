"""Tell the database WHO is asking, for exactly one transaction.

Row-level security policies (phase DB-4) read the setting "app.user_id" to decide which rows a request may see.
Rules this file enforces:
  * The user id must be a UUID object that the backend took from a VERIFIED login. Never pass a value from a
    request body or header: this function cannot tell, so the caller must be careful.
  * The setting is transaction-local (set_config(..., true)): it disappears at COMMIT or ROLLBACK by itself,
    so a pooled connection can never carry one user's identity into the next request.
  * It must start its own transaction. Inside an already open transaction the setting would stay on after this
    block ended, so that case is refused instead of silently leaking.
"""
from contextlib import contextmanager
from typing import Iterator
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

SETTING = "app.user_id"


@contextmanager
def user_context(conn: psycopg.Connection, user_id: UUID) -> Iterator[psycopg.Connection]:
    if not isinstance(user_id, UUID):
        raise TypeError("user_id must be a UUID taken from a verified login.")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("user_context must start its own transaction; a transaction is already open on this connection.")
    with conn.transaction():
        conn.execute("select set_config(%s, %s, true)", (SETTING, str(user_id)))
        yield conn


def current_user_id(conn: psycopg.Connection) -> UUID | None:
    """The user id set for the current transaction, or None (nothing set, empty, or not a valid UUID)."""
    value = conn.execute("select current_setting(%s, true)", (SETTING,)).fetchone()[0]
    try:
        return UUID(value) if value else None
    except ValueError:
        return None
