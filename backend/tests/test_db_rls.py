"""DB-4: row-level security, tested the way it really runs: through a REAL LOGIN as the restricted role (no BYPASSRLS, not the owner).
Skipped without TEST_DATABASE_URL, or when that database user may not create roles. Every test tries to break isolation."""
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from psycopg import errors

from app.database import repository
from app.database.context import user_context
from app.services.knowledge_base import add_document
from tests.fakes import HashEmbedder

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
EMB = HashEmbedder()
U = {n: uuid.UUID(int=i) for i, n in enumerate(
    ["owner_a", "admin_a", "manager_a", "member_a", "owner_b", "member_b", "outsider", "removed_a", "invited_a"], start=1)}
A, B = uuid.UUID(int=0xAAA), uuid.UUID(int=0xBBB)
TENANT_TABLES = ["documents", "document_versions", "chunks", "ingestion_jobs", "knowledge_base_versions", "clients", "client_briefs",
                 "services", "pricing_items", "proposals", "proposal_versions", "proposal_line_items", "proposal_sources",
                 "proposal_approvals", "generation_runs", "usage_events", "audit_logs", "organization_memberships", "invitations"]
SECRET = "a-secret-invitation-token"


def sha(t):
    return hashlib.sha256(t.encode()).hexdigest()


@pytest.fixture
def world(app_db):
    """Two organizations with data in every table, built with the OWNER connection; the test then acts as the restricted role."""
    o, app = app_db
    for n, u in U.items():
        o.execute("insert into profiles (id, email, display_name) values (%s,%s,%s)", (u, f"{n}@example.test", n))
    for org, slug in ((A, "agency-a"), (B, "agency-b")):
        o.execute("insert into organizations (id, slug, name) values (%s,%s,%s)", (org, slug, f"Agency {slug} (fictional)"))
    for org, user, role, st in ((A, "owner_a", "owner", "active"), (A, "admin_a", "admin", "active"), (A, "manager_a", "manager", "active"),
                                (A, "member_a", "member", "active"), (A, "removed_a", "member", "removed"), (A, "invited_a", "member", "invited"),
                                (B, "owner_b", "owner", "active"), (B, "member_b", "member", "active")):
        o.execute("insert into organization_memberships (organization_id, user_id, role, status) values (%s,%s,%s,%s)", (org, U[user], role, st))
    docs = {}
    for org in (A, B):
        docs[org] = add_document(o, org, SAMPLES / "service_catalogue.docx", EMB).document_id
        cl = o.execute("insert into clients (organization_id, name) values (%s,'Client (fictional)') returning id", (org,)).fetchone()[0]
        o.execute("insert into client_briefs (organization_id, client_id, brief_text) values (%s,%s,'A fictional brief')", (org, cl))
        sv = o.execute("insert into services (organization_id, name, category) values (%s,'SEO','seo') returning id", (org,)).fetchone()[0]
        o.execute("insert into pricing_items (organization_id, service_id, billing_type, amount_min, amount_max) values (%s,%s,'one_time',100,100)", (org, sv))
        p = o.execute("insert into proposals (organization_id, client_id, title) values (%s,%s,'Proposal') returning id", (org, cl)).fetchone()[0]
        v = o.execute("insert into proposal_versions (proposal_id, organization_id, version_no, proposal_json, origin) values (%s,%s,1,'{}','edited') returning id", (p, org)).fetchone()[0]
        o.execute("insert into proposal_line_items (proposal_version_id, organization_id, position, description, billing_type) values (%s,%s,1,'Line','one_time')", (v, org))
        o.execute("insert into proposal_sources (proposal_version_id, organization_id, label, document_name, chunk_id, content_sha256) values (%s,%s,'C1','d.docx','c-0',%s)", (v, org, sha("c")))
        o.execute("insert into proposal_approvals (proposal_version_id, organization_id, decision) values (%s,%s,'approved')", (v, org))
        o.execute("insert into generation_runs (organization_id, user_id, llm_provider, llm_model, status) values (%s,%s,'gemini','m','ok')", (org, U["owner_a" if org == A else "owner_b"]))
        o.execute("insert into usage_events (organization_id, user_id, kind, status) values (%s,%s,'generate','ok')", (org, U["owner_a" if org == A else "owner_b"]))
        o.execute("insert into audit_logs (organization_id, actor_user_id, action) values (%s,%s,'document_uploaded')", (org, U["owner_a" if org == A else "owner_b"]))
        o.execute("insert into ingestion_jobs (document_version_id, organization_id) select current_version_id, organization_id from documents where id = %s", (docs[org],))
    o.execute("insert into invitations (organization_id, email, role, token_hash, expires_at) values (%s,'outsider@example.test','member',%s, now() + interval '1 day')", (A, sha(SECRET)))
    return o, app, docs


