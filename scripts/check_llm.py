r"""One real model call, end to end. Run from the project root, venv active:

    python scripts\check_llm.py                      uses a short FICTIONAL brief built into this file
    python scripts\check_llm.py --brief "your text"  uses your own brief (it is sent to Google, so keep it fictional)

It needs: the 12 sample documents stored (python scripts\check_db.py --wipe), and the API key for your provider in backend\.env (ANTHROPIC_API_KEY by default).
Steps: embed the brief -> retrieve the 4 closest chunks -> ask the model for a draft -> run the guardrails -> print.
It prints citations (document, page), prices and review flags. It never prints document text, the key or your brief.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder  # noqa: E402
from app.ai.llm import LLMError, active_key_name, make_provider  # noqa: E402
from app.config import DEV_OWNER_ID, get_settings  # noqa: E402
from app.database.connection import DatabaseConfigError, DatabaseConnectionError, connect  # noqa: E402
from app.services.proposal import InvalidBrief, generate_proposal  # noqa: E402
from app.services.retrieval import MAX_QUESTION_CHARS, InvalidQuestion, retrieve  # noqa: E402

DEMO_BRIEF = ("FICTIONAL brief. Sunrise Dental Clinic in Surat wants to rank higher on Google for 'dentist near me'. "
              "They need a one-time technical SEO audit and then a monthly SEO plan. They have no ad budget.")


def money(x) -> str:
    return f"INR {x:,.0f}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--brief", default=DEMO_BRIEF)
    args = parser.parse_args()
    settings = get_settings()
    key_name, key_set = active_key_name(settings)
    provider = make_provider(settings)
    print(f"Provider: {settings.llm_provider}   model: {provider.model_name}   {key_name} set: {key_set}")
    if not key_set:
        print(f"FAIL: {key_name} is missing in backend\\.env (add the line {key_name}=... and save).")
        return 1
    try:
        conn = connect()
        hits = retrieve(conn, DEV_OWNER_ID, SentenceTransformerEmbedder(), args.brief[:MAX_QUESTION_CHARS])
        print(f"Retrieved {len(hits)} chunks: " + ", ".join(f"C{i + 1}={h.document_name}" for i, h in enumerate(hits)))
        proposal = generate_proposal(args.brief, hits, provider)
    except (DatabaseConfigError, DatabaseConnectionError, EmbeddingError, InvalidQuestion, InvalidBrief, LLMError) as exc:
        print(f"FAIL: {exc}")
        return 1

    print(f"\nNeeds human review: {proposal.needs_review}")
    for note in proposal.notes:
        print(f"  note: {note}")
    print("\nPriced lines:")
    for line in proposal.line_items:
        src = f"{line.citation.document_name} p.{line.citation.page_number}" if line.citation else "no source"
        flag = "" if line.verified else f"   <-- REVIEW: {line.review_reason}"
        print(f"  {line.quantity} x {line.service:42} {line.price_display:>16} {line.billing:9} [{src}]{flag}")
    t = proposal.totals
    print(f"\nTotals (verified lines only): one-time {money(t.one_time)}, monthly {money(t.monthly)}, complete: {t.complete}")
    for title, items in (("Scope", proposal.scope), ("Assumptions", proposal.assumptions), ("Exclusions", proposal.exclusions),
                         ("Timeline", [proposal.timeline] if proposal.timeline else [])):
        print(f"\n{title}: {len(items)} item(s)")
        for item in items:
            cites = ", ".join(f"{c.document_name}" + (f" p.{c.page_number}" if c.page_number else "") for c in item.citations) or "NO SOURCE"
            print(f"  - {item.text[:90]}  [{cites}]" + ("   <-- REVIEW" if item.needs_review else ""))
    if proposal.open_questions:
        print("\nOpen questions:")
        for q in proposal.open_questions:
            print(f"  - {q}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
