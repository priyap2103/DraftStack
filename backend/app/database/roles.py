"""Helpers for the restricted application role (see backend/sql/*.sql).

The SQL files are the single source of truth for what the role may do. Tests need to create a role with a different, random name (roles are
shared by a whole database server), so this module renders the grant script for a given role name.
"""
import re
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parents[2] / "sql"
DEFAULT_ROLE = "draftstack_app"
_SAFE_NAME = re.compile(r"^[a-z][a-z0-9_]{2,62}$")


def grant_script(role: str = DEFAULT_ROLE) -> str:
    """The text of sql/grant_app_role.sql with the role name replaced. The name is checked, so it cannot carry SQL."""
    if not _SAFE_NAME.match(role):
        raise ValueError("A role name must be lower-case letters, digits and underscores, starting with a letter.")
    return (SQL_DIR / "grant_app_role.sql").read_text(encoding="utf-8").replace(DEFAULT_ROLE, role)
