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


class ScriptedLLM:
    """A fake language model for tests: returns the prepared answers in order and records what it was asked."""
    model_name = "scripted-fake-llm"

    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.calls: list[tuple[str, str]] = []  # (system, prompt)

    def generate(self, system: str, prompt: str) -> str:
        self.calls.append((system, prompt))
        if not self.answers:
            raise AssertionError("The fake LLM was called more often than the test expected.")
        return self.answers.pop(0)
