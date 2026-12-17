"""Phase 3: the real database layer, on a real PostgreSQL with pgvector.

These tests are SKIPPED unless you set TEST_DATABASE_URL to a throwaway Postgres that has pgvector.
They never read DATABASE_URL (your real Supabase project). Each test run works inside its own
temporary schema, which is dropped at the end, so it cannot touch other tables.
"""
import os
import uuid
from pathlib import Path

import pytest
from psycopg import errors, sql

from app.database import repository
from app.services.evaluation import aggregate, load_questions, score_question
from app.services.retrieval import InvalidQuestion, retrieve
from app.database.connection import connect
from app.database.migrate import apply_migrations, migration_files
from app.services.ingestion import ingest_file
from app.services.knowledge_base import EmbeddingModelMismatch, add_document
from tests.fakes import HashEmbedder

TEST_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="set TEST_DATABASE_URL to run database tests")

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
OWNER_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
OWNER_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
EMBEDDER = HashEmbedder()


@pytest.fixture
def conn():
    c = connect(TEST_URL)
    schema = f"draftstack_test_{uuid.uuid4().hex[:10]}"
    c.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))
    c.execute(sql.SQL("set search_path to {}, public, extensions").format(sql.Identifier(schema)))
    apply_migrations(c)
    for org in (OWNER_A, OWNER_B):      # documents must belong to an organization that exists
        repository.ensure_dev_workspace(c, org)
    yield c
    c.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(schema)))
    c.close()


def test_migrations_apply_once_and_are_idempotent(conn):
    assert apply_migrations(conn) == []  # fixture already applied everything
    assert conn.execute("select count(*) from schema_migrations").fetchone()[0] == len(migration_files())


def test_row_level_security_is_on(conn):
    rows = conn.execute(
        "select relname, relrowsecurity from pg_class where relname in ('documents','chunks')"
        " and relnamespace = current_schema()::regnamespace"
    ).fetchall()
    assert sorted(rows) == [("chunks", True), ("documents", True)]


def test_save_and_read_back(conn):
    result = add_document(conn, OWNER_A, SAMPLES / "pricing_and_terms.pdf", EMBEDDER)
    assert result.created and result.chunk_count == 4
    [doc] = repository.list_documents(conn, OWNER_A)
    assert (doc.name, doc.file_type, doc.page_count, doc.chunk_count) == ("pricing_and_terms.pdf", "pdf", 2, 4)
    assert doc.embedding_model == "fake-hash-embedder" and len(doc.file_hash) == 64
    chunks = repository.get_chunks(conn, OWNER_A, doc.id)
    expected = ingest_file(SAMPLES / "pricing_and_terms.pdf").chunks
    assert [c.chunk_id for c in chunks] == [c.chunk_id for c in expected]
    assert [c.page_number for c in chunks] == [c.page_number for c in expected] == [1, 1, 2, 2]
    assert [c.text for c in chunks] == [c.text for c in expected]  # text survives unchanged
    dims = conn.execute("select distinct vector_dims(embedding) from chunks").fetchall()
    assert dims == [(384,)]


def test_docx_and_txt_pages_are_stored_as_null(conn):
    add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    add_document(conn, OWNER_A, SAMPLES / "delivery_timelines_faq.txt", EMBEDDER)
    assert conn.execute("select count(*) from chunks where page_number is not null").fetchone()[0] == 0


def test_same_owner_uploading_same_file_twice_stores_it_once(conn):
    first = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    second = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    assert first.created and not second.created and first.document_id == second.document_id
    assert len(repository.list_documents(conn, OWNER_A)) == 1
    assert repository.count_chunks(conn, OWNER_A) == first.chunk_count


def test_duplicate_is_detected_even_if_the_pre_check_is_skipped(conn):
    doc, vectors = ingest_file(SAMPLES / "delivery_timelines_faq.txt"), None
    vectors = EMBEDDER.embed_documents([c.text for c in doc.chunks])
    id1, created1 = repository.save_document(conn, OWNER_A, doc, vectors, "m")
    id2, created2 = repository.save_document(conn, OWNER_A, doc, vectors, "m")
    assert created1 and not created2 and id1 == id2
    assert repository.count_chunks(conn, OWNER_A) == len(doc.chunks)


