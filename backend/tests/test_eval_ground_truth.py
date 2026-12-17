"""Phase 4: is the real question file itself correct? No database or model needed.

A question whose expected text does not exist in the documents could never be answered, and would
quietly lower every score. These tests catch that.
"""
from collections import Counter
from pathlib import Path

import pytest

from app.services.evaluation import QUESTION_TYPES, load_questions, matches
from app.services.ingestion import ingest_directory

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = load_questions(ROOT / "eval" / "retrieval_questions.json")
IN_SCOPE = [q for q in QUESTIONS if q.in_scope]
CHUNKS = [(d.name, c.text) for d in ingest_directory(ROOT / "data" / "sample_docs") for c in d.chunks]


def test_size_and_coverage_of_the_question_set():
    assert len(QUESTIONS) == 40
    types = Counter(q.type for q in QUESTIONS)
    assert set(types) == QUESTION_TYPES, "every question type should be represented"
    assert types["out_of_scope"] == 5 and len(IN_SCOPE) == 35


def test_question_texts_are_unique():
    texts = [q.text.lower() for q in QUESTIONS]
    assert len(texts) == len(set(texts))


@pytest.mark.parametrize("q", IN_SCOPE, ids=lambda q: q.id)
def test_every_expected_snippet_exists_in_its_document(q):
    for group in q.groups:
        for ev in group:
            assert any(matches(doc, text, ev) for doc, text in CHUNKS), f"{q.id}: '{ev.must_contain}' not found in {ev.document}"


@pytest.mark.parametrize("q", IN_SCOPE, ids=lambda q: q.id)
def test_every_answer_group_can_be_found_by_some_chunk(q):
    for group in q.groups:
        assert any(matches(doc, text, ev) for doc, text in CHUNKS for ev in group)


def test_the_price_snippets_are_specific_enough_not_to_match_everything():
    """A snippet that matched most chunks would make every question look easy."""
    for q in IN_SCOPE:
        relevant = sum(any(matches(d, t, ev) for g in q.groups for ev in g) for d, t in CHUNKS)
        assert relevant <= 6, f"{q.id} matches {relevant} of {len(CHUNKS)} chunks, which is too generous"


def test_out_of_scope_questions_really_are_not_answerable_by_a_price_snippet():
    """None of the out-of-scope topics should appear as a priced service in the rate card."""
    rate_card = " ".join(t for d, t in CHUNKS if d == "pricing_and_terms.pdf").lower()
    for word in ["video production", "mobile app", "free trial", "mumbai"]:
        assert word not in rate_card
