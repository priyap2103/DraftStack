"""All SQL for documents and chunks lives here.

Rules every function follows:
  * Every query is filtered by organization_id (the tenant).
    The old owner_id column is kept equal to it for now. We never trust the caller to have checked.
  * Values go in as %s parameters, never pasted into the SQL text (prevents SQL injection).
  * Document text is never logged.
"""
import math
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg

from app.config import get_settings
from app.services.models import IngestedDocument


@dataclass(frozen=True)
class DocumentRecord:
    id: UUID
    name: str
    file_type: str
    file_hash: str
    page_count: int
    chunk_count: int
    embedding_model: str
    created_at: datetime
    embedding_recipe: str


@dataclass(frozen=True)
class ChunkRecord:
    id: UUID
    chunk_id: str
    chunk_index: int
    page_number: int | None
    text: str


@dataclass(frozen=True)
class SearchHit:
    """One search result. `distance` is cosine distance: 0 = identical direction, 1 = unrelated, 2 = opposite.
    Lower is closer. It is NOT a percentage and is only comparable between results of the same model."""
    chunk_row_id: UUID
    document_id: UUID
    document_name: str
    chunk_id: str
    chunk_index: int
    page_number: int | None
    text: str
    distance: float


MAX_K = 20

_DOC_COLUMNS = ("id, name, file_type, file_hash, page_count, chunk_count, embedding_model, created_at,"
                " embedding_recipe")


def to_vector_literal(vector: list[float]) -> str:
    """Turn [0.1, 0.2] into the text '[0.1,0.2]', which Postgres casts to a pgvector value."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def _validate_vectors(vectors: list[list[float]], expected_count: int) -> None:
    dims = get_settings().embedding_dimensions
    if len(vectors) != expected_count:
        raise ValueError(f"Expected {expected_count} embeddings, got {len(vectors)}.")
    for v in vectors:
        if len(v) != dims:
            raise ValueError(f"Each embedding must have {dims} numbers, got {len(v)}.")
        if not all(math.isfinite(x) for x in v):
            raise ValueError("Embeddings must not contain NaN or infinity.")


def ensure_dev_workspace(conn: psycopg.Connection, organization_id: UUID) -> None:
    """DEVELOPMENT AND TESTS ONLY: make sure an organization with this id exists, so scripts and tests that use fixed fake
    ids can store documents. The real application creates organizations through create_organization() (phase DB-4),
    never through this function."""
    conn.execute(
        "insert into organizations (id, slug, name, settings)"
        " values (%s, 'dev-' || replace(%s::text, '-', ''), 'Development workspace', '{\"dev\": true}'::jsonb)"
        " on conflict (id) do nothing", (organization_id, organization_id))


def find_document_by_hash(conn: psycopg.Connection, organization_id: UUID, file_hash: str) -> DocumentRecord | None:
    row = conn.execute(
        f"select {_DOC_COLUMNS} from documents where organization_id = %s and file_hash = %s",
        (organization_id, file_hash)
    ).fetchone()
    return DocumentRecord(*row) if row else None


_MIME = {"pdf": "application/pdf", "txt": "text/plain",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def save_document(conn: psycopg.Connection, organization_id: UUID, doc: IngestedDocument,
                  vectors: list[list[float]], embedding_model: str,
                  embedding_recipe: str = "plain") -> tuple[UUID, bool]:
    """Store a document, its first version and its chunks in ONE transaction. Returns (document_id, created).

    created is False when this organization already stored the same file (same hash): nothing is added.
    If anything fails halfway, the whole transaction is rolled back, so there are no half-stored documents.
    """
    _validate_vectors(vectors, len(doc.chunks))
    with conn.transaction():
        row = conn.execute(
            "insert into documents (organization_id, owner_id, title, name, file_type, file_hash, page_count, chunk_count,"
            "                       embedding_model, embedding_recipe)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " on conflict (organization_id, file_hash) do nothing returning id",
            (organization_id, organization_id, doc.name, doc.name, doc.file_type, doc.document_hash, len(doc.pages),
             len(doc.chunks), embedding_model, embedding_recipe),
        ).fetchone()
        if row is None:  # duplicate
            existing = find_document_by_hash(conn, organization_id, doc.document_hash)
            return existing.id, False
        document_id = row[0]
        version_id = conn.execute(
            "insert into document_versions (document_id, organization_id, version_no, original_filename, mime_type, file_type,"
            "                               file_hash, page_count, chunk_count, embedding_model, embedding_recipe)"
            " values (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
            (document_id, organization_id, doc.name, _MIME[doc.file_type], doc.file_type, doc.document_hash,
             len(doc.pages), len(doc.chunks), embedding_model, embedding_recipe),
        ).fetchone()[0]
        conn.execute("update documents set current_version_id = %s where id = %s", (version_id, document_id))
        with conn.cursor() as cur:
            cur.executemany(
                "insert into chunks (document_id, document_version_id, organization_id, owner_id, chunk_id, chunk_index,"
                "                    page_number, text, embedding)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector)",
                [(document_id, version_id, organization_id, organization_id, c.chunk_id, c.chunk_index, c.page_number,
                  c.text, to_vector_literal(v)) for c, v in zip(doc.chunks, vectors)],
            )
    return document_id, True


def list_documents(conn: psycopg.Connection, organization_id: UUID) -> list[DocumentRecord]:
    rows = conn.execute(
        f"select {_DOC_COLUMNS} from documents where organization_id = %s order by created_at, name", (organization_id,)
    ).fetchall()
    return [DocumentRecord(*r) for r in rows]


def get_chunks(conn: psycopg.Connection, organization_id: UUID, document_id: UUID) -> list[ChunkRecord]:
    """Chunks of the document's CURRENT version."""
    rows = conn.execute(
        "select c.id, c.chunk_id, c.chunk_index, c.page_number, c.text from chunks c"
        " join documents d on d.id = c.document_id and d.organization_id = c.organization_id"
        "                  and d.current_version_id = c.document_version_id"
        " where c.organization_id = %s and c.document_id = %s order by c.chunk_index",
        (organization_id, document_id),
    ).fetchall()
    return [ChunkRecord(*r) for r in rows]


