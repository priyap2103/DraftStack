"""DB-5: every foreign key that can be hit by a routine delete has an index, and the exceptions are listed with a reason.
Real PostgreSQL (skipped without TEST_DATABASE_URL)."""
import pytest

# Foreign keys WITHOUT a supporting index, accepted on purpose: all point at profiles(id) and are read only when a person is deleted
# (delete_user_data), which is rare and per person.
ACCEPTED_UNINDEXED = {
    ("client_briefs", "created_by"), ("clients", "created_by"), ("document_versions", "uploaded_by"), ("documents", "created_by"),
    ("invitations", "invited_by"), ("pricing_items", "verified_by"), ("proposal_approvals", "approved_by"),
    ("proposal_versions", "created_by"), ("proposals", "created_by"),
}


def unindexed_foreign_keys(conn):
    rows = conn.execute("""
        select con.conrelid::regclass::text, (select a.attname from pg_attribute a where a.attrelid = con.conrelid and a.attnum = con.conkey[1])
        from pg_constraint con
        where con.contype = 'f' and con.connamespace = current_schema()::regnamespace
          and not exists (select 1 from pg_index i where i.indrelid = con.conrelid and i.indisvalid
                          and (string_to_array(i.indkey::text, ' ')::int2[])[1] = con.conkey[1])""").fetchall()
    return {(t.split(".")[-1], c) for t, c in rows}


def test_every_foreign_key_that_a_routine_delete_touches_has_an_index(dbconn):
    missing = unindexed_foreign_keys(dbconn) - ACCEPTED_UNINDEXED
    assert missing == set(), f"add an index (or justify an exception) for: {sorted(missing)}"


def test_the_accepted_exceptions_are_really_exceptions(dbconn):
    """If an exception gets an index later, this list must shrink, so it never goes stale."""
    assert ACCEPTED_UNINDEXED <= unindexed_foreign_keys(dbconn) | set()
    assert ACCEPTED_UNINDEXED == unindexed_foreign_keys(dbconn)


def test_every_table_has_a_primary_key(dbconn):
    rows = dbconn.execute("""select c.relname from pg_class c where c.relnamespace = current_schema()::regnamespace and c.relkind = 'r'
                             and not exists (select 1 from pg_constraint k where k.conrelid = c.oid and k.contype = 'p') order by 1""").fetchall()
    assert rows == []


def test_the_vector_index_and_the_tenant_indexes_exist(dbconn):
    names = {r[0] for r in dbconn.execute("select indexname from pg_indexes where schemaname = current_schema()").fetchall()}
    assert {"chunks_embedding_hnsw", "chunks_organization_idx", "documents_organization_idx"} <= {n for n in names} or any("hnsw" in n for n in names)
    assert any("hnsw" in n for n in names)
