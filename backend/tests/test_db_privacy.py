"""DB-4: privacy deletion (delete_user_data, delete_organization), policy coverage and the audit trail. Real PostgreSQL, restricted role."""
import uuid

import pytest
from psycopg import errors

from app.database.context import user_context
from tests.test_db_rls import A, B, TENANT_TABLES, U, as_user, count, world  # noqa: F401  (world is a fixture)

ALL = TENANT_TABLES + ["organizations", "profiles", "documents"]
ALL = list(dict.fromkeys(ALL))


def snapshot(o, org):
    """Row counts of every table that has an organization_id, for one organization."""
    tables = [r[0] for r in o.execute(
        "select table_name from information_schema.columns where table_schema = current_schema() and column_name = 'organization_id'"
        " order by table_name").fetchall()]
    return {t: o.execute(f"select count(*) from {t} where organization_id = %s", (org,)).fetchone()[0] for t in tables}


def test_every_table_with_row_level_security_has_policies_except_none(world):
    o, app, _ = world
    rows = o.execute(
        "select c.relname from pg_class c where c.relnamespace = current_schema()::regnamespace and c.relkind = 'r' and c.relrowsecurity"
        " and not exists (select 1 from pg_policies p where p.schemaname = current_schema() and p.tablename = c.relname) order by 1").fetchall()
    assert rows == []                                                           # every protected table has at least one policy
    unprotected = o.execute(
        "select relname from pg_class where relnamespace = current_schema()::regnamespace and relkind = 'r' and not relrowsecurity order by 1").fetchall()
    assert unprotected == [("schema_migrations",)]                              # the only table without row-level security


def test_the_app_role_has_no_privilege_on_the_migration_table_or_on_history_updates(world):
    o, app, _ = world
    role = app.execute("select current_user").fetchone()[0]
    def can(priv, table):
        return o.execute("select has_table_privilege(%s, %s, %s)", (role, table, priv)).fetchone()[0]
    assert not can("select", "schema_migrations")
    for t in ("proposal_versions", "proposal_line_items", "proposal_sources", "proposal_approvals", "audit_logs", "usage_events", "generation_runs"):
        assert can("insert", t) and not can("update", t) and not can("delete", t) and not can("truncate", t), t


# ---- delete_organization ----------------------------------------------------------------------------------------
def test_only_an_owner_can_delete_an_organization(world):
    o, app, _ = world
    for who in ("admin_a", "manager_a", "member_a", "outsider", "owner_b"):
        with as_user(app, who):
            with pytest.raises(errors.InsufficientPrivilege, match="Only an owner"):
                with app.transaction():
                    app.execute("select delete_organization(%s)", (A,))
    assert o.execute("select count(*) from organizations where id = %s", (A,)).fetchone()[0] == 1


def test_deleting_an_organization_removes_all_its_data_and_changes_nothing_of_another(world):
    o, app, docs = world
    before_b = snapshot(o, B)
    pid = o.execute("select id from proposals where organization_id = %s", (A,)).fetchone()[0]
    for s in ("review", "approved"):                                           # an APPROVED proposal: history that is normally untouchable
        o.execute("update proposals set status = %s where id = %s", (s, pid))
    with as_user(app, "owner_a"):
        counts = app.execute("select delete_organization(%s)", (A,)).fetchone()[0]
    assert counts["documents"] == 1 and counts["proposals"] == 1 and counts["members"] == 6 and counts["chunks"] > 0
    after_a = snapshot(o, A)
    assert {t: n for t, n in after_a.items() if n and t != "audit_logs"} == {}      # nothing of A is left (audit rows are kept)
    assert snapshot(o, B) == before_b                                            # B is exactly as before
    assert o.execute("select count(*) from organizations where id = %s", (B,)).fetchone()[0] == 1
    assert o.execute("select count(*) from chunks where document_id = %s", (docs[A],)).fetchone()[0] == 0
    assert o.execute("select count(*) from profiles").fetchone()[0] == len(U)    # people are not deleted with an organization


