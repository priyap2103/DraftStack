"""Retrieval metrics: pure maths with no database and no model, so it is easy to test.

Vocabulary
  relevant chunk : a retrieved chunk that contains evidence for the answer (see matches())
  answer group   : one fact the answer needs. It lists acceptable places (any one is enough).
  k              : how many chunks were retrieved (4)

Metrics, per question (then averaged over the in-scope questions):
  Hit@k        1 if at least one relevant chunk is in the top k, else 0
  Precision@k  relevant chunks in the top k / k.
               NOTE: when only 1 or 2 chunks hold the answer, the best possible Precision@4
               is 0.25 or 0.5. So this number is naturally low. Judge it against that ceiling.
  Recall@k     answer groups found in the top k / answer groups the question needs
  MRR          1 / rank of the first relevant chunk (0 if none). Rank 1 -> 1.0, rank 2 -> 0.5, ...
"""
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

QUESTION_TYPES = {"price", "same_price_trap", "scope", "exclusion", "timeline", "policy",
                  "similar_work", "multi_fact", "out_of_scope"}


class GroundTruthError(Exception):
    """The questions file is invalid."""


@dataclass(frozen=True)
class Evidence:
    document: str
    must_contain: str


@dataclass(frozen=True)
class Question:
    id: str
    type: str
    text: str
    groups: list[list[Evidence]]   # empty for out_of_scope questions

    @property
    def in_scope(self) -> bool:
        return bool(self.groups)


@dataclass(frozen=True)
class QuestionScore:
    hit: bool
    precision: float
    recall: float
    reciprocal_rank: float
    first_relevant_rank: int | None
    relevant_flags: list[bool] = field(default_factory=list)  # one per retrieved chunk, in rank order


def normalise(text: str) -> str:
    """Lower-case and collapse all whitespace, so line breaks and spacing never decide a match."""
    return " ".join(text.lower().split())


def matches(document_name: str, chunk_text: str, evidence: Evidence) -> bool:
    return document_name == evidence.document and normalise(evidence.must_contain) in normalise(chunk_text)


def score_question(retrieved: list[tuple[str, str]], groups: list[list[Evidence]], k: int) -> QuestionScore:
    """retrieved: (document_name, chunk_text) pairs in rank order. Only the first k are used."""
    if not groups:
        raise ValueError("score_question needs at least one answer group (out_of_scope questions are not scored).")
    top = retrieved[:k]
    flags = [any(matches(doc, text, ev) for group in groups for ev in group) for doc, text in top]
    groups_found = sum(
        any(matches(doc, text, ev) for doc, text in top for ev in group) for group in groups)
    first = next((i for i, f in enumerate(flags, start=1) if f), None)
    return QuestionScore(
        hit=first is not None,
        precision=sum(flags) / k,            # always divided by k; a missing result counts as not relevant
        recall=groups_found / len(groups),
        reciprocal_rank=1 / first if first else 0.0,
        first_relevant_rank=first,
        relevant_flags=flags,
    )


def aggregate(scores: list[QuestionScore]) -> dict:
    """Average the per-question scores. Returns zeros for an empty list."""
    n = len(scores)
    if n == 0:
        return {"questions": 0, "hit": 0.0, "precision": 0.0, "recall": 0.0, "mrr": 0.0}
    return {
        "questions": n,
        "hit": sum(s.hit for s in scores) / n,
        "precision": sum(s.precision for s in scores) / n,
        "recall": sum(s.recall for s in scores) / n,
        "mrr": sum(s.reciprocal_rank for s in scores) / n,
    }


def load_questions(path: Path) -> list[Question]:
    """Read and validate the ground-truth file."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        questions = []
        for q in raw["questions"]:
            groups = [[Evidence(e["document"], e["must_contain"]) for e in group] for group in q["must_find"]]
            questions.append(Question(q["id"], q["type"], q["question"], groups))
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise GroundTruthError(f"Could not read the questions file: {type(exc).__name__}") from exc

    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise GroundTruthError("Question ids must be unique.")
    for q in questions:
        if q.type not in QUESTION_TYPES:
            raise GroundTruthError(f"{q.id}: unknown type '{q.type}'.")
        if not q.text.strip():
            raise GroundTruthError(f"{q.id}: empty question.")
        if q.type == "out_of_scope" and q.groups:
            raise GroundTruthError(f"{q.id}: out_of_scope questions must have no answer groups.")
        if q.type != "out_of_scope" and (not q.groups or any(not g for g in q.groups)):
            raise GroundTruthError(f"{q.id}: every in-scope question needs non-empty answer groups.")
    return questions


def file_sha256(path: Path) -> str:
    """Fingerprint of the questions file, saved with results so a result can be tied to its questions."""
    return hashlib.sha256(path.read_bytes()).hexdigest()
