r"""Measure retrieval quality. Run from the project root, venv active:

    python scripts\run_eval.py                  real model (needs the 12 sample docs stored with that same model)
    python scripts\run_eval.py --fake-embedder  checks the pipeline only. The numbers are NOT meaningful.
    python scripts\run_eval.py --corpus real-world --questions eval\real_world_questions.json   another document set

It asks every question in eval\retrieval_questions.json, takes the top k chunks, and computes
Hit@k, Precision@k, Recall@k and MRR (see backend\app\services\evaluation.py for the definitions).
Results are saved in eval\results\ (a FAKE- prefix marks fake runs, which git ignores).
The saved file holds chunk ids, document names and distances, never document text.
Every number printed here is measured by this run. Nothing is estimated or typed in by hand.
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder  # noqa: E402
from app.config import SAMPLE_CORPUS, get_settings, owner_for_corpus  # noqa: E402
from app.database import repository  # noqa: E402
from app.database.connection import DatabaseConfigError, DatabaseConnectionError, connect  # noqa: E402
from app.services.evaluation import (GroundTruthError, aggregate, file_sha256, load_questions,  # noqa: E402
                                     score_question)
from app.services.retrieval import retrieve  # noqa: E402

QUESTIONS = ROOT / "eval" / "retrieval_questions.json"
RESULTS = ROOT / "eval" / "results"


def pct(x: float) -> str:
    return f"{x:.3f}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fake-embedder", action="store_true")
    parser.add_argument("--k", type=int, default=None, help="chunks to retrieve (default from settings, 4)")
    parser.add_argument("--no-save", action="store_true")
    parser.add_argument("--corpus", default=SAMPLE_CORPUS, help="which stored document set to search")
    parser.add_argument("--questions", type=Path, default=QUESTIONS, help="the questions file")
    args = parser.parse_args()
    k = args.k or get_settings().retrieval_top_k
    owner = owner_for_corpus(args.corpus)
    questions_path = args.questions if args.questions.is_absolute() else ROOT / args.questions

    try:
        questions = load_questions(questions_path)
        conn = connect()
    except (GroundTruthError, DatabaseConfigError, DatabaseConnectionError) as exc:
        print(f"FAIL: {exc}")
        return 1

    if args.fake_embedder:
        from tests.fakes import HashEmbedder
        embedder = HashEmbedder()
        print("Embedder: FAKE. These numbers say nothing about the real model.")
    else:
        embedder = SentenceTransformerEmbedder()
        print(f"Embedder: {embedder.model_name}")

    docs = repository.list_documents(conn, owner)
    models = {d.embedding_model for d in docs}
    recipes = {d.embedding_recipe for d in docs}
    if args.corpus == SAMPLE_CORPUS and len(docs) != 12:
        print(f"FAIL: expected the 12 sample documents, found {len(docs)}.\n"
              f"Fix: python scripts\\check_db.py {'--fake-embedder ' if args.fake_embedder else ''}--wipe")
        return 1
    if not docs or models != {embedder.model_name} or len(recipes) != 1:
        print(f"FAIL: corpus '{args.corpus}' must hold documents embedded with '{embedder.model_name}' and ONE recipe, "
              f"found {len(docs)} documents with models {sorted(models)} and recipes {sorted(recipes)}.\n"
              f"Fix: re-run check_db.py / ingest_folder.py with --wipe.")
        return 1
    stored = {d.name for d in docs}
    wanted = {ev.document for q in questions for g in q.groups for ev in g}
    if wanted - stored:
        print(f"FAIL: the questions expect documents that are not stored in corpus '{args.corpus}': {sorted(wanted - stored)}")
        return 1
    recipe = next(iter(recipes))
    print(f"Embedding recipe of the stored documents: {recipe}")
    longest = conn.execute("select max(length(text)), count(*) from chunks where owner_id = %s", (owner,)).fetchone()
    print(f"Stored chunks: {longest[1]}, longest {longest[0]} characters (setting now: {get_settings().chunk_size_chars} / {get_settings().chunk_overlap_chars})")

    rows, scored = [], []
    try:
        for q in questions:
            hits = retrieve(conn, owner, embedder, q.text, k)
            row = {"id": q.id, "type": q.type, "chunk_ids": [h.chunk_id for h in hits],
                   "documents": [h.document_name for h in hits], "distances": [round(h.distance, 4) for h in hits]}
            if q.in_scope:
                s = score_question([(h.document_name, h.text) for h in hits], q.groups, k)
                row.update(relevant=s.relevant_flags, first_relevant_rank=s.first_relevant_rank,
                           precision=s.precision, recall=s.recall, reciprocal_rank=s.reciprocal_rank)
                scored.append((q, s))
            rows.append(row)
    except EmbeddingError as exc:
        print(f"FAIL: {exc}")
        return 1

    # ---- report ---------------------------------------------------------------------------
    print(f"\nk = {k}   questions: {len(questions)} ({len(scored)} in scope, {len(questions) - len(scored)} out of scope)\n")
    print(f"{'id':5}{'type':17}{'1st relevant':>13}{'prec':>7}{'recall':>8}   question")
    text_by_id = {q.id: q.text for q in questions}
    for row in rows:
        if row["type"] == "out_of_scope":
            continue
        rank = row["first_relevant_rank"] or "-"
        print(f"{row['id']:5}{row['type']:17}{str(rank):>13}{row['precision']:>7.2f}{row['recall']:>8.2f}   {text_by_id[row['id']][:60]}")

    overall = aggregate([s for _, s in scored])
    by_type = {}
    for t in sorted({q.type for q, _ in scored}):
        by_type[t] = aggregate([s for q, s in scored if q.type == t])
    print(f"\n{'':17}{'n':>3}{'Hit@k':>8}{'Prec@k':>8}{'Recall@k':>10}{'MRR':>8}")
    for name, a in [*by_type.items(), ("ALL IN-SCOPE", overall)]:
        print(f"{name:17}{a['questions']:>3}{pct(a['hit']):>8}{pct(a['precision']):>8}{pct(a['recall']):>10}{pct(a['mrr']):>8}")

    failures = [(q, s) for q, s in scored if not s.hit]
    if failures:
        print(f"\nQuestions where NO relevant chunk was in the top {k}:")
        for q, s in failures:
            print(f"  {q.id} ({q.type}): {q.text}")

    top1_in = [r["distances"][0] for r in rows if r["type"] != "out_of_scope"]
    top1_out = [r["distances"][0] for r in rows if r["type"] == "out_of_scope"]
    dist = {"in_scope_top1_distance": {"min": min(top1_in), "mean": sum(top1_in) / len(top1_in), "max": max(top1_in)},
            "out_of_scope_top1_distance": {"min": min(top1_out), "mean": sum(top1_out) / len(top1_out), "max": max(top1_out)}}
    print("\nDistance of the closest chunk (lower = closer):")
    for name, d in dist.items():
        print(f"  {name:28} min {d['min']:.3f}   mean {d['mean']:.3f}   max {d['max']:.3f}")
    print("Out-of-scope questions have no right answer, so they are not scored. If their distances overlap the "
          "in-scope ones, a simple distance cut-off cannot tell them apart.")

    if not args.no_save:
        RESULTS.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", embedder.model_name).strip("-")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = RESULTS / f"{'FAKE-' if args.fake_embedder else ''}retrieval_{args.corpus}_{slug}_{recipe}_{stamp}.json"
        s = get_settings()
        path.write_text(json.dumps({
            "date": datetime.now().isoformat(timespec="seconds"), "embedding_model": embedder.model_name, "embedding_recipe": recipe, "corpus": args.corpus,
            "fake_embedder": args.fake_embedder, "k": k, "chunk_size_chars": s.chunk_size_chars,
            "chunk_overlap_chars": s.chunk_overlap_chars, "documents": len(docs),
            "questions_file_sha256": file_sha256(questions_path), "questions_total": len(questions),
            "questions_in_scope": len(scored), "overall": overall, "by_type": by_type,
            "closest_chunk_distance": dist, "per_question": rows}, indent=2), encoding="utf-8")
        print(f"\nSaved: {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
