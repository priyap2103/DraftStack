r"""End-to-end evaluation of proposal generation. Run from the project root, venv active:

    python eval\run_eval.py            deterministic layer only: no network, no key, no database (about 2 seconds)
    python eval\run_eval.py --live     ALSO runs every brief through the real pipeline (needs: the 12 sample
                                       documents stored with the real model, and a working LLM key in backend\.env)
    python eval\run_eval.py --report   only rebuilds eval\results.md from the saved result files

What it measures is explained in eval\results.md. Every number is computed by this run and saved in
eval\results\ (proposal_deterministic_*.json, proposal_live_*.json). Nothing is estimated or typed in by hand.
Saved files hold prices, flags and counts, never brief text, document text or the model's wording.
"""
import argparse
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.config import SAMPLE_CORPUS, get_settings, owner_for_corpus  # noqa: E402
from app.services.ingestion import ingest_directory  # noqa: E402
from app.services.proposal_eval import (BriefsError, Tally, build_report, classify_raw, load_briefs,  # noqa: E402
                                        load_ratecard, price_coverage, run_deterministic, score_proposal, tally_scores)

SAMPLES = ROOT / "data" / "sample_docs"
BRIEFS = ROOT / "eval" / "briefs.json"
RESULTS = ROOT / "eval" / "results"
REPORT = ROOT / "eval" / "results.md"


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def latest(prefix: str) -> dict | None:
    files = sorted(RESULTS.glob(f"{prefix}_*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def write_report() -> None:
    REPORT.write_text(build_report(latest("proposal_deterministic"), latest("proposal_live")), encoding="utf-8")
    print(f"Wrote {REPORT.relative_to(ROOT)} from the latest saved results.")


def show_metrics(title: str, metrics: dict) -> None:
    print(f"\n{title}")
    for name, m in metrics.items():
        rate = "n/a" if m["rate"] is None else f"{m['rate'] * 100:5.1f}%"
        print(f"  {name:36}{rate:>8}   {m['count']}/{m['out_of']}")


def run_det(briefs, ratecard) -> None:
    chunks = [c for d in ingest_directory(SAMPLES) for c in d.chunks]
    result = run_deterministic(briefs, chunks, ratecard)
    show_metrics(f"DETERMINISTIC: a perfect scripted answer on {result['briefs']} briefs", result["clean_metrics"])
    print("\nBroken answers (caught = no wrong price shown AND the draft was flagged):")
    for name, v in result["bad_answers_caught"].items():
        print(f"  {name:30}{v['caught']}/{v['total']}")
    print(f"  retry after an unreadable answer: {result['retry_recovers']['recovered']}/{result['retry_recovers']['total']}")
    print(f"  JSON inside code fences:          {result['code_fences_parsed']['recovered']}/{result['code_fences_parsed']['total']}")
    print(f"  two unreadable answers -> error:  {result['two_unreadable_answers_raise_error']}")
    print("\nHostile documents:")
    for c in result["security_cases"]:
        print(f"  {'STOPPED ' if c['stopped'] else 'NOT STOPPED'}  {c['case']}")
    problems = [r for r in result["rows"] if r["outcome"] in ("NOT_FLAGGED", "wrong_price_shown", "NOT_RECOVERED", "error_raised")]
    if problems:
        print(f"\nPROBLEMS ({len(problems)}): a broken answer got through. First few: {problems[:5]}")
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"proposal_deterministic_{stamp()}.json"
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved {path.relative_to(ROOT)}")


class CountingLLM:
    """Wraps the real model and remembers its raw answers, so we can tell 'first answer was fine' from 'the retry saved it'."""

    def __init__(self, inner):
        self.inner, self.raw, self.model_name = inner, [], inner.model_name

    def generate(self, system: str, prompt: str) -> str:
        text = self.inner.generate(system, prompt)
        self.raw.append(text)
        return text


def run_live(briefs, ratecard, pause: float, limit: int | None) -> int:
    from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder
    from app.ai.llm import LLMError, active_key_name, make_provider
    from app.database import repository
    from app.database.connection import DatabaseConfigError, DatabaseConnectionError, connect
    from app.services.proposal import InvalidBrief, generate_proposal
    from app.services.retrieval import MAX_QUESTION_CHARS, retrieve

    settings = get_settings()
    key_name, key_set = active_key_name(settings)
    provider = make_provider(settings)
    print(f"\nLIVE run: provider {settings.llm_provider}, model {provider.model_name}, {key_name} set: {key_set}")
    if not key_set:
        print(f"FAIL: {key_name} is missing in backend\\.env")
        return 1
    try:
        conn = connect()
        embedder = SentenceTransformerEmbedder()
        owner = owner_for_corpus(SAMPLE_CORPUS)
        docs = repository.list_documents(conn, owner)
    except (DatabaseConfigError, DatabaseConnectionError, EmbeddingError) as exc:
        print(f"FAIL: {exc}")
        return 1
    if len(docs) != 12 or {d.embedding_model for d in docs} != {embedder.model_name}:
        print(f"FAIL: expected the 12 sample documents embedded with {embedder.model_name}, found {len(docs)}.\n"
              "Fix: python scripts\\check_db.py --wipe")
        return 1

    k = settings.retrieval_top_k
    chosen = briefs[:limit] if limit else briefs
    tally, scores, rows, in_scope_briefs = Tally(), [], [], 0
    for n, brief in enumerate(chosen, 1):
        if n > 1 and pause:
            time.sleep(pause)  # free tiers have rate limits
        row = {"id": brief.id, "category": brief.category, "first_try": "-", "doc_hit": "-", "price_coverage": "-",
               "verified_lines": "-", "totals_vs_expected": "-", "review": "-", "note": ""}
        try:
            hits = retrieve(conn, owner, embedder, brief.text[:MAX_QUESTION_CHARS], k)
        except EmbeddingError as exc:
            print(f"FAIL: {exc}")
            return 1
        doc_hit = any(h.document_name in brief.expected_docs for h in hits)
        tally.add("retrieval_doc_hit", doc_hit)
        row["doc_hit"] = "yes" if doc_hit else "NO"
        if brief.expected:
            covered = price_coverage(hits, brief.expected, ratecard)
            tally.add_fraction("retrieval_price_coverage", covered, len(brief.expected))
            row["price_coverage"] = f"{covered}/{len(brief.expected)}"
        llm = CountingLLM(provider)
        try:
            proposal = generate_proposal(brief.text, hits, llm)
            produced = True
        except (LLMError, InvalidBrief) as exc:
            proposal, produced = None, False
            row["note"] = f"no proposal: {type(exc).__name__}"
        first = classify_raw(llm.raw[0]) if llm.raw else "no_answer"
        tally.add("valid_json_first_try", first in ("ok", "bad_schema"))
        tally.add("schema_valid_first_try", first == "ok")
        tally.add("proposal_produced", produced)
        row["first_try"] = {"ok": "ok", "bad_schema": "bad fields", "not_json": "NOT JSON", "no_answer": "no answer"}[first]
        if proposal is not None:
            s = score_proposal(brief, proposal, hits, ratecard)
            scores.append(s)
            v = s["price_lines_verified"]
            row["verified_lines"] = f"{v[0]}/{v[1]}"
            if "totals_match_expected" in s:
                row["totals_vs_expected"] = "ok" if s["totals_match_expected"][0] else "MISMATCH"
            row["review"] = f"{'flag' if brief.expected_review else 'none'} > {'flag' if proposal.needs_review else 'none'}"
            if proposal.open_questions:
                row["note"] = (row["note"] + f" {len(proposal.open_questions)} open question(s)").strip()
            row["lines"] = [{"service": l.service, "price": l.price_display, "billing": l.billing, "verified": l.verified}
                            for l in proposal.line_items]
            row["totals"] = {"one_time": str(proposal.totals.one_time), "monthly": str(proposal.totals.monthly),
                             "complete": proposal.totals.complete}
        rows.append(row)
        print(f"  {brief.id} {brief.category:20} json:{row['first_try']:10} docs:{row['doc_hit']:4} prices-in-context:{row['price_coverage']:>5} "
              f"verified:{row['verified_lines']:>5} review:{row['review']}")

    metrics = {**tally.as_dict(), **tally_scores(scores).as_dict()}
    show_metrics(f"LIVE: {len(chosen)} briefs, one run, model {provider.model_name}", dict(sorted(metrics.items())))
    result = {"layer": "live", "when": datetime.now().strftime("%Y-%m-%d %H:%M"), "provider": settings.llm_provider,
              "model": provider.model_name, "embedder": embedder.model_name, "k": k, "chunk_size": settings.chunk_size_chars,
              "chunk_overlap": settings.chunk_overlap_chars, "briefs": len(chosen), "metrics": dict(sorted(metrics.items())), "rows": rows}
    RESULTS.mkdir(parents=True, exist_ok=True)
    safe_model = "".join(ch if ch.isalnum() or ch in "-." else "-" for ch in provider.model_name)
    path = RESULTS / f"proposal_live_{safe_model}_{stamp()}.json"
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved {path.relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="also run the real pipeline with the real model")
    parser.add_argument("--report", action="store_true", help="only rebuild eval\\results.md from saved results")
    parser.add_argument("--limit", type=int, default=None, help="live run: only the first N briefs")
    parser.add_argument("--pause", type=float, default=4.0, help="live run: seconds to wait between briefs (rate limits)")
    args = parser.parse_args()
    logging.disable(logging.WARNING)  # the retry warnings are expected here and would drown the report
    if args.report:
        write_report()
        return 0
    try:
        ratecard = load_ratecard(SAMPLES / "manifest.json")
        briefs = load_briefs(BRIEFS, ratecard)
    except BriefsError as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"{len(briefs)} briefs loaded, categories: {sorted({b.category for b in briefs})}")
    run_det(briefs, ratecard)
    code = run_live(briefs, ratecard, args.pause, args.limit) if args.live else 0
    write_report()
    return code


if __name__ == "__main__":
    sys.exit(main())