def test_the_audit_trail_survives_organization_deletion_and_holds_no_content(world):
    o, app, _ = world
    with as_user(app, "owner_a"):
        app.execute("select delete_organization(%s)", (A,))
    rows = o.execute("select action, actor_user_id, entity_type, entity_id from audit_logs where organization_id = %s order by created_at, action", (A,)).fetchall()
    assert ("organization_deleted", U["owner_a"], "organization", A) in rows
    cols = [r[0] for r in o.execute("select column_name from information_schema.columns where table_schema = current_schema() and table_name = 'audit_logs'").fetchall()]
    assert sorted(cols) == ["action", "actor_user_id", "created_at", "entity_id", "entity_type", "id", "organization_id"]     # no text column for content


# ---- delete_user_data -------------------------------------------------------------------------------------------
def test_delete_user_data_needs_a_signed_in_person_with_a_profile(world):
    o, app, _ = world
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("select delete_user_data()")
    with as_user(app, uuid.uuid4()):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("select delete_user_data()")


def test_a_member_is_forgotten_but_what_the_organization_owns_stays(world):
    o, app, _ = world
    me = U["member_a"]
    vid = o.execute("select id from proposal_versions where organization_id = %s", (A,)).fetchone()[0]
    o.execute("update proposal_versions set created_by = created_by where false")
    # rows that point at this person
    o.execute("insert into usage_events (organization_id, user_id, kind, status) values (%s,%s,'upload','ok')", (A, me))
    o.execute("insert into generation_runs (organization_id, user_id, llm_provider, llm_model, status) values (%s,%s,'gemini','m','ok')", (A, me))
    o.execute("insert into audit_logs (organization_id, actor_user_id, action) values (%s,%s,'document_uploaded')", (A, me))
    o.execute("insert into proposal_approvals (proposal_version_id, organization_id, approved_by, decision) values (%s,%s,%s,'approved')", (vid, A, me))
    o.execute("update documents set created_by = %s", (me,))
    o.execute("update clients set created_by = %s where organization_id = %s", (me, A))
    o.execute("insert into invitations (organization_id, email, role, token_hash, expires_at) values (%s,'member_a@example.test','member',%s, now() + interval '1 day')", (B, "f" * 64))
    before = snapshot(o, A), snapshot(o, B)
    with as_user(app, "member_a"):
        counts = app.execute("select delete_user_data()").fetchone()[0]
    assert counts == {"organizations_deleted": 0, "memberships": 1, "invitations": 1}
    assert o.execute("select count(*) from profiles where id = %s", (me,)).fetchone()[0] == 0
    assert o.execute("select count(*) from organization_memberships where user_id = %s", (me,)).fetchone()[0] == 0
    assert o.execute("select count(*) from invitations where email = 'member_a@example.test'").fetchone()[0] == 0
    # what they touched stays, without their identity
    after_a, after_b = snapshot(o, A), snapshot(o, B)
    assert {**after_b, "invitations": 0} == {**before[1], "invitations": 0}          # nothing of B changed except the person's own invitation
    assert after_b["invitations"] == before[1]["invitations"] - 1
    assert {t: (after_a[t], before[0][t]) for t in after_a if t not in ("organization_memberships", "audit_logs", "invitations") and after_a[t] != before[0][t]} == {}
    assert after_a["organization_memberships"] == before[0]["organization_memberships"] - 1
    assert o.execute("select count(*) from usage_events where user_id = %s", (me,)).fetchone()[0] == 0
    assert o.execute("select count(*) from usage_events where user_id is null and organization_id = %s", (A,)).fetchone()[0] == 1
    assert o.execute("select approved_by from proposal_approvals where approved_by is null and organization_id = %s", (A,)).fetchone() == (None,)
    assert o.execute("select count(*) from documents where created_by is not null").fetchone()[0] == 0
    assert o.execute("select count(*) from audit_logs where actor_user_id = %s", (me,)).fetchone()[0] == 0     # forgotten, but the rows stay
    assert o.execute("select count(*) from audit_logs where action = 'document_uploaded' and organization_id = %s", (A,)).fetchone()[0] == 2
    assert o.execute("select action, entity_type, entity_id, actor_user_id from audit_logs where action = 'user_data_deleted'").fetchone() == ("user_data_deleted", "user", me, None)