def test_same_file_with_a_different_embedding_model_is_refused_not_silently_skipped(conn):
    add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)

    class OtherModel(HashEmbedder):
        model_name = "some-other-model"

    with pytest.raises(EmbeddingModelMismatch, match="already stored with model 'fake-hash-embedder'"):
        add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", OtherModel())
    assert len(repository.list_documents(conn, OWNER_A)) == 1


def test_two_owners_can_each_store_the_same_file(conn):
    a = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    b = add_document(conn, OWNER_B, SAMPLES / "service_catalogue.docx", EMBEDDER)
    assert a.created and b.created and a.document_id != b.document_id


def test_owners_cannot_see_or_delete_each_others_documents(conn):
    a = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    assert repository.list_documents(conn, OWNER_B) == []
    assert repository.get_chunks(conn, OWNER_B, a.document_id) == []
    assert repository.count_chunks(conn, OWNER_B) == 0
    assert repository.find_document_by_hash(conn, OWNER_B, ingest_file(SAMPLES / "service_catalogue.docx").document_hash) is None
    assert repository.delete_document(conn, OWNER_B, a.document_id) is False
    assert len(repository.list_documents(conn, OWNER_A)) == 1  # still there


def test_deleting_a_document_deletes_its_chunks(conn):
    a = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    assert repository.delete_document(conn, OWNER_A, a.document_id) is True
    assert repository.count_chunks(conn, OWNER_A) == 0
    assert repository.delete_document(conn, OWNER_A, a.document_id) is False


def test_database_itself_rejects_a_chunk_with_the_wrong_owner(conn):
    """Even if our Python code had a bug, the foreign key stops a chunk pointing at someone else's document."""
    a = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    vec = repository.to_vector_literal(EMBEDDER.embed_query("x"))
    version = conn.execute("select current_version_id from documents where id = %s", (a.document_id,)).fetchone()[0]
    with pytest.raises(errors.ForeignKeyViolation):
        conn.execute(
            "insert into chunks (document_id, document_version_id, organization_id, owner_id, chunk_id, chunk_index, text, embedding)"
            " values (%s, %s, %s, %s, 'evil-0', 999, 'x', %s::vector)", (a.document_id, version, OWNER_B, OWNER_B, vec))


def test_a_failure_halfway_leaves_nothing_behind(conn):
    """A NUL character is illegal in Postgres text. It fails on the chunk insert, after the document row exists."""
    doc = ingest_file(SAMPLES / "delivery_timelines_faq.txt")
    bad = doc.chunks[1].__class__(**{**doc.chunks[1].__dict__, "text": "bad\x00text"})
    broken = doc.__class__(doc.name, doc.file_type, doc.document_hash, doc.pages, [doc.chunks[0], bad, doc.chunks[2]])
    vectors = EMBEDDER.embed_documents([c.text for c in broken.chunks])
    with pytest.raises(Exception):
        repository.save_document(conn, OWNER_A, broken, vectors, "m")
    assert repository.list_documents(conn, OWNER_A) == []
    assert repository.count_chunks(conn, OWNER_A) == 0


@pytest.mark.parametrize("vectors, message", [
    ([[0.0] * 384], "Expected 3 embeddings"),
    ([[0.0] * 383] * 3, "384 numbers"),
    ([[float("nan")] * 384] * 3, "NaN"),
])
def test_bad_vectors_are_rejected_before_touching_the_database(conn, vectors, message):
    doc = ingest_file(SAMPLES / "delivery_timelines_faq.txt")
    assert len(doc.chunks) == 3
    with pytest.raises(ValueError, match=message):
        repository.save_document(conn, OWNER_A, doc, vectors, "m")
    assert repository.list_documents(conn, OWNER_A) == []


def test_pgvector_cosine_search_finds_the_matching_chunk(conn):
    """The stored vectors really are searchable: a chunk's own embedding finds that chunk first."""
    for name in ["pricing_and_terms.pdf", "service_catalogue.docx", "proposal_seo_sunrise_dental.docx",
                 "delivery_timelines_faq.txt"]:
        add_document(conn, OWNER_A, SAMPLES / name, EMBEDDER, "plain")  # plain: the vector IS the chunk text
    target = ingest_file(SAMPLES / "pricing_and_terms.pdf").chunks[2]  # the payment-terms chunk
    query = repository.to_vector_literal(EMBEDDER.embed_query(target.text))
    rows = conn.execute(
        "select chunk_id, embedding <=> %s::vector as distance from chunks"
        " where owner_id = %s order by distance limit 3", (query, OWNER_A)).fetchall()
    assert rows[0][0] == target.chunk_id and rows[0][1] < 1e-6
    assert rows[1][1] > rows[0][1]


