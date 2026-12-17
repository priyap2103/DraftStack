"""Turning text into vectors (embeddings).

EmbeddingProvider is a small interface. Today there is one real implementation
(a local sentence-transformers model). Hiding it behind an interface means tests can use a
fast fake, and we could swap in another model later without touching the rest of the code.

The heavy library (PyTorch) is imported lazily, only when the real model is first used.
"""
from typing import Protocol

from app.config import get_settings


class EmbeddingError(Exception):
    """Embedding failed. The message is safe to show (it never contains document text)."""


class EmbeddingProvider(Protocol):
    model_name: str
    dimensions: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:
    """all-MiniLM-L6-v2: 384 numbers per text, runs on CPU, no API key, nothing leaves your machine."""

    def __init__(self, model_name: str | None = None, dimensions: int | None = None,
                 batch_size: int = 32, model=None):
        settings = get_settings()
        self.model_name = model_name or settings.embedding_model_name
        self.dimensions = dimensions or settings.embedding_dimensions
        self.batch_size = batch_size
        self._model = model  # `model` lets tests pass in a stub instead of downloading the real one

    def _load(self):
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:
                raise EmbeddingError(
                    "sentence-transformers is not installed. Run: pip install -r requirements-ml.txt"
                ) from exc
            self._model = SentenceTransformer(self.model_name)  # first run downloads about 90 MB
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        # normalize_embeddings=True makes every vector length 1, so cosine distance behaves well.
        raw = self._load().encode(texts, batch_size=self.batch_size, normalize_embeddings=True,
                                  show_progress_bar=False)
        vectors = [[float(x) for x in row] for row in raw]
        if len(vectors) != len(texts):
            raise EmbeddingError("The model returned a different number of vectors than texts.")
        if any(len(v) != self.dimensions for v in vectors):
            raise EmbeddingError(f"Expected {self.dimensions} numbers per vector. Wrong model?")
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