def test_a_person_who_alone_owns_an_organization_with_others_must_hand_it_over_first(world):
    o, app, _ = world
    before = snapshot(o, A)
    with as_user(app, "owner_a"):
        with pytest.raises(errors.CheckViolation, match="Transfer ownership"):
            with app.transaction():
                app.execute("select delete_user_data()")
    assert snapshot(o, A) == before and o.execute("select count(*) from profiles where id = %s", (U["owner_a"],)).fetchone()[0] == 1
    # after handing ownership to the admin, the same call works and the organization lives on
    o.execute("update organization_memberships set role = 'owner' where user_id = %s", (U["admin_a"],))
    with as_user(app, "owner_a"):
        counts = app.execute("select delete_user_data()").fetchone()[0]
    assert counts["organizations_deleted"] == 0
    assert o.execute("select count(*) from organizations where id = %s", (A,)).fetchone()[0] == 1
    assert o.execute("select count(*) from documents where organization_id = %s", (A,)).fetchone()[0] == 1


def test_a_person_who_is_the_only_member_of_their_organization_takes_it_with_them(world):
    o, app, _ = world
    with as_user(app, "outsider"):
        org = app.execute("select create_organization('Solo Studio (fictional)', 'solo-studio')").fetchone()[0]
    o.execute("insert into clients (organization_id, name) values (%s,'Solo client')", (org,))
    before_a, before_b = snapshot(o, A), snapshot(o, B)
    with as_user(app, "outsider"):
        counts = app.execute("select delete_user_data()").fetchone()[0]
    assert counts["organizations_deleted"] == 1
    assert o.execute("select count(*) from organizations where id = %s", (org,)).fetchone()[0] == 0
    assert o.execute("select count(*) from clients where organization_id = %s", (org,)).fetchone()[0] == 0
    # nothing of A or B changed, except the invitation that was addressed to this very person
    assert {**snapshot(o, A), "invitations": 0} == {**before_a, "invitations": 0} and snapshot(o, B) == before_b
    assert snapshot(o, A)["invitations"] == before_a["invitations"] - 1


def test_a_failed_deletion_leaves_everything_as_it_was(world):
    """Both functions are one transaction: a refusal in the middle must not leave a half-deleted person."""
    o, app, _ = world
    with as_user(app, "owner_a"):
        with pytest.raises(errors.CheckViolation):
            with app.transaction():
                app.execute("delete from invitations")            # some work before the failing call, inside the same transaction
                app.execute("select delete_user_data()")
    assert o.execute("select count(*) from invitations").fetchone()[0] == 1
    assert o.execute("select count(*) from profiles").fetchone()[0] == len(U)


def test_nothing_in_the_app_role_can_run_the_privileged_deletes_directly(world):
    """The identity trick that lets the deletion functions remove history must not be usable from a plain login."""
    o, app, _ = world
    with as_user(app, "owner_a"):
        for statement in ("delete from proposal_versions", "delete from proposal_line_items", "delete from audit_logs",
                          "update audit_logs set actor_user_id = null"):
            with pytest.raises(errors.InsufficientPrivilege):
                with app.transaction():
                    app.execute(statement)
        with pytest.raises(errors.InsufficientPrivilege):           # nor may the helper functions be replaced or created
            with app.transaction():
                app.execute("create function delete_everything() returns void language sql as 'select 1'")
