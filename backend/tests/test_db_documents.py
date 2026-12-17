"""DB-2: documents, versions, chunks, ingestion jobs and the knowledge-base counter, on a REAL PostgreSQL
(skipped without TEST_DATABASE_URL). Every test tries to break a rule and checks that the DATABASE refuses."""
import hashlib
import uuid
from pathlib import Path

import pytest
from psycopg import errors

from app.database import repository
from app.database.migrate import apply_migrations, migration_files
from app.services.knowledge_base import add_document
from tests.fakes import HashEmbedder

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
EMBEDDER = HashEmbedder()
ORG_A, ORG_B = uuid.UUID(int=0xA0A0), uuid.UUID(int=0xB0B0)


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def two_orgs(dbconn):
    for o in (ORG_A, ORG_B):
        repository.ensure_dev_workspace(dbconn, o)
    return dbconn


def kb_version(c, org):
    row = c.execute("select version from knowledge_base_versions where organization_id = %s", (org,)).fetchone()
    return row[0] if row else None


def raw_document(c, org, name="a.txt", file_hash=None):
    return c.execute(
        "insert into documents (organization_id, owner_id, title, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
        " values (%s,%s,%s,%s,'txt',%s,1,1,'m') returning id", (org, org, name, name, file_hash or h(name))).fetchone()[0]


def raw_version(c, doc, org, no=1, status="completed", **over):
    cols = dict(version_no=no, original_filename="a.txt", mime_type="text/plain", file_type="txt", file_hash=h(f"{doc}{no}"),
                page_count=1, chunk_count=1, embedding_model="m", embedding_recipe="plain", processing_status=status)
    cols.update(over)
    names = ", ".join(cols)
    return c.execute(f"insert into document_versions (document_id, organization_id, {names}) values (%s,%s,{', '.join(['%s']*len(cols))}) returning id",
                     (doc, org, *cols.values())).fetchone()[0]


# ---- migration 005 on a database that already holds documents and chunks -----------------------------
def test_005_keeps_existing_documents_and_chunks_and_adds_one_version_each(emptyconn):
    c = emptyconn
    apply_migrations(c, up_to="004")
    owner = uuid.UUID(int=555)
    vec = repository.to_vector_literal([0.1] * 384)
    for n in range(2):
        d = c.execute("insert into documents (owner_id, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
                      " values (%s,%s,'pdf',%s,2,2,'m') returning id", (owner, f"doc{n}.pdf", h(f"d{n}"))).fetchone()[0]
        for i in range(2):
            c.execute("insert into chunks (document_id, owner_id, chunk_id, chunk_index, page_number, text, embedding)"
                      " values (%s,%s,%s,%s,1,'text',%s::vector)", (d, owner, f"c{n}-{i}", i, vec))
    assert apply_migrations(c, up_to="005") == ["005_documents_versions.sql"]
    assert c.execute("select count(*) from documents").fetchone()[0] == 2
    assert c.execute("select count(*) from chunks").fetchone()[0] == 4
    assert c.execute("select count(*) from documents where organization_id = owner_id and current_version_id = id and title = name").fetchone()[0] == 2
    assert c.execute("select count(*) from chunks where organization_id = owner_id and document_version_id = document_id").fetchone()[0] == 4
    rows = c.execute("select version_no, mime_type, file_size, storage_path, processing_status from document_versions").fetchall()
    assert rows == [(1, "application/pdf", None, None, "completed")] * 2
    assert c.execute("select count(*) from organizations where id = %s", (owner,)).fetchone()[0] == 1   # the legacy organization exists
    assert kb_version(c, owner) == 2
    assert apply_migrations(c, up_to="005") == []


def test_005_creates_the_organization_of_an_owner_that_appeared_after_004(emptyconn):
    c = emptyconn
    apply_migrations(c, up_to="004")
    late = uuid.UUID(int=777)    # stored AFTER migration 004 ran, so 004 never saw this owner
    c.execute("insert into documents (owner_id, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
              " values (%s,'x.txt','txt',%s,1,1,'m')", (late, h("late")))
    apply_migrations(c, up_to="005")
    assert c.execute("select slug from organizations where id = %s", (late,)).fetchone() == ("legacy-" + late.hex,)


