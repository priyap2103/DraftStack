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


def connect_app() -> psycopg.Connection:
    """Open a connection as the RESTRICTED application role (APP_DATABASE_URL). The running application must use this, never the owner
    connection from connect(): the owner skips row-level security."""
    secret = get_settings().app_database_url
    if secret is None:
        raise DatabaseConfigError("APP_DATABASE_URL is not set. Create the app role first (backend\\sql\\create_app_role.sql) and add it to backend\\.env.")
    return connect(secret.get_secret_value())
