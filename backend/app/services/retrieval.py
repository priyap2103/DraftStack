"""Retrieval: question text -> the most relevant stored chunks.

This is the "R" in RAG. It does NOT call an LLM. Phase 5 will put these chunks in a prompt.
The question is treated as untrusted user input: we limit its length and never log it.
"""
from uuid import UUID

import psycopg

from app.ai.embeddings import EmbeddingProvider
from app.config import get_settings
from app.database import repository
from app.database.repository import SearchHit

MAX_QUESTION_CHARS = 1000


class InvalidQuestion(ValueError):
    """The question is empty or too long. The message is safe to show."""


def retrieve(conn: psycopg.Connection, organization_id: UUID, embedder: EmbeddingProvider,
             question: str, k: int | None = None) -> list[SearchHit]:
    question = (question or "").strip()
    if not question:
        raise InvalidQuestion("The question is empty.")
    if len(question) > MAX_QUESTION_CHARS:
        raise InvalidQuestion(f"The question is too long (limit {MAX_QUESTION_CHARS} characters).")
    k = get_settings().retrieval_top_k if k is None else k
    return repository.search_chunks(conn, organization_id, embedder.embed_query(question), k)