def count(app, table, who=None):
    if who is None:
        return app.execute(f"select count(*) from {table}").fetchone()[0]
    with user_context(app, U[who]):
        return app.execute(f"select count(*) from {table}").fetchone()[0]


def as_user(app, who):
    return user_context(app, U[who] if isinstance(who, str) else who)


# ---- the role itself ------------------------------------------------------------------------------------
def test_the_role_is_not_the_owner_and_cannot_bypass_row_level_security(world):
    o, app, _ = world
    row = app.execute("select rolsuper, rolbypassrls, rolcreaterole, rolcreatedb from pg_roles where rolname = current_user").fetchone()
    assert row == (False, False, False, False)
    assert app.execute("select current_user = session_user").fetchone()[0] is True


def test_the_role_cannot_create_objects_or_read_the_migration_table(world):
    o, app, _ = world
    for statement in ("create table sneaky (id int)", "drop table clients", "truncate documents", "select * from schema_migrations",
                      "alter table clients disable row level security",
                      "create schema sneaky"):
        with pytest.raises((errors.InsufficientPrivilege, errors.UndefinedTable)):
            app.execute(statement)


# ---- fail closed ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("table", TENANT_TABLES + ["organizations", "profiles"])
def test_with_no_user_context_every_table_shows_zero_rows(world, table):
    o, app, _ = world
    assert o.execute(f"select count(*) from {table}").fetchone()[0] > 0       # the data is really there
    assert count(app, table) == 0                                              # but the app role sees none of it


@pytest.mark.parametrize("who", ["outsider", "removed_a", "invited_a"])
def test_a_person_without_an_active_membership_sees_nothing(world, who):
    o, app, _ = world
    for table in TENANT_TABLES[:12]:
        assert count(app, table, who) == 0, table


@pytest.mark.parametrize("bad", ["not-a-uuid", "", "1' or '1'='1", "00000000-0000-0000-0000-000000000000"])
def test_a_garbage_or_unknown_user_id_sees_nothing_and_causes_no_error(world, bad):
    o, app, _ = world
    with app.transaction():
        app.execute("select set_config('app.user_id', %s, true)", (bad,))
        assert app.execute("select count(*) from documents").fetchone()[0] == 0
        assert app.execute("select count(*) from clients").fetchone()[0] == 0


def test_the_user_context_does_not_survive_the_transaction(world):
    o, app, _ = world
    assert count(app, "documents", "owner_a") == 1
    assert count(app, "documents") == 0                                        # the next request has no identity


def test_a_suspended_organization_locks_everybody_out(world):
    o, app, _ = world
    o.execute("update organizations set status = 'suspended' where id = %s", (A,))
    assert count(app, "documents", "owner_a") == 0
    assert count(app, "documents", "owner_b") == 1


# ---- isolation between organizations -------------------------------------------------------------------------
@pytest.mark.parametrize("table", ["documents", "document_versions", "chunks", "clients", "client_briefs", "services", "pricing_items",
                                   "proposals", "proposal_versions", "proposal_line_items", "proposal_sources", "proposal_approvals",
                                   "ingestion_jobs", "knowledge_base_versions"])
def test_each_member_sees_only_their_own_organizations_rows(world, table):
    o, app, _ = world
    total = o.execute(f"select count(*) from {table}").fetchone()[0]
    a, b = count(app, table, "member_a"), count(app, table, "member_b")
    assert a > 0 and b > 0 and a + b == total
    with as_user(app, "member_a"):
        assert app.execute(f"select count(*) from {table} where organization_id = %s", (B,)).fetchone()[0] == 0


def test_a_person_in_two_organizations_sees_both(world):
    o, app, _ = world
    o.execute("insert into organization_memberships (organization_id, user_id, role) values (%s,%s,'member')", (B, U["member_a"]))
    assert count(app, "documents", "member_a") == 2


