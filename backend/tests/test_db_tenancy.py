"""DB-1: identity and tenancy tables, on a REAL PostgreSQL (skipped without TEST_DATABASE_URL).

Every test tries to break a rule and checks that the DATABASE refuses, not just our Python code.
"""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from psycopg import errors

from app.database.context import current_user_id, user_context
from app.database.migrate import apply_migrations, migration_files

U1, U2, U3 = (uuid.UUID(int=i) for i in (1, 2, 3))
TOKEN = hashlib.sha256(b"a-secret-token").hexdigest()


def profile(c, uid=U1, email=None, name="Test User"):
    c.execute("insert into profiles (id, email, display_name) values (%s, %s, %s)", (uid, email if email is not None else f"user{uid.int}@example.test", name))
    return uid


def org(c, slug="brightpixel", name="BrightPixel Digital (fictional)"):
    return c.execute("insert into organizations (slug, name) values (%s, %s) returning id", (slug, name)).fetchone()[0]


def member(c, o, u, role="member", status="active"):
    c.execute("insert into organization_memberships (organization_id, user_id, role, status) values (%s, %s, %s, %s)", (o, u, role, status))


def invite(c, o, email="new@example.test", role="member", status="pending", token=TOKEN, days=7):
    now = datetime.now(timezone.utc)
    c.execute("insert into invitations (organization_id, email, role, token_hash, status, expires_at) values (%s,%s,%s,%s,%s,%s)",
              (o, email, role, token, status, now + timedelta(days=days)))


# ---- schema basics ----------------------------------------------------------------------------------
def test_new_tables_exist_and_row_level_security_is_on(dbconn):
    rows = dbconn.execute(
        "select relname, relrowsecurity from pg_class where relnamespace = current_schema()::regnamespace"
        " and relname in ('profiles','organizations','organization_memberships','invitations') order by relname").fetchall()
    assert rows == [("invitations", True), ("organization_memberships", True), ("organizations", True), ("profiles", True)]


def test_all_migrations_are_recorded_once_and_applying_again_does_nothing(dbconn):
    assert apply_migrations(dbconn) == []
    assert dbconn.execute("select count(*) from schema_migrations").fetchone()[0] == len(migration_files())


# ---- profiles ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("email", ["Upper@Example.test", "no-at-sign", "a@", "x" * 260 + "@e.test", ""])
def test_a_bad_email_is_rejected(dbconn, email):
    with pytest.raises(errors.CheckViolation):
        profile(dbconn, email=email)


def test_duplicate_email_and_bad_status_and_empty_name_are_rejected(dbconn):
    profile(dbconn, U1, "same@example.test")
    with pytest.raises(errors.UniqueViolation):
        profile(dbconn, U2, "same@example.test")
    with pytest.raises(errors.CheckViolation):
        dbconn.execute("insert into profiles (id, email, display_name, status) values (%s,'s@example.test','n','banned')", (U2,))
    with pytest.raises(errors.CheckViolation):
        profile(dbconn, U3, "e@example.test", name="")


def test_updated_at_moves_forward_on_update(dbconn):
    profile(dbconn)
    first = dbconn.execute("select updated_at from profiles").fetchone()[0]
    dbconn.execute("select pg_sleep(0.01)")
    dbconn.execute("update profiles set display_name = 'Renamed'")
    assert dbconn.execute("select updated_at from profiles").fetchone()[0] > first


# ---- organizations ----------------------------------------------------------------------------------
@pytest.mark.parametrize("slug", ["Upper", "ab", "has space", "-leading", "x" * 41, "under_score"])
def test_a_bad_slug_is_rejected(dbconn, slug):
    with pytest.raises(errors.CheckViolation):
        org(dbconn, slug)


def test_slug_is_unique_and_plan_status_and_settings_are_checked(dbconn):
    org(dbconn, "one-agency")
    with pytest.raises(errors.UniqueViolation):
        org(dbconn, "one-agency")
    with pytest.raises(errors.CheckViolation):
        dbconn.execute("insert into organizations (slug, name, plan) values ('other-agency','n','platinum')")
    with pytest.raises(errors.CheckViolation):
        dbconn.execute("insert into organizations (slug, name, status) values ('third-agency','n','gone')")
    with pytest.raises(errors.CheckViolation):
        dbconn.execute("""insert into organizations (slug, name, settings) values ('fourth-agency','n','[1,2]')""")  # must be a JSON object


# ---- memberships ------------------------------------------------------------------------------------
def test_one_user_can_belong_to_several_organizations(dbconn):
    profile(dbconn)
    a, b = org(dbconn, "agency-a"), org(dbconn, "agency-b")
    member(dbconn, a, U1, "owner")
    member(dbconn, b, U1, "member")
    assert dbconn.execute("select count(*) from organization_memberships where user_id = %s", (U1,)).fetchone()[0] == 2


