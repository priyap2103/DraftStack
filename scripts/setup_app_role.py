r"""Create (or repair) the restricted application role, give it its privileges, and test that it can log in.
Run from the project root, venv active:

    python scripts\setup_app_role.py

Why a script and not the SQL Editor: copying a password through the clipboard and a browser is easy to get wrong, and a wrong
password only shows up later as "password authentication failed". This script reads the password from APP_DATABASE_URL in
backend\.env, so the database and .env are guaranteed to hold the SAME password.

What it does, in order (each step is safe to repeat):
  1. connects as the owner (DATABASE_URL)
  2. creates the role named in APP_DATABASE_URL if it does not exist (login, no superuser, no BYPASSRLS, owns nothing)
  3. sets its password to the one in APP_DATABASE_URL
  4. applies backend\sql\grant_app_role.sql (only GRANTs)
  5. checks the role from the owner side, then tries a real login as the role (APP_DATABASE_URL)
It never prints a password or a connection string. It changes no table, no row and no data.
"""
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from psycopg import sql  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database.connection import DatabaseConfigError, DatabaseConnectionError, connect, connect_app  # noqa: E402
from app.database.roles import grant_script  # noqa: E402


def main() -> int:
    s = get_settings()
    if s.database_url is None or s.app_database_url is None:
        print("FAIL: DATABASE_URL and APP_DATABASE_URL must both be set in backend\\.env")
        return 1
    parts = urlsplit(s.app_database_url.get_secret_value())
    if not parts.username or not parts.password:
        print("FAIL: APP_DATABASE_URL needs a user name and a password (postgresql://USER:PASSWORD@HOST:PORT/DB)")
        return 1
    # On Supabase's pooler the user is "role.PROJECTREF"; the database role is the part before the dot.
    role = unquote(parts.username).split(".")[0]
    password = unquote(parts.password)
    if role == "postgres":
        print("FAIL: APP_DATABASE_URL uses the owner user (postgres). It must use the restricted role, for example draftstack_app.PROJECTREF")
        return 1
    try:
        script = grant_script(role)
    except ValueError as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"Role to set up: {role}  (password length {len(password)}, not shown)")

    try:
        conn = connect()
    except (DatabaseConfigError, DatabaseConnectionError) as exc:
        print(f"FAIL (owner connection): {exc}")
        return 1
    with conn:
        if conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
            print("1. role exists already")
        else:
            conn.execute(sql.SQL("create role {} login nosuperuser nocreatedb nocreaterole noreplication nobypassrls inherit")
                         .format(sql.Identifier(role)))
            print("1. role created")
        # Only the password. On Supabase the owner (postgres) is not a true superuser, and Postgres refuses ALTER ROLE statements that
        # even mention SUPERUSER / BYPASSRLS. The role was created without those attributes; step 4 below checks that they are still off.
        conn.execute(sql.SQL("alter role {} with password {}").format(sql.Identifier(role), sql.Literal(password)))
        print("2. password set to the one in APP_DATABASE_URL")
        conn.execute(script)
        print("3. grants applied")
        row = conn.execute("select rolcanlogin, rolsuper, rolbypassrls, rolpassword is not null from pg_roles where rolname = %s",
                           (role,)).fetchone()
        can_read = conn.execute("select has_table_privilege(%s, 'documents', 'select')", (role,)).fetchone()[0]
        can_delete_audit = conn.execute("select has_table_privilege(%s, 'audit_logs', 'delete')", (role,)).fetchone()[0]
        print(f"4. owner-side check: can_login={row[0]} superuser={row[1]} bypass_rls={row[2]} has_password={row[3]} "
              f"can_read_documents={can_read} can_delete_audit_logs={can_delete_audit}")
        if row[1] or row[2] or not row[0] or not can_read or can_delete_audit:
            print("FAIL: the role does not look right (expected can_login=True, superuser=False, bypass_rls=False, can_read_documents=True, can_delete_audit_logs=False)")
            return 1

    print("5. trying a real login as the role ...")
    try:
        with connect_app() as app:
            who = app.execute("select current_user, session_user").fetchone()
            visible = app.execute("select count(*) from documents").fetchone()[0]
    except DatabaseConnectionError as exc:
        print(f"FAIL: {exc}")
        print("   The role and password are now set in the database. If this says 'password authentication failed', the connection pooler may still\n"
              "   hold the old password for a few minutes. Wait 3 to 5 minutes and run this script again. If it persists, tell me the exact line above.")
        return 2
    print(f"   logged in as {who}")
    print(f"   rows of documents visible with no user identified: {visible}  (must be 0: the database shows nothing until a user is named)")
    print("PASS" if who[0] == role and visible == 0 else "FAIL: unexpected result")
    return 0 if who[0] == role and visible == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
