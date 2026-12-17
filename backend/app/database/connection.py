"""Opening a database connection.

The connection string comes only from settings (.env). It is never printed or logged,
and error messages built here never include it.
"""
import psycopg

from app.config import get_settings


class DatabaseConfigError(Exception):
    """DATABASE_URL is missing."""


class DatabaseConnectionError(Exception):
    """The database could not be reached. The message is safe to print (no password)."""


def connect(database_url: str | None = None) -> psycopg.Connection:
    """Open a connection. autocommit is on, so we group writes with `with conn.transaction():`."""
    if database_url is None:
        secret = get_settings().database_url
        if secret is None:
            raise DatabaseConfigError("DATABASE_URL is not set. Add it to backend\\.env (see .env.example).")
        database_url = secret.get_secret_value()
    try:
        conn = psycopg.connect(database_url, autocommit=True, connect_timeout=15)
    except psycopg.OperationalError as exc:
        # libpq messages name the host and user but never the password. Show only the first line.
        reason = str(exc).strip().splitlines()[0] if str(exc).strip() else "unknown error"
        raise DatabaseConnectionError(f"Could not connect to the database: {reason}") from None
    # Supabase puts pgvector in the "extensions" schema. Make sure we can always find it.
    conn.execute("set search_path to public, extensions")
    return conn