def test_a_member_cannot_write_into_another_organization(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        for statement, params in (("insert into clients (organization_id, name) values (%s,'sneaky')", (B,)),
                                  ("insert into documents (organization_id, owner_id, title, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
                                   " values (%s,%s,'t','n','txt',%s,1,1,'m')", (B, B, sha("x")))):
            with pytest.raises((errors.InsufficientPrivilege, errors.CheckViolation)):
                with app.transaction():
                    app.execute(statement, params)
    assert o.execute("select count(*) from clients where organization_id = %s", (B,)).fetchone()[0] == 1


def test_a_member_cannot_change_or_delete_another_organizations_rows(world):
    o, app, _ = world
    with as_user(app, "owner_a"):
        assert app.execute("update clients set name = 'hacked' where organization_id = %s", (B,)).rowcount == 0
        assert app.execute("delete from clients where organization_id = %s", (B,)).rowcount == 0
        assert app.execute("delete from documents where organization_id = %s", (B,)).rowcount == 0
    assert o.execute("select name from clients where organization_id = %s", (B,)).fetchone() == ("Client (fictional)",)


def test_a_row_cannot_be_moved_to_another_organization(world):
    o, app, _ = world
    with as_user(app, "owner_a"):
        with pytest.raises((errors.InsufficientPrivilege, errors.ForeignKeyViolation, errors.CheckViolation)):
            with app.transaction():
                app.execute("update clients set organization_id = %s where organization_id = %s", (B, A))


def test_vector_search_through_the_repository_returns_only_my_organizations_chunks(world):
    o, app, docs = world
    q = EMB.embed_query("technical seo audit")
    with as_user(app, "member_a"):
        hits = repository.search_chunks(app, A, q, 20)
        assert hits and {h.document_id for h in hits} == {docs[A]}
        assert repository.search_chunks(app, B, q, 20) == []                   # asking for B's id through A's identity: nothing
    with as_user(app, "member_b"):
        assert {h.document_id for h in repository.search_chunks(app, B, q, 20)} == {docs[B]}


def test_the_repository_works_end_to_end_as_the_restricted_role(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        r = add_document(app, A, SAMPLES / "pricing_and_terms.pdf", EMB)
        assert r.created and r.chunk_count == 4
        assert repository.count_chunks(app, A) == 5 + 4
    assert o.execute("select count(*) from knowledge_base_versions where organization_id = %s and version = 2", (A,)).fetchone()[0] == 1


# ---- roles inside an organization -------------------------------------------------------------------------------
def test_only_an_admin_or_owner_may_delete_clients_and_documents(world):
    o, app, docs = world
    for who in ("member_a", "manager_a"):
        with as_user(app, who):
            assert app.execute("delete from documents where id = %s", (docs[A],)).rowcount == 0
    with as_user(app, "admin_a"):
        assert app.execute("delete from documents where id = %s", (docs[A],)).rowcount == 1


def test_only_a_manager_or_above_edits_services_and_prices(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("insert into services (organization_id, name, category) values (%s,'New','seo')", (A,))
        assert app.execute("update services set active = false").rowcount == 0
    with as_user(app, "manager_a"):
        app.execute("insert into services (organization_id, name, category) values (%s,'New','seo')", (A,))
        assert app.execute("update services set active = false").rowcount == 2


def test_only_a_manager_may_approve_and_only_in_their_own_name(world):
    o, app, _ = world
    v = o.execute("select id from proposal_versions where organization_id = %s", (A,)).fetchone()[0]
    ins = "insert into proposal_approvals (proposal_version_id, organization_id, approved_by, decision) values (%s,%s,%s,'approved')"
    with as_user(app, "member_a"):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (v, A, U["member_a"]))
    with as_user(app, "manager_a"):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (v, A, U["owner_a"]))                       # approving in someone else's name
        app.execute(ins, (v, A, U["manager_a"]))


def test_history_cannot_be_changed_or_deleted_even_by_an_owner(world):
    o, app, _ = world
    with as_user(app, "owner_a"):
        for statement in ("update proposal_versions set origin = 'approved'", "delete from proposal_versions",
                          "delete from proposal_line_items", "update proposal_line_items set quantity = 9",
                          "delete from proposal_approvals", "delete from proposal_sources",
                          "update audit_logs set action = 'document_deleted'", "delete from audit_logs",
                          "update usage_events set status = 'error'", "delete from generation_runs"):
            with pytest.raises(errors.InsufficientPrivilege):
                with app.transaction():
                    app.execute(statement)


def test_only_a_draft_proposal_can_be_deleted_and_only_by_its_creator_or_a_manager(world):
    o, app, _ = world
    pid = o.execute("select id from proposals where organization_id = %s", (A,)).fetchone()[0]
    with as_user(app, "member_a"):
        assert app.execute("delete from proposals where id = %s", (pid,)).rowcount == 0      # not the creator, not a manager
    o.execute("update proposals set status = 'review' where id = %s", (pid,))
    with as_user(app, "manager_a"):
        with pytest.raises(errors.CheckViolation, match="Only a draft"):
            with app.transaction():
                app.execute("delete from proposals where id = %s", (pid,))
    o.execute("update proposals set status = 'draft' where id = %s", (pid,))
    with as_user(app, "manager_a"):
        assert app.execute("delete from proposals where id = %s", (pid,)).rowcount == 1
    assert o.execute("select count(*) from proposal_versions where organization_id = %s", (A,)).fetchone()[0] == 0


def test_deleting_a_client_cannot_be_used_to_destroy_real_proposals(world):
    """Deleting a client cascades with the OWNER's rights, so a separate guard stops it while a non-draft proposal exists."""
    o, app, _ = world
    o.execute("update proposals set status = 'review' where organization_id = %s", (A,))
    with as_user(app, "admin_a"):
        with pytest.raises(errors.CheckViolation, match="Only a draft"):
            with app.transaction():
                app.execute("delete from clients where organization_id = %s", (A,))
    assert o.execute("select count(*) from proposals where organization_id = %s", (A,)).fetchone()[0] == 1


def test_the_proposal_status_rules_still_apply_to_the_app_role(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        with pytest.raises(errors.CheckViolation, match="cannot move"):
            with app.transaction():
                app.execute("update proposals set status = 'sent' where organization_id = %s", (A,))
        app.execute("insert into proposal_versions (proposal_id, organization_id, version_no, proposal_json, origin)"
                    " select id, organization_id, 2, '{}', 'edited' from proposals where organization_id = %s", (A,))
        assert app.execute("select current_version_no from proposals where organization_id = %s", (A,)).fetchone() == (2,)


# ---- memberships --------------------------------------------------------------------------------------------------
def test_a_member_sees_only_their_own_membership_but_an_admin_sees_all(world):
    o, app, _ = world
    assert count(app, "organization_memberships", "member_a") == 1        # only their own row
    assert count(app, "organization_memberships", "admin_a") == 6         # every membership row of organization A (not B's two)


def test_an_admin_cannot_make_an_owner_but_an_owner_can(world):
    o, app, _ = world
    with as_user(app, "admin_a"):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("update organization_memberships set role = 'owner' where user_id = %s", (U["member_a"],))
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("update organization_memberships set role = 'owner' where user_id = %s", (U["admin_a"],))      # promoting oneself
        assert app.execute("delete from organization_memberships where user_id = %s and organization_id = %s", (U["owner_a"], A)).rowcount == 0
    with as_user(app, "owner_a"):
        app.execute("update organization_memberships set role = 'owner' where user_id = %s", (U["member_a"],))
    assert o.execute("select role from organization_memberships where user_id = %s and organization_id = %s", (U["member_a"], A)).fetchone() == ("owner",)


def test_a_member_cannot_promote_themselves_but_may_leave(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        assert app.execute("update organization_memberships set role = 'admin' where user_id = %s", (U["member_a"],)).rowcount == 0
        assert app.execute("delete from organization_memberships where user_id = %s", (U["member_a"],)).rowcount == 1
    assert count(app, "documents", "member_a") == 0


def test_the_last_owner_cannot_leave_even_through_the_app_role(world):
    o, app, _ = world
    with pytest.raises(errors.CheckViolation, match="at least one active owner"):
        with as_user(app, "owner_a"):          # the rule is checked when the transaction commits, i.e. when this block ends
            app.execute("delete from organization_memberships where user_id = %s", (U["owner_a"],))
    assert o.execute("select count(*) from organization_memberships where user_id = %s", (U["owner_a"],)).fetchone()[0] == 1


# ---- profiles and organizations -------------------------------------------------------------------------------------
def test_a_person_sees_and_edits_only_their_own_profile(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        assert app.execute("select count(*) from profiles").fetchone()[0] == 1
        assert app.execute("update profiles set display_name = 'New name'").rowcount == 1
        for column in ("email = 'x@example.test'", "status = 'suspended'", "id = gen_random_uuid()"):
            with pytest.raises(errors.InsufficientPrivilege):
                with app.transaction():
                    app.execute(f"update profiles set {column}")
    assert o.execute("select display_name from profiles where id = %s", (U["member_b"],)).fetchone() == ("member_b",)


def test_a_person_can_create_only_their_own_profile(world):
    o, app, _ = world
    new = uuid.uuid4()
    with as_user(app, new):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("insert into profiles (id, email, display_name) values (%s,'other@example.test','x')", (uuid.uuid4(),))   # someone else's id
        app.execute("insert into profiles (id, email, display_name) values (%s,'me@example.test','Me')", (new,))
    assert o.execute("select count(*) from profiles where id = %s", (new,)).fetchone()[0] == 1


def test_an_admin_may_rename_the_organization_but_not_change_plan_or_status_or_delete_it(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        assert app.execute("update organizations set name = 'Renamed'").rowcount == 0
    with as_user(app, "admin_a"):
        assert app.execute("update organizations set name = 'Renamed'").rowcount == 1
        for column in ("plan = 'team'", "status = 'suspended'", "slug = 'stolen'"):
            with pytest.raises(errors.InsufficientPrivilege):
                with app.transaction():
                    app.execute(f"update organizations set {column}")
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("delete from organizations")
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("insert into organizations (slug, name) values ('sneaky-org','x')")      # only create_organization() may


# ---- creating an organization and invitations ---------------------------------------------------------------------------
def test_create_organization_makes_the_caller_its_owner(world):
    o, app, _ = world
    with as_user(app, "outsider"):
        org = app.execute("select create_organization('Outsider Studio (fictional)', 'outsider-studio')").fetchone()[0]
        assert app.execute("select count(*) from organizations").fetchone()[0] == 1
        assert app.execute("select role from organization_memberships where organization_id = %s", (org,)).fetchone() == ("owner",)
    assert o.execute("select action, actor_user_id from audit_logs where organization_id = %s", (org,)).fetchone() == ("organization_created", U["outsider"])


def test_create_organization_refuses_strangers_bad_slugs_and_too_many(world):
    o, app, _ = world
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("select create_organization('X', 'no-user-agency')")                      # no identity
    with as_user(app, uuid.uuid4()):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute("select create_organization('X', 'no-profile-agency')")           # identity without a profile
    with as_user(app, "outsider"):
        with pytest.raises(errors.CheckViolation):
            with app.transaction():
                app.execute("select create_organization('X', 'Bad Slug!')")
        with pytest.raises(errors.UniqueViolation):
            with app.transaction():
                app.execute("select create_organization('X', 'agency-a')")
    for i in range(5):
        with as_user(app, "outsider"):
            app.execute("select create_organization('Studio', %s)", (f"studio-number-{i}",))
    with as_user(app, "outsider"):
        with pytest.raises(errors.CheckViolation, match="maximum of 5"):
            with app.transaction():
                app.execute("select create_organization('Studio', 'studio-number-6')")


def test_accepting_an_invitation(world):
    o, app, _ = world
    with as_user(app, "outsider"):
        org = app.execute("select accept_invitation(%s)", (SECRET,)).fetchone()[0]
    assert org == A
    assert o.execute("select role, status from organization_memberships where organization_id = %s and user_id = %s", (A, U["outsider"])).fetchone() == ("member", "active")
    assert o.execute("select status from invitations").fetchone() == ("accepted",)
    assert count(app, "documents", "outsider") == 1
    with as_user(app, "outsider"):
        with pytest.raises(errors.InsufficientPrivilege):                  # the token cannot be used twice
            with app.transaction():
                app.execute("select accept_invitation(%s)", (SECRET,))


@pytest.mark.parametrize("who,token,fix", [("member_b", SECRET, None),                       # the invitation is for another e-mail address
                                           ("outsider", "wrong-token", None),
                                           ("outsider", "", None),
                                           ("outsider", SECRET, "update invitations set expires_at = now() - interval '1 second'"),
                                           ("outsider", SECRET, "update invitations set status = 'revoked'")])
def test_an_invalid_invitation_is_refused_with_the_same_message_every_time(world, who, token, fix):
    o, app, _ = world
    before = o.execute("select count(*) from organization_memberships where organization_id = %s and user_id = %s", (A, U[who])).fetchone()[0]
    if fix:
        o.execute(fix.replace("expires_at = now() - interval '1 second'", "expires_at = now() - interval '1 second', created_at = now() - interval '1 day'")
                  if "expires_at" in fix else fix)
    with as_user(app, who):
        with pytest.raises(errors.InsufficientPrivilege, match="This invitation is not valid"):
            with app.transaction():
                app.execute("select accept_invitation(%s)", (token,))
    assert o.execute("select count(*) from organization_memberships where organization_id = %s and user_id = %s", (A, U[who])).fetchone()[0] == before


def test_the_invitations_table_is_closed_to_ordinary_members_and_to_the_invited_person(world):
    o, app, _ = world
    assert count(app, "invitations", "member_a") == 0
    assert count(app, "invitations", "outsider") == 0
    assert count(app, "invitations", "admin_a") == 1


def test_an_admin_can_invite_but_never_as_another_person_or_as_owner(world):
    o, app, _ = world
    ins = "insert into invitations (organization_id, email, role, token_hash, invited_by, expires_at) values (%s,%s,%s,%s,%s, now() + interval '1 day')"
    with as_user(app, "admin_a"):
        app.execute(ins, (A, "new@example.test", "member", sha("t1"), U["admin_a"]))
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (A, "x@example.test", "member", sha("t2"), U["owner_a"]))      # in someone else's name
        with pytest.raises(errors.CheckViolation):
            with app.transaction():
                app.execute(ins, (A, "y@example.test", "owner", sha("t3"), U["admin_a"]))       # the table forbids owner invitations
    with as_user(app, "member_a"):
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (A, "z@example.test", "member", sha("t4"), U["member_a"]))


def test_teammates_are_listed_without_email_addresses_and_only_to_members(world):
    o, app, _ = world
    with as_user(app, "member_a"):
        rows = app.execute("select * from list_teammates(%s)", (A,)).fetchall()
        assert [r[2] for r in rows] == ["admin", "manager", "member", "owner"] or sorted(r[2] for r in rows) == ["admin", "manager", "member", "owner"]
        assert all("@" not in str(c) for r in rows for c in r)
        assert app.execute("select * from list_teammates(%s)", (B,)).fetchall() == []
    with as_user(app, "outsider"):
        assert app.execute("select * from list_teammates(%s)", (A,)).fetchall() == []


# ---- operations records ---------------------------------------------------------------------------------------------------
def test_usage_and_run_records_can_only_be_added_about_oneself(world):
    o, app, _ = world
    ins = "insert into usage_events (organization_id, user_id, kind, status) values (%s,%s,'generate','ok')"
    with as_user(app, "member_a"):
        app.execute(ins, (A, U["member_a"]))
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (A, U["owner_a"]))                          # about someone else
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (B, U["member_a"]))                         # in an organization they are not in
        assert app.execute("select count(*) from usage_events").fetchone()[0] == 1       # a member sees only their own
    with as_user(app, "admin_a"):
        assert app.execute("select count(*) from usage_events").fetchone()[0] == 2        # an admin sees the organization's


def test_audit_rows_can_be_added_by_members_read_by_admins_and_never_forged(world):
    o, app, _ = world
    ins = "insert into audit_logs (organization_id, actor_user_id, action) values (%s,%s,'document_uploaded')"
    with as_user(app, "member_a"):
        app.execute(ins, (A, U["member_a"]))
        with pytest.raises(errors.InsufficientPrivilege):
            with app.transaction():
                app.execute(ins, (A, U["owner_a"]))                          # forged actor
        assert app.execute("select count(*) from audit_logs").fetchone()[0] == 0          # a member cannot read the log
    with as_user(app, "admin_a"):
        assert app.execute("select count(*) from audit_logs").fetchone()[0] == 2


def test_audit_log_is_append_only_even_for_the_owner_connection(world):
    o, app, _ = world
    with pytest.raises(errors.CheckViolation, match="append-only"):
        o.execute("update audit_logs set action = 'document_deleted'")
    with pytest.raises(errors.CheckViolation, match="append-only"):
        o.execute("delete from audit_logs")
    with pytest.raises(errors.CheckViolation):
        o.execute("insert into audit_logs (action) values ('made_up_action')")
