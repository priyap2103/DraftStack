"""The use case: file on disk -> ingest -> embed -> store. One function, easy to explain."""
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import psycopg

from app.ai.embeddings import EmbeddingProvider
from app.database import repository
from app.services.embedding_text import DEFAULT_RECIPE, embedding_texts
from app.services.ingestion import ingest_file


class EmbeddingModelMismatch(Exception):
    """The file is already stored, but with vectors from a different embedding model or recipe.

    Vectors from different models cannot be compared, so mixing them would make search
    silently wrong. The caller must delete the old copy and add the file again.
    """


@dataclass(frozen=True)
class AddResult:
    document_id: UUID
    name: str
    chunk_count: int
    created: bool  # False means "you already stored this exact file", nothing was added


def add_document(conn: psycopg.Connection, organization_id: UUID, path: Path, embedder: EmbeddingProvider,
                 recipe: str = DEFAULT_RECIPE) -> AddResult:
    doc = ingest_file(path)
    # Check for a duplicate BEFORE embedding, because embedding is the slow, costly step.
    existing = repository.find_document_by_hash(conn, organization_id, doc.document_hash)
    if existing:
        if existing.embedding_model != embedder.model_name or existing.embedding_recipe != recipe:
            raise EmbeddingModelMismatch(
                f"{existing.name} is already stored with model '{existing.embedding_model}' and recipe "
                f"'{existing.embedding_recipe}', not '{embedder.model_name}' / '{recipe}'. "
                f"Delete it and add it again to re-embed.")
        return AddResult(existing.id, existing.name, existing.chunk_count, created=False)
    vectors = embedder.embed_documents(embedding_texts(doc, recipe))  # raises on an unknown recipe
    document_id, created = repository.save_document(conn, organization_id, doc, vectors, embedder.model_name, recipe)
    return AddResult(document_id, doc.name, len(doc.chunks), created)