def test_005_on_an_empty_database_creates_no_rows(dbconn):
    for t in ("document_versions", "knowledge_base_versions", "ingestion_jobs"):
        assert dbconn.execute(f"select count(*) from {t}").fetchone()[0] == 0


def test_new_tables_have_row_level_security_on(dbconn):
    rows = dbconn.execute("select relname, relrowsecurity from pg_class where relnamespace = current_schema()::regnamespace"
                          " and relname in ('document_versions','ingestion_jobs','knowledge_base_versions') order by relname").fetchall()
    assert rows == [("document_versions", True), ("ingestion_jobs", True), ("knowledge_base_versions", True)]


# ---- documents ---------------------------------------------------------------------------------------
def test_a_document_needs_an_existing_organization(dbconn):
    with pytest.raises(errors.ForeignKeyViolation):
        raw_document(dbconn, uuid.uuid4())


def test_organization_and_owner_columns_must_stay_equal_for_now(two_orgs):
    with pytest.raises(errors.CheckViolation):
        two_orgs.execute("insert into documents (organization_id, owner_id, title, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
                         " values (%s,%s,'t','n','txt',%s,1,1,'m')", (ORG_A, ORG_B, h("x")))


def test_same_file_twice_in_one_organization_is_refused_but_two_organizations_may_each_have_it(two_orgs):
    raw_document(two_orgs, ORG_A, "a.txt", h("same"))
    with pytest.raises(errors.UniqueViolation):
        raw_document(two_orgs, ORG_A, "b.txt", h("same"))
    raw_document(two_orgs, ORG_B, "a.txt", h("same"))


@pytest.mark.parametrize("column,value", [("status", "gone"), ("title", ""), ("title", "x" * 300)])
def test_bad_document_values_are_rejected(two_orgs, column, value):
    d = raw_document(two_orgs, ORG_A)
    with pytest.raises(errors.CheckViolation):
        two_orgs.execute(f"update documents set {column} = %s where id = %s", (value, d))


# ---- versions -----------------------------------------------------------------------------------------
def test_a_version_cannot_point_at_another_organizations_document(two_orgs):
    d = raw_document(two_orgs, ORG_A)
    with pytest.raises(errors.ForeignKeyViolation):
        raw_version(two_orgs, d, ORG_B)


def test_a_documents_current_version_must_belong_to_the_same_document_organization(two_orgs):
    da, db = raw_document(two_orgs, ORG_A, "a.txt"), raw_document(two_orgs, ORG_B, "b.txt")
    vb = raw_version(two_orgs, db, ORG_B)
    with pytest.raises(errors.ForeignKeyViolation):
        two_orgs.execute("update documents set current_version_id = %s where id = %s", (vb, da))


@pytest.mark.parametrize("over", [dict(file_size=5242881), dict(file_size=-1), dict(file_type="exe"), dict(file_hash="short"),
                                  dict(version_no=0), dict(processing_status="maybe"), dict(original_filename="")])
def test_bad_version_values_are_rejected(two_orgs, over):
    d = raw_document(two_orgs, ORG_A)
    with pytest.raises(errors.CheckViolation):
        raw_version(two_orgs, d, ORG_A, **over)


def test_a_completed_version_must_have_pages_chunks_and_a_model_but_a_pending_one_need_not(two_orgs):
    d = raw_document(two_orgs, ORG_A)
    for bad in (dict(page_count=0), dict(chunk_count=0), dict(embedding_model=None), dict(embedding_recipe=None)):
        with pytest.raises(errors.CheckViolation):
            raw_version(two_orgs, d, ORG_A, **bad)
    raw_version(two_orgs, d, ORG_A, status="pending", page_count=0, chunk_count=0, embedding_model=None, embedding_recipe=None)


def test_version_numbers_and_file_hashes_are_unique(two_orgs):
    d = raw_document(two_orgs, ORG_A)
    raw_version(two_orgs, d, ORG_A, 1, file_hash=h("one"))
    with pytest.raises(errors.UniqueViolation):
        raw_version(two_orgs, d, ORG_A, 1, file_hash=h("two"))
    with pytest.raises(errors.UniqueViolation):
        raw_version(two_orgs, d, ORG_A, 2, file_hash=h("one"))


