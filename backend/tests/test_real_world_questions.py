"""The real-world question set must match the documents in data/real_docs. Skipped if you have not downloaded them."""
from pathlib import Path

import pytest

from app.services.evaluation import load_questions, matches
from app.services.ingestion import ingest_directory

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "data" / "real_docs"
pytestmark = pytest.mark.skipif(not any(DOCS.glob("github_*.txt")), reason="real documents not downloaded")

QUESTIONS = load_questions(ROOT / "eval" / "real_world_questions.json")


def test_every_expected_snippet_exists_in_its_document():
    chunks = [(d.name, c.text) for d in ingest_directory(DOCS) for c in d.chunks]
    for q in QUESTIONS:
        for group in q.groups:
            for ev in group:
                n = sum(matches(doc, text, ev) for doc, text in chunks)
                assert 1 <= n <= 4, f"{q.id}: '{ev.must_contain}' matches {n} chunks in {ev.document}"
