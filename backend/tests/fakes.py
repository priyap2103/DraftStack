"""A fast, deterministic fake embedder for tests. NOT semantic, only for testing plumbing.

It hashes each word to one of 384 slots (a "bag of words"), so texts that share words
get similar vectors. It needs no model download and no PyTorch.
"""
import hashlib
import math
import re


class HashEmbedder:
    model_name = "fake-hash-embedder"
    dimensions = 384

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            slot = int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dimensions
            vec[slot] += 1.0
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]