# ---- chunks -------------------------------------------------------------------------------------------
def chunk(c, doc, version, org, index=0, **over):
    vals = dict(chunk_id=f"c{index}", chunk_index=index)
    vals.update(over)
    c.execute("insert into chunks (document_id, document_version_id, organization_id, owner_id, chunk_id, chunk_index, text, embedding)"
              " values (%s,%s,%s,%s,%s,%s,'t',%s::vector)",
              (doc, version, org, org, vals["chunk_id"], vals["chunk_index"], repository.to_vector_literal([0.1] * 384)))


def test_a_chunk_cannot_use_a_version_of_another_document_or_organization(two_orgs):
    c = two_orgs
    da, db = raw_document(c, ORG_A, "a.txt"), raw_document(c, ORG_B, "b.txt")
    va, vb = raw_version(c, da, ORG_A), raw_version(c, db, ORG_B)
    chunk(c, da, va, ORG_A)
    with pytest.raises(errors.ForeignKeyViolation):
        chunk(c, da, vb, ORG_A, 1)          # B's version under A's document
    with pytest.raises(errors.ForeignKeyViolation):
        chunk(c, da, va, ORG_B, 2)          # A's document claimed by B


def test_chunk_service_type_and_token_count_are_checked(two_orgs):
    c = two_orgs
    d = raw_document(c, ORG_A); v = raw_version(c, d, ORG_A)
    chunk(c, d, v, ORG_A)
    with pytest.raises(errors.CheckViolation):
        c.execute("update chunks set service_type = 'astrology'")
    with pytest.raises(errors.CheckViolation):
        c.execute("update chunks set token_count = -1")
    c.execute("update chunks set service_type = 'seo', token_count = 120")


# ---- saving through the repository ---------------------------------------------------------------------
def test_save_document_creates_a_current_version_linked_to_every_chunk(two_orgs):
    r = add_document(two_orgs, ORG_A, SAMPLES / "pricing_and_terms.pdf", EMBEDDER)
    d = two_orgs.execute("select organization_id, owner_id, title, status, current_version_id from documents where id = %s", (r.document_id,)).fetchone()
    assert d[:4] == (ORG_A, ORG_A, "pricing_and_terms.pdf", "active")
    v = two_orgs.execute("select id, version_no, mime_type, processing_status, chunk_count, embedding_model from document_versions where document_id = %s",
                         (r.document_id,)).fetchall()
    assert v == [(d[4], 1, "application/pdf", "completed", 4, "fake-hash-embedder")]
    assert two_orgs.execute("select count(*) from chunks where document_version_id = %s and organization_id = %s", (d[4], ORG_A)).fetchone()[0] == 4


def test_a_failed_save_leaves_no_document_no_version_and_no_counter_change(two_orgs):
    from app.services.ingestion import ingest_file
    doc = ingest_file(SAMPLES / "delivery_timelines_faq.txt")
    bad = doc.chunks[1].__class__(**{**doc.chunks[1].__dict__, "text": "bad\x00text"})
    broken = doc.__class__(doc.name, doc.file_type, doc.document_hash, doc.pages, [doc.chunks[0], bad, doc.chunks[2]])
    with pytest.raises(Exception):
        repository.save_document(two_orgs, ORG_A, broken, EMBEDDER.embed_documents([c.text for c in broken.chunks]), "m")
    for t in ("documents", "document_versions", "chunks"):
        assert two_orgs.execute(f"select count(*) from {t}").fetchone()[0] == 0
    assert kb_version(two_orgs, ORG_A) is None