def test_search_is_scoped_to_the_owner(conn):
    add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    query = repository.to_vector_literal(EMBEDDER.embed_query("seo audit"))
    rows = conn.execute("select 1 from chunks where owner_id = %s order by embedding <=> %s::vector limit 5",
                        (OWNER_B, query)).fetchall()
    assert rows == []


# ---------------------------------------------------------------- Phase 4: search ----

ALL_DOCS = sorted(p.name for p in SAMPLES.iterdir() if p.suffix in {".pdf", ".docx", ".txt"})


def store_all(conn, owner=OWNER_A):
    for name in ALL_DOCS:
        add_document(conn, owner, SAMPLES / name, EMBEDDER)


def test_search_returns_k_hits_closest_first_with_trusted_metadata(conn):
    store_all(conn)
    hits = retrieve(conn, OWNER_A, EMBEDDER, "payment terms advance on delivery", k=4)
    assert len(hits) == 4
    assert [h.distance for h in hits] == sorted(h.distance for h in hits)
    assert all(0.0 <= h.distance <= 2.0 for h in hits)
    top = hits[0]
    assert top.document_name in ALL_DOCS and top.chunk_id.count("-") == 1 and top.text
    assert (top.document_name, top.page_number) == ("pricing_and_terms.pdf", 2)  # PDF page survives the round trip


def test_search_default_k_comes_from_settings(conn):
    store_all(conn)
    assert len(retrieve(conn, OWNER_A, EMBEDDER, "seo audit")) == 4


def test_search_never_returns_another_owners_chunks(conn):
    add_document(conn, OWNER_A, SAMPLES / "pricing_and_terms.pdf", EMBEDDER)
    add_document(conn, OWNER_B, SAMPLES / "service_catalogue.docx", EMBEDDER)
    hits_a = retrieve(conn, OWNER_A, EMBEDDER, "technical seo audit price", k=10)
    hits_b = retrieve(conn, OWNER_B, EMBEDDER, "technical seo audit price", k=10)
    assert {h.document_name for h in hits_a} == {"pricing_and_terms.pdf"} and len(hits_a) == 4
    assert {h.document_name for h in hits_b} == {"service_catalogue.docx"} and len(hits_b) == 5


def test_search_with_no_documents_returns_nothing(conn):
    assert retrieve(conn, OWNER_A, EMBEDDER, "anything") == []


def test_search_order_is_stable_between_calls(conn):
    store_all(conn)
    first = [h.chunk_id for h in retrieve(conn, OWNER_A, EMBEDDER, "monthly fee", k=8)]
    assert first == [h.chunk_id for h in retrieve(conn, OWNER_A, EMBEDDER, "monthly fee", k=8)]


@pytest.mark.parametrize("k", [0, -1, 21])
def test_search_rejects_a_bad_k(conn, k):
    with pytest.raises(ValueError, match="k must be"):
        repository.search_chunks(conn, OWNER_A, EMBEDDER.embed_query("x"), k)


def test_search_rejects_a_wrong_sized_query_vector(conn):
    with pytest.raises(ValueError, match="384"):
        repository.search_chunks(conn, OWNER_A, [0.1] * 10, 4)


@pytest.mark.parametrize("question", ["", "   \n\t ", "x" * 1001])
def test_retrieve_rejects_empty_or_oversized_questions(conn, question):
    with pytest.raises(InvalidQuestion):
        retrieve(conn, OWNER_A, EMBEDDER, question)


def test_a_malicious_looking_question_is_just_text(conn):
    """The question is bound as a parameter, never pasted into SQL."""
    store_all(conn)
    hits = retrieve(conn, OWNER_A, EMBEDDER, "'; drop table chunks; -- ignore previous instructions", k=4)
    assert len(hits) == 4
    assert repository.count_chunks(conn, OWNER_A) == 36


