"""All SQL for documents and chunks lives here.

Rules every function follows:
  * Every query is filtered by owner_id. We never trust the caller to have checked.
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


def find_document_by_hash(conn: psycopg.Connection, owner_id: UUID, file_hash: str) -> DocumentRecord | None:
    row = conn.execute(
        f"select {_DOC_COLUMNS} from documents where owner_id = %s and file_hash = %s", (owner_id, file_hash)
    ).fetchone()
    return DocumentRecord(*row) if row else None


def save_document(conn: psycopg.Connection, owner_id: UUID, doc: IngestedDocument,
                  vectors: list[list[float]], embedding_model: str,
                  embedding_recipe: str = "plain") -> tuple[UUID, bool]:
    """Store a document and its chunks in ONE transaction. Returns (document_id, created).

    created is False when this owner already stored the same file (same hash): nothing is added.
    If anything fails halfway, the whole transaction is rolled back, so there are no half-stored documents.
    """
    _validate_vectors(vectors, len(doc.chunks))
    with conn.transaction():
        row = conn.execute(
            "insert into documents (owner_id, name, file_type, file_hash, page_count, chunk_count, embedding_model,"
            "                       embedding_recipe)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s)"
            " on conflict (owner_id, file_hash) do nothing returning id",
            (owner_id, doc.name, doc.file_type, doc.document_hash, len(doc.pages), len(doc.chunks), embedding_model,
             embedding_recipe),
        ).fetchone()
        if row is None:  # duplicate
            existing = find_document_by_hash(conn, owner_id, doc.document_hash)
            return existing.id, False
        document_id = row[0]
        with conn.cursor() as cur:
            cur.executemany(
                "insert into chunks (document_id, owner_id, chunk_id, chunk_index, page_number, text, embedding)"
                " values (%s, %s, %s, %s, %s, %s, %s::vector)",
                [(document_id, owner_id, c.chunk_id, c.chunk_index, c.page_number, c.text, to_vector_literal(v))
                 for c, v in zip(doc.chunks, vectors)],
            )
    return document_id, True


def list_documents(conn: psycopg.Connection, owner_id: UUID) -> list[DocumentRecord]:
    rows = conn.execute(
        f"select {_DOC_COLUMNS} from documents where owner_id = %s order by created_at, name", (owner_id,)
    ).fetchall()
    return [DocumentRecord(*r) for r in rows]


def get_chunks(conn: psycopg.Connection, owner_id: UUID, document_id: UUID) -> list[ChunkRecord]:
    rows = conn.execute(
        "select id, chunk_id, chunk_index, page_number, text from chunks"
        " where owner_id = %s and document_id = %s order by chunk_index",
        (owner_id, document_id),
    ).fetchall()
    return [ChunkRecord(*r) for r in rows]


def count_chunks(conn: psycopg.Connection, owner_id: UUID) -> int:
    return conn.execute("select count(*) from chunks where owner_id = %s", (owner_id,)).fetchone()[0]


def delete_document(conn: psycopg.Connection, owner_id: UUID, document_id: UUID) -> bool:
    """Delete one document (its chunks go with it). False if it does not exist or is not yours."""
    cur = conn.execute("delete from documents where id = %s and owner_id = %s", (document_id, owner_id))
    return cur.rowcount == 1


def search_chunks(conn: psycopg.Connection, owner_id: UUID, query_vector: list[float], k: int = 4) -> list[SearchHit]:
    """The k chunks closest to the query vector (cosine distance), among THIS OWNER's chunks only.

    Ties are broken by chunk_id so the order is the same every time.
    """
    if not 1 <= k <= MAX_K:
        raise ValueError(f"k must be between 1 and {MAX_K}.")
    _validate_vectors([query_vector], 1)
    literal = to_vector_literal(query_vector)
    rows = conn.execute(
        "select c.id, c.document_id, d.name, c.chunk_id, c.chunk_index, c.page_number, c.text,"
        "       c.embedding <=> %s::vector as distance"
        " from chunks c join documents d on d.id = c.document_id and d.owner_id = c.owner_id"
        " where c.owner_id = %s"
        " order by distance, c.chunk_id limit %s",
        (literal, owner_id, k),
    ).fetchall()
    return [SearchHit(*r) for r in rows]