def test_membership_rules_are_enforced(dbconn):
    profile(dbconn)
    o = org(dbconn)
    member(dbconn, o, U1, "owner")
    with pytest.raises(errors.UniqueViolation):          # the same person twice in the same organization
        member(dbconn, o, U1, "member")
    profile(dbconn, U2)
    with pytest.raises(errors.CheckViolation):
        member(dbconn, o, U2, "superuser")
    with pytest.raises(errors.CheckViolation):
        member(dbconn, o, U2, "member", status="banned")
    with pytest.raises(errors.ForeignKeyViolation):      # a membership of an organization that does not exist
        member(dbconn, uuid.uuid4(), U2)
    with pytest.raises(errors.ForeignKeyViolation):      # a membership of a person that does not exist
        member(dbconn, o, uuid.uuid4())


def test_deleting_an_organization_removes_its_memberships_and_invitations_but_not_the_people(dbconn):
    profile(dbconn)
    profile(dbconn, U2)
    o1, o2 = org(dbconn, "agency-a"), org(dbconn, "agency-b")
    member(dbconn, o1, U1, "owner"); member(dbconn, o1, U2)
    member(dbconn, o2, U2, "owner")
    invite(dbconn, o1)
    dbconn.execute("delete from organizations where id = %s", (o1,))   # the last-owner rule must not block this
    assert dbconn.execute("select count(*) from organization_memberships where organization_id = %s", (o1,)).fetchone()[0] == 0
    assert dbconn.execute("select count(*) from invitations").fetchone()[0] == 0
    assert dbconn.execute("select count(*) from profiles").fetchone()[0] == 2
    assert dbconn.execute("select count(*) from organization_memberships where organization_id = %s", (o2,)).fetchone()[0] == 1


# ---- the last-owner rule ----------------------------------------------------------------------------
def test_the_only_owner_cannot_be_demoted_removed_or_deleted(dbconn):
    profile(dbconn)
    o = org(dbconn)
    member(dbconn, o, U1, "owner")
    for statement in ("update organization_memberships set role = 'admin'",
                      "update organization_memberships set status = 'removed'",
                      "delete from organization_memberships"):
        with pytest.raises(errors.CheckViolation, match="at least one active owner"):
            dbconn.execute(statement)
    assert dbconn.execute("select role, status from organization_memberships").fetchone() == ("owner", "active")


def test_one_of_two_owners_can_leave(dbconn):
    profile(dbconn); profile(dbconn, U2)
    o = org(dbconn)
    member(dbconn, o, U1, "owner"); member(dbconn, o, U2, "owner")
    dbconn.execute("delete from organization_memberships where user_id = %s", (U1,))
    assert dbconn.execute("select count(*) from organization_memberships").fetchone()[0] == 1


def test_ownership_can_be_handed_over_inside_one_transaction(dbconn):
    profile(dbconn); profile(dbconn, U2)
    o = org(dbconn)
    member(dbconn, o, U1, "owner"); member(dbconn, o, U2, "admin")
    with dbconn.transaction():      # checked at COMMIT, when there is a new owner again
        dbconn.execute("update organization_memberships set role = 'admin' where user_id = %s", (U1,))
        dbconn.execute("update organization_memberships set role = 'owner' where user_id = %s", (U2,))
    assert dbconn.execute("select user_id from organization_memberships where role = 'owner'").fetchall() == [(U2,)]


def test_a_failed_handover_rolls_back_completely(dbconn):
    profile(dbconn)
    o = org(dbconn)
    member(dbconn, o, U1, "owner")
    with pytest.raises(errors.CheckViolation):
        with dbconn.transaction():
            dbconn.execute("update organization_memberships set role = 'member'")
    assert dbconn.execute("select role from organization_memberships").fetchone() == ("owner",)


def test_deleting_a_profile_is_blocked_while_that_person_is_the_last_owner(dbconn):
    profile(dbconn); profile(dbconn, U2)
    o = org(dbconn)
    member(dbconn, o, U1, "owner"); member(dbconn, o, U2, "member")
    with pytest.raises(errors.CheckViolation, match="at least one active owner"):
        dbconn.execute("delete from profiles where id = %s", (U1,))
    dbconn.execute("delete from profiles where id = %s", (U2,))        # an ordinary member can be deleted
    assert dbconn.execute("select count(*) from organization_memberships").fetchone()[0] == 1


# ---- invitations ------------------------------------------------------------------------------------
def test_an_invitation_can_never_grant_owner_and_needs_a_real_token_hash(dbconn):
    o = org(dbconn)
    with pytest.raises(errors.CheckViolation):
        invite(dbconn, o, role="owner")
    with pytest.raises(errors.CheckViolation):
        invite(dbconn, o, token="not-a-hash")
    with pytest.raises(errors.CheckViolation):
        invite(dbconn, o, email="Upper@Example.test")