def count_chunks(conn: psycopg.Connection, organization_id: UUID) -> int:
    return conn.execute("select count(*) from chunks where organization_id = %s", (organization_id,)).fetchone()[0]


def delete_document(conn: psycopg.Connection, organization_id: UUID, document_id: UUID) -> bool:
    """Delete one document (its versions and chunks go with it). False if it does not exist or is not yours."""
    cur = conn.execute("delete from documents where id = %s and organization_id = %s", (document_id, organization_id))
    return cur.rowcount == 1


def search_chunks(conn: psycopg.Connection, organization_id: UUID, query_vector: list[float],
                  k: int = 4) -> list[SearchHit]:
    """The k chunks closest to the query vector (cosine distance), among THIS ORGANIZATION's chunks only,
    and only chunks of each document's current version.

    Ties are broken by chunk_id so the order is the same every time.
    """
    if not 1 <= k <= MAX_K:
        raise ValueError(f"k must be between 1 and {MAX_K}.")
    _validate_vectors([query_vector], 1)
    literal = to_vector_literal(query_vector)
    rows = conn.execute(
        "select c.id, c.document_id, d.name, c.chunk_id, c.chunk_index, c.page_number, c.text,"
        "       c.embedding <=> %s::vector as distance"
        " from chunks c join documents d on d.id = c.document_id and d.organization_id = c.organization_id"
        "                                and d.current_version_id = c.document_version_id"
        " where c.organization_id = %s"
        " order by distance, c.chunk_id limit %s",
        (literal, organization_id, k),
    ).fetchall()
    return [SearchHit(*r) for r in rows]