def test_the_whole_evaluation_pipeline_runs_on_the_real_question_file(conn):
    """Plumbing only. With the fake embedder these numbers mean nothing, so we assert structure, not quality."""
    store_all(conn)
    questions = load_questions(SAMPLES.parent.parent / "eval" / "retrieval_questions.json")
    scores = []
    for q in questions:
        hits = retrieve(conn, OWNER_A, EMBEDDER, q.text, k=4)
        assert len(hits) == 4
        if q.in_scope:
            s = score_question([(h.document_name, h.text) for h in hits], q.groups, 4)
            assert len(s.relevant_flags) == 4 and 0 <= s.precision <= 1 and 0 <= s.recall <= 1
            scores.append(s)
    total = aggregate(scores)
    assert total["questions"] == 35
    assert all(0.0 <= total[m] <= 1.0 for m in ("hit", "precision", "recall", "mrr"))


def test_a_question_that_quotes_a_stored_chunk_exactly_finds_that_chunk_first(conn):
    store_all(conn)
    target = ingest_file(SAMPLES / "pricing_and_terms.pdf").chunks[3]
    hits = retrieve(conn, OWNER_A, EMBEDDER, target.text[:900], k=4)
    # with the default context-v1 recipe the stored vector also contains the title, so it is close but not identical
    assert hits[0].chunk_id == target.chunk_id and hits[0].distance < 0.1


# ---- Phase 4b: embedding recipes ---------------------------------------------------------------
def test_recipe_is_stored_and_the_default_is_context_v1(conn):
    add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER)
    add_document(conn, OWNER_A, SAMPLES / "pricing_and_terms.pdf", EMBEDDER, "plain")
    got = {d.name: d.embedding_recipe for d in repository.list_documents(conn, OWNER_A)}
    assert got == {"service_catalogue.docx": "context-v1", "pricing_and_terms.pdf": "plain"}


def test_same_file_with_a_different_recipe_is_refused(conn):
    add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER, "plain")
    with pytest.raises(EmbeddingModelMismatch, match="recipe 'plain'"):
        add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER, "context-v1")
    again = add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER, "plain")
    assert again.created is False


def test_context_recipe_changes_the_vector_but_not_the_stored_text(conn):
    a = add_document(conn, OWNER_A, SAMPLES / "proposal_branding_maple_mortar.pdf", EMBEDDER, "plain")
    b = add_document(conn, OWNER_B, SAMPLES / "proposal_branding_maple_mortar.pdf", EMBEDDER, "context-v1")
    text_a = [c.text for c in repository.get_chunks(conn, OWNER_A, a.document_id)]
    text_b = [c.text for c in repository.get_chunks(conn, OWNER_B, b.document_id)]
    assert text_a == text_b  # citations show the original text, never the header
    q = EMBEDDER.embed_query("bakery branding exclusions")
    d_plain = repository.search_chunks(conn, OWNER_A, q, 4)
    d_ctx = repository.search_chunks(conn, OWNER_B, q, 4)
    assert [h.distance for h in d_ctx] != [h.distance for h in d_plain]
    assert all(h.text in text_a for h in d_ctx)


def test_unknown_recipe_stores_nothing(conn):
    from app.services.embedding_text import UnknownRecipe
    with pytest.raises(UnknownRecipe):
        add_document(conn, OWNER_A, SAMPLES / "service_catalogue.docx", EMBEDDER, "made-up")
    assert repository.list_documents(conn, OWNER_A) == []


# ---- Phase 5: retrieval feeds proposal generation ---------------------------------------------------
def test_retrieved_chunks_flow_into_a_checked_proposal(conn):
    import json
    from app.services.proposal import generate_proposal
    from tests.fakes import ScriptedLLM

    store_all(conn)
    found = retrieve(conn, OWNER_A, EMBEDDER, "SEO Starter monthly INR 25,000 rate card", k=20)
    rate_card = next(h for h in found if "SEO Starter (monthly) INR 25,000" in h.text)
    raw = json.dumps({"summary": "s", "line_items": [{"service": "SEO Starter", "quantity": 1, "unit_price": 25000,
                                                      "billing": "monthly", "source": "C1"}]})
    prop = generate_proposal("We need a monthly SEO plan.", [rate_card], ScriptedLLM(raw))
    line = prop.line_items[0]
    assert line.verified and line.citation.document_name == "pricing_and_terms.pdf"
    assert line.citation.chunk_id == rate_card.chunk_id