def test_only_one_pending_invitation_per_email_but_old_ones_do_not_block(dbconn):
    o, o2 = org(dbconn), org(dbconn, "agency-b")
    invite(dbconn, o, token=hashlib.sha256(b"1").hexdigest())
    with pytest.raises(errors.UniqueViolation):
        invite(dbconn, o, token=hashlib.sha256(b"2").hexdigest())
    invite(dbconn, o2, token=hashlib.sha256(b"3").hexdigest())          # another organization: fine
    dbconn.execute("update invitations set status = 'revoked' where organization_id = %s", (o,))
    invite(dbconn, o, token=hashlib.sha256(b"4").hexdigest())            # after revoking: fine


def test_an_invitation_must_expire_in_the_future_and_tokens_are_unique(dbconn):
    o = org(dbconn)
    with pytest.raises(errors.CheckViolation):
        invite(dbconn, o, days=-1)
    invite(dbconn, o, email="a@example.test")
    with pytest.raises(errors.UniqueViolation):
        invite(dbconn, o, email="b@example.test")                        # same token hash


def test_deleting_the_inviter_keeps_the_invitation(dbconn):
    profile(dbconn)
    o = org(dbconn)
    dbconn.execute("insert into invitations (organization_id, email, role, token_hash, invited_by, expires_at)"
                   " values (%s,'x@example.test','member',%s,%s, now() + interval '1 day')", (o, TOKEN, U1))
    dbconn.execute("delete from profiles where id = %s", (U1,))
    assert dbconn.execute("select invited_by from invitations").fetchone() == (None,)


# ---- legacy backfill (migration 004) on a database that ALREADY holds data --------------------------
def test_existing_documents_get_one_legacy_organization_per_owner_and_nothing_is_lost(emptyconn):
    c = emptyconn
    assert apply_migrations(c, up_to="002") == ["001_init.sql", "002_embedding_recipe.sql"]
    ids = []
    for owner in (uuid.UUID(int=101), uuid.UUID(int=102)):
        for n in range(2):   # two documents for the same owner must give only ONE organization
            d = c.execute("insert into documents (owner_id, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
                          " values (%s,'f.txt','txt',%s,1,1,'m') returning id", (owner, hashlib.sha256(f"{owner}{n}".encode()).hexdigest())).fetchone()[0]
            ids.append(d)
    before = c.execute("select count(*) from documents").fetchone()[0]
    assert apply_migrations(c, up_to="004") == ["003_identity_tenancy.sql", "004_legacy_organizations.sql"]
    assert c.execute("select count(*) from documents").fetchone()[0] == before == 4         # data untouched
    orgs = c.execute("select id, slug, name, settings from organizations order by id").fetchall()
    assert [o[0] for o in orgs] == [uuid.UUID(int=101), uuid.UUID(int=102)]                  # id reused from owner_id
    assert all(o[1].startswith("legacy-") and len(o[1]) == 39 and o[2] == "Legacy workspace" and o[3] == {"legacy": True} for o in orgs)
    assert c.execute("select count(*) from organization_memberships").fetchone()[0] == 0     # nobody invented as a member
    assert apply_migrations(c, up_to="004") == []                                             # second run: nothing changes
    assert c.execute("select count(*) from organizations").fetchone()[0] == 2


def test_the_backfill_on_an_empty_database_creates_nothing(dbconn):
    assert dbconn.execute("select count(*) from organizations").fetchone()[0] == 0


# ---- the user context helper ------------------------------------------------------------------------
def test_user_context_sets_the_id_inside_the_transaction_and_clears_it_after(dbconn):
    assert current_user_id(dbconn) is None
    with user_context(dbconn, U1):
        assert current_user_id(dbconn) == U1
    assert current_user_id(dbconn) is None


def test_the_context_does_not_leak_into_the_next_request(dbconn):
    with user_context(dbconn, U1):
        pass
    with user_context(dbconn, U2):
        assert current_user_id(dbconn) == U2
    assert current_user_id(dbconn) is None


def test_the_context_is_cleared_even_if_the_request_fails(dbconn):
    with pytest.raises(RuntimeError):
        with user_context(dbconn, U1):
            raise RuntimeError("request failed")
    assert current_user_id(dbconn) is None


def test_user_context_refuses_non_uuid_values_and_open_transactions(dbconn):
    for bad in ("not-a-uuid", "1' or '1'='1", None, 123):
        with pytest.raises(TypeError):
            with user_context(dbconn, bad):
                pass
    with dbconn.transaction():
        with pytest.raises(RuntimeError, match="already open"):
            with user_context(dbconn, U1):
                pass
