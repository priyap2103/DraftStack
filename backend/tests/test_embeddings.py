"""Phase 3: the embedding wrapper, tested with stubs (no model download, no PyTorch)."""
import math
import sys

import pytest

from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder
from tests.fakes import HashEmbedder


class StubModel:
    """Pretends to be a SentenceTransformer. Records how it was called."""

    def __init__(self, dims=384, rows=None):
        self.dims, self.rows, self.calls = dims, rows, []

    def encode(self, texts, **kwargs):
        self.calls.append(kwargs)
        n = len(texts) if self.rows is None else self.rows
        return [[0.5] * self.dims for _ in range(n)]


def test_embedder_returns_one_vector_per_text_as_plain_floats():
    out = SentenceTransformerEmbedder(model=StubModel()).embed_documents(["a", "b", "c"])
    assert len(out) == 3 and all(len(v) == 384 for v in out)
    assert all(type(x) is float for x in out[0])


def test_embedder_asks_model_for_normalised_vectors():
    stub = StubModel()
    SentenceTransformerEmbedder(model=stub).embed_documents(["a"])
    assert stub.calls[0]["normalize_embeddings"] is True


def test_empty_input_does_not_call_the_model():
    stub = StubModel()
    assert SentenceTransformerEmbedder(model=stub).embed_documents([]) == []
    assert stub.calls == []


def test_wrong_dimension_is_rejected():
    with pytest.raises(EmbeddingError, match="384"):
        SentenceTransformerEmbedder(model=StubModel(dims=768)).embed_documents(["a"])


def test_wrong_vector_count_is_rejected():
    with pytest.raises(EmbeddingError, match="different number"):
        SentenceTransformerEmbedder(model=StubModel(rows=1)).embed_documents(["a", "b"])


def test_embed_query_returns_a_single_vector():
    assert len(SentenceTransformerEmbedder(model=StubModel()).embed_query("hello")) == 384


def test_missing_library_gives_a_helpful_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)  # makes `import` fail
    with pytest.raises(EmbeddingError, match="requirements-ml.txt"):
        SentenceTransformerEmbedder().embed_documents(["a"])


def test_defaults_come_from_settings():
    e = SentenceTransformerEmbedder(model=StubModel())
    assert e.model_name == "sentence-transformers/all-MiniLM-L6-v2" and e.dimensions == 384


# ---- the fake used by the other tests: check it behaves sensibly -------------

def test_hash_embedder_is_deterministic_normalised_and_384_wide():
    e = HashEmbedder()
    a, b = e.embed_query("technical seo audit"), e.embed_query("technical seo audit")
    assert a == b and len(a) == 384
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-9)


def test_hash_embedder_similar_texts_are_closer_than_unrelated_ones():
    e = HashEmbedder()
    dot = lambda u, v: sum(x * y for x, y in zip(u, v))
    q = e.embed_query("seo audit price")
    assert dot(q, e.embed_query("price of the seo audit")) > dot(q, e.embed_query("logo and brand colours"))
