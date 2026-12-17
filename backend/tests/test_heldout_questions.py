"""The second question set (eval/heldout_questions.json) must be correct and must not repeat the first."""
from pathlib import Path

import pytest

from app.services.evaluation import load_questions, matches
from app.services.ingestion import ingest_directory

ROOT = Path(__file__).resolve().parents[2]
MAIN = load_questions(ROOT / "eval" / "retrieval_questions.json")
HELD = load_questions(ROOT / "eval" / "heldout_questions.json")
CHUNKS = [(d.name, c.text) for d in ingest_directory(ROOT / "data" / "sample_docs") for c in d.chunks]


def test_ids_and_texts_do_not_overlap_with_the_main_set():
    assert not {q.id for q in MAIN} & {q.id for q in HELD}
    assert not {q.text.lower() for q in MAIN} & {q.text.lower() for q in HELD}


@pytest.mark.parametrize("q", [q for q in HELD if q.in_scope], ids=lambda q: q.id)
def test_every_expected_snippet_exists_and_is_specific(q):
    for group in q.groups:
        for ev in group:
            assert any(matches(d, t, ev) for d, t in CHUNKS), f"{q.id}: '{ev.must_contain}' not in {ev.document}"
    relevant = sum(any(matches(d, t, ev) for g in q.groups for ev in g) for d, t in CHUNKS)
    assert relevant <= 4, f"{q.id} matches {relevant} chunks, too generous"


def test_the_set_has_in_scope_and_out_of_scope_questions():
    assert len(HELD) == 10 and sum(not q.in_scope for q in HELD) == 1
