"""DB-5: a final automatic audit of the security design, read from the database catalog (not from the migration text).
Real PostgreSQL (skipped without TEST_DATABASE_URL). If someone adds a table or a function later and forgets protection, this fails."""
import pytest


def test_every_table_except_the_migration_log_has_row_level_security_and_policies(dbconn):
    rows = dbconn.execute("""
        select c.relname, c.relrowsecurity, (select count(*) from pg_policies p where p.schemaname = current_schema() and p.tablename = c.relname)
        from pg_class c where c.relnamespace = current_schema()::regnamespace and c.relkind = 'r' order by 1""").fetchall()
    assert [r[0] for r in rows if not r[1]] == ["schema_migrations"]
    assert [r[0] for r in rows if r[1] and r[2] == 0] == []


def test_no_policy_is_open_to_everybody(dbconn):
    bad = dbconn.execute("""select tablename, policyname from pg_policies where schemaname = current_schema()
                            and (qual = 'true' or with_check = 'true')""").fetchall()
    assert bad == []


def test_every_policy_depends_on_the_verified_user(dbconn):
    """Each policy expression must call one of the user-based helpers (so none can be accidentally written without an identity)."""
    rows = dbconn.execute("""select tablename, policyname, coalesce(qual, '') || ' ' || coalesce(with_check, '') from pg_policies
                             where schemaname = current_schema()""").fetchall()
    assert len(rows) >= 60
    for table, name, expr in rows:
        assert "app_user_id" in expr or "app_my_orgs" in expr or "app_has_role" in expr, f"{table}.{name}: {expr}"


def test_every_security_definer_function_has_a_pinned_search_path_ending_in_pg_temp(dbconn):
    rows = dbconn.execute("""select p.proname, p.proconfig from pg_proc p where p.pronamespace = current_schema()::regnamespace and p.prosecdef order by 1""").fetchall()
    assert len(rows) >= 11
    for name, config in rows:
        paths = [c for c in (config or []) if c.startswith("search_path=")]
        assert paths, f"{name} has no pinned search_path"
        assert paths[0].rstrip().endswith("pg_temp"), f"{name}: {paths[0]}"


def test_functions_that_act_for_a_person_cannot_be_called_by_everybody(dbconn):
    names = ("create_organization", "accept_invitation", "list_teammates", "delete_organization", "delete_user_data")
    rows = dbconn.execute("""select p.proname, has_function_privilege('public', p.oid, 'execute') from pg_proc p
                             where p.pronamespace = current_schema()::regnamespace and p.proname = any(%s)""", (list(names),)).fetchall()
    assert len(rows) == len(names)
    assert [r[0] for r in rows if r[1]] == []                           # PUBLIC may not execute them; only the granted role may


def test_the_role_privileges_match_the_documented_matrix(app_db):
    o, app = app_db
    role = app.execute("select current_user").fetchone()[0]
    privs = {}
    for t in [r[0] for r in o.execute("select relname from pg_class where relnamespace = current_schema()::regnamespace and relkind = 'r'").fetchall()]:
        privs[t] = {p for p in ("select", "insert", "update", "delete", "truncate", "references", "trigger")
                    if o.execute("select has_table_privilege(%s, %s, %s)", (role, t, p)).fetchone()[0]}
    assert privs["schema_migrations"] == set()
    for t, p in privs.items():
        assert not p & {"truncate", "references", "trigger"}, t
    history = ("proposal_versions", "proposal_line_items", "proposal_sources", "proposal_approvals", "generation_runs", "usage_events", "audit_logs")
    for t in history:
        assert privs[t] == {"select", "insert"}, t
    assert privs["knowledge_base_versions"] == {"select"}
    assert privs["organizations"] == {"select"} and privs["profiles"] == {"select", "insert"}      # only named columns are updatable
    for t in ("documents", "document_versions", "chunks", "clients", "client_briefs", "services", "pricing_items", "proposals",
              "organization_memberships", "invitations", "ingestion_jobs"):
        assert privs[t] == {"select", "insert", "update", "delete"}, t


def test_the_role_owns_nothing_and_is_a_member_of_nothing(app_db):
    o, app = app_db
    role = app.execute("select current_user").fetchone()[0]
    assert o.execute("select count(*) from pg_class c join pg_roles r on r.oid = c.relowner where r.rolname = %s", (role,)).fetchone()[0] == 0
    assert o.execute("select count(*) from pg_auth_members m join pg_roles r on r.oid = m.member where r.rolname = %s", (role,)).fetchone()[0] == 0
    assert o.execute("select rolsuper or rolcreaterole or rolcreatedb or rolbypassrls or rolreplication from pg_roles where rolname = %s", (role,)).fetchone()[0] is False


def test_updatable_columns_for_people_are_exactly_the_documented_ones(app_db):
    o, app = app_db
    role = app.execute("select current_user").fetchone()[0]
    cols = {(t, c) for t, c in o.execute("""select table_name, column_name from information_schema.columns where table_schema = current_schema()
                                            and table_name in ('profiles', 'organizations')""").fetchall()
            if o.execute("select has_column_privilege(%s, %s, %s, 'update')", (role, t, c)).fetchone()[0]}
    assert cols == {("profiles", "display_name"), ("organizations", "name"), ("organizations", "settings")}
