"""A tiny migration runner: apply each migrations/NNN_*.sql file once, in order.

Applied versions are recorded in the schema_migrations table, so running it again does nothing.
"""
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def apply_migrations(conn: psycopg.Connection) -> list[str]:
    """Apply pending migrations. Returns the names applied this time (empty if up to date)."""
    conn.execute(
        "create table if not exists schema_migrations ("
        " version text primary key, applied_at timestamptz not null default now())"
    )
    done = {row[0] for row in conn.execute("select version from schema_migrations")}
    applied = []
    for path in migration_files():
        if path.name in done:
            continue
        with conn.transaction():  # all of one migration, or none of it
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations (version) values (%s)", (path.name,))
        applied.append(path.name)
    return applied
