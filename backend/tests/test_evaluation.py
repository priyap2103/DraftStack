"""Phase 4: the metric maths, on tiny hand-made examples where the right answer is obvious."""
import json
from pathlib import Path

import pytest

from app.services.evaluation import (Evidence, GroundTruthError, QuestionScore, aggregate, load_questions,
                                     matches, normalise, score_question)

A = Evidence("a.pdf", "price is INR 100")
B = Evidence("b.txt", "notice is 30 days")


def chunks(*pairs):
    return list(pairs)


def test_normalise_ignores_case_and_whitespace():
    assert normalise("  Price\n is   INR\t100 ") == "price is inr 100"


def test_matches_needs_same_document_and_text():
    assert matches("a.pdf", "The PRICE is\nINR 100 per month", A)
    assert not matches("other.pdf", "price is INR 100", A)      # right text, wrong document
    assert not matches("a.pdf", "price is INR 200", A)          # right document, wrong text


def test_relevant_chunk_at_rank_one():
    s = score_question(chunks(("a.pdf", "price is INR 100"), ("x", "n"), ("y", "n"), ("z", "n")), [[A]], k=4)
    assert (s.hit, s.precision, s.recall, s.reciprocal_rank, s.first_relevant_rank) == (True, 0.25, 1.0, 1.0, 1)
    assert s.relevant_flags == [True, False, False, False]


def test_relevant_chunk_at_rank_three_gives_reciprocal_rank_one_third():
    s = score_question(chunks(("x", "n"), ("y", "n"), ("a.pdf", "price is INR 100"), ("z", "n")), [[A]], k=4)
    assert s.first_relevant_rank == 3 and s.reciprocal_rank == pytest.approx(1 / 3)


def test_nothing_relevant_scores_zero_everywhere():
    s = score_question(chunks(("x", "n"), ("y", "n")), [[A]], k=4)
    assert (s.hit, s.precision, s.recall, s.reciprocal_rank, s.first_relevant_rank) == (False, 0.0, 0.0, 0.0, None)


def test_relevant_chunk_outside_top_k_is_ignored():
    s = score_question(chunks(("x", "n"), ("y", "n"), ("a.pdf", "price is INR 100")), [[A]], k=2)
    assert not s.hit and s.reciprocal_rank == 0.0


def test_precision_counts_every_relevant_chunk_and_divides_by_k():
    two = chunks(("a.pdf", "price is INR 100"), ("a.pdf", "price is INR 100 again"), ("x", "n"), ("y", "n"))
    assert score_question(two, [[A]], k=4).precision == 0.5


def test_fewer_results_than_k_still_divides_by_k():
    assert score_question(chunks(("a.pdf", "price is INR 100")), [[A]], k=4).precision == 0.25


def test_recall_with_two_answer_groups():
    one_found = score_question(chunks(("a.pdf", "price is INR 100"), ("x", "n")), [[A], [B]], k=4)
    both_found = score_question(chunks(("a.pdf", "price is INR 100"), ("b.txt", "the notice is 30 days")), [[A], [B]], k=4)
    assert one_found.recall == 0.5 and both_found.recall == 1.0


def test_any_one_place_in_a_group_is_enough():
    alt = Evidence("c.docx", "costs INR 100")
    s = score_question(chunks(("c.docx", "It costs INR 100 a month")), [[A, alt]], k=4)
    assert s.recall == 1.0 and s.hit


def test_questions_without_groups_cannot_be_scored():
    with pytest.raises(ValueError):
        score_question(chunks(("x", "n")), [], k=4)


def test_aggregate_averages_and_handles_empty():
    hit = QuestionScore(True, 0.5, 1.0, 1.0, 1, [True])
    miss = QuestionScore(False, 0.0, 0.0, 0.0, None, [False])
    assert aggregate([hit, miss]) == {"questions": 2, "hit": 0.5, "precision": 0.25, "recall": 0.5, "mrr": 0.5}
    assert aggregate([])["questions"] == 0


# ---- loading and validating the questions file ----------------------------

def write(tmp_path, questions):
    p = tmp_path / "q.json"
    p.write_text(json.dumps({"questions": questions}), encoding="utf-8")
    return p


def good(**over):
    q = {"id": "q1", "type": "price", "question": "How much?",
         "must_find": [[{"document": "a.pdf", "must_contain": "INR 100"}]]}
    return {**q, **over}


def test_loader_accepts_a_valid_file(tmp_path):
    [q] = load_questions(write(tmp_path, [good()]))
    assert q.id == "q1" and q.in_scope and q.groups[0][0] == Evidence("a.pdf", "INR 100")


@pytest.mark.parametrize("bad", [
    [good(), good()],                                          # duplicate ids
    [good(type="nonsense")],                                   # unknown type
    [good(must_find=[])],                                      # in-scope question without an answer
    [good(must_find=[[]])],                                    # empty group
    [good(type="out_of_scope")],                               # out_of_scope must have no groups
    [good(question="  ")],                                     # blank question
])
def test_loader_rejects_invalid_files(tmp_path, bad):
    with pytest.raises(GroundTruthError):
        load_questions(write(tmp_path, bad))


def test_loader_rejects_a_missing_or_broken_file(tmp_path):
    with pytest.raises(GroundTruthError):
        load_questions(tmp_path / "nope.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    with pytest.raises(GroundTruthError):
        load_questions(broken)