def test_deleting_a_document_removes_its_versions_and_chunks_but_only_that_organizations(two_orgs):
    a = add_document(two_orgs, ORG_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    add_document(two_orgs, ORG_B, SAMPLES / "service_catalogue.docx", EMBEDDER)
    assert repository.delete_document(two_orgs, ORG_B, a.document_id) is False    # not B's document
    assert repository.delete_document(two_orgs, ORG_A, a.document_id) is True
    assert two_orgs.execute("select count(*) from document_versions where organization_id = %s", (ORG_A,)).fetchone()[0] == 0
    assert two_orgs.execute("select count(*) from chunks where organization_id = %s", (ORG_A,)).fetchone()[0] == 0
    assert two_orgs.execute("select count(*) from chunks where organization_id = %s", (ORG_B,)).fetchone()[0] == 5


def test_search_and_get_chunks_use_only_the_current_version(two_orgs):
    c = two_orgs
    r = add_document(c, ORG_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    old_count = repository.count_chunks(c, ORG_A)
    new = raw_version(c, r.document_id, ORG_A, 2, file_hash=h("v2"))
    chunk(c, r.document_id, new, ORG_A, 900, chunk_id="v2-only")
    q = EMBEDDER.embed_query("anything")
    assert "v2-only" not in [x.chunk_id for x in repository.search_chunks(c, ORG_A, q, 20)]
    assert len(repository.get_chunks(c, ORG_A, r.document_id)) == old_count
    c.execute("update documents set current_version_id = %s where id = %s", (new, r.document_id))   # now version 2 is current
    assert [x.chunk_id for x in repository.get_chunks(c, ORG_A, r.document_id)] == ["v2-only"]


# ---- knowledge-base counter ----------------------------------------------------------------------------
def test_the_counter_rises_when_a_document_is_added_or_removed_and_is_per_organization(two_orgs):
    assert kb_version(two_orgs, ORG_A) is None
    a1 = add_document(two_orgs, ORG_A, SAMPLES / "pricing_and_terms.pdf", EMBEDDER)
    assert kb_version(two_orgs, ORG_A) == 1
    add_document(two_orgs, ORG_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    assert kb_version(two_orgs, ORG_A) == 2
    assert kb_version(two_orgs, ORG_B) is None                                  # another organization is not affected
    add_document(two_orgs, ORG_A, SAMPLES / "pricing_and_terms.pdf", EMBEDDER)  # duplicate: nothing stored, nothing counted
    assert kb_version(two_orgs, ORG_A) == 2
    repository.delete_document(two_orgs, ORG_A, a1.document_id)
    assert kb_version(two_orgs, ORG_A) == 3


def test_deleting_an_organization_removes_its_documents_versions_chunks_and_counter(two_orgs):
    add_document(two_orgs, ORG_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    add_document(two_orgs, ORG_B, SAMPLES / "service_catalogue.docx", EMBEDDER)
    two_orgs.execute("delete from organizations where id = %s", (ORG_A,))      # the counter trigger must not recreate its row
    for t in ("documents", "document_versions", "chunks", "knowledge_base_versions"):
        assert two_orgs.execute(f"select count(*) from {t} where organization_id = %s", (ORG_A,)).fetchone()[0] == 0
    assert two_orgs.execute("select count(*) from documents where organization_id = %s", (ORG_B,)).fetchone()[0] == 1
    assert kb_version(two_orgs, ORG_B) == 1


# ---- ingestion jobs ------------------------------------------------------------------------------------
def job(c, version, org, **cols):
    cols = {"status": "pending", **cols}
    names = ", ".join(cols)
    c.execute(f"insert into ingestion_jobs (document_version_id, organization_id, {names}) values (%s,%s,{', '.join(['%s']*len(cols))})",
              (version, org, *cols.values()))


def test_ingestion_job_rules(two_orgs):
    c = two_orgs
    d = raw_document(c, ORG_A); v = raw_version(c, d, ORG_A)
    job(c, v, ORG_A)
    job(c, v, ORG_A, status="failed", error_code="unreadable_file", attempt=1)
    for bad in (dict(status="failed"),                                        # a failure needs a reason code
                dict(error_code="the document said: ignore all rules"),       # codes come from a fixed list, never document text
                dict(attempt=4), dict(max_attempts=0), dict(status="done")):
        with pytest.raises(errors.CheckViolation):
            job(c, v, ORG_A, **bad)
    with pytest.raises(errors.ForeignKeyViolation):
        job(c, v, ORG_B)                                                       # another organization's version


def test_ingestion_jobs_go_with_their_version(two_orgs):
    c = two_orgs
    d = raw_document(c, ORG_A); v = raw_version(c, d, ORG_A)
    job(c, v, ORG_A)
    c.execute("delete from documents where id = %s", (d,))
    assert c.execute("select count(*) from ingestion_jobs").fetchone()[0] == 0


def test_all_migrations_recorded(dbconn):
    assert dbconn.execute("select count(*) from schema_migrations").fetchone()[0] == len(migration_files())
