r"""Check the database and embeddings end to end. Run from the project root, venv active:

    python scripts\check_db.py                  full check with the real embedding model
    python scripts\check_db.py --fake-embedder  database check only (no model download, no PyTorch)
    python scripts\check_db.py --wipe           first delete the dev user's stored documents
    python scripts\check_db.py --wipe --recipe context-v1   embed "document title + chunk" (see embedding_text.py)

What it does: connect -> apply migrations -> ingest + embed + store the 12 FICTIONAL sample
documents -> print row counts -> run one similarity query as a smoke test.
It uses DATABASE_URL from backend\.env and never prints it. It only writes to the `documents` and
`chunks` tables (and `schema_migrations`), always as the fixed development user.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder  # noqa: E402
from app.config import DEV_OWNER_ID, get_settings  # noqa: E402
from app.database import repository  # noqa: E402
from app.database.connection import DatabaseConfigError, DatabaseConnectionError, connect  # noqa: E402
from app.database.migrate import apply_migrations  # noqa: E402
from app.services.embedding_text import DEFAULT_RECIPE, RECIPES  # noqa: E402
from app.services.extraction import IngestionError  # noqa: E402
from app.services.knowledge_base import EmbeddingModelMismatch, add_document  # noqa: E402

SAMPLES = ROOT / "data" / "sample_docs"
QUESTION = "How much does a technical SEO audit cost?"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fake-embedder", action="store_true", help="use a fast fake instead of the real model")
    parser.add_argument("--wipe", action="store_true", help="delete the dev user's documents first")
    parser.add_argument("--recipe", choices=RECIPES, default=DEFAULT_RECIPE, help="what text is embedded for each chunk")
    args = parser.parse_args()

    try:
        conn = connect()
    except (DatabaseConfigError, DatabaseConnectionError) as exc:
        print(f"FAIL: {exc}")
        return 1

    version = conn.execute("select version()").fetchone()[0].split(",")[0]
    print(f"Connected: {version}")
    applied = apply_migrations(conn)
    print(f"Migrations applied now: {applied or 'none (already up to date)'}")
    ext = conn.execute("select extversion from pg_extension where extname = 'vector'").fetchone()
    print(f"pgvector extension: {'version ' + ext[0] if ext else 'NOT INSTALLED (enable it in Database > Extensions)'}")

    repository.ensure_dev_workspace(conn, DEV_OWNER_ID)   # development only: the fixed fake dev user's workspace

    if args.wipe:
        for d in repository.list_documents(conn, DEV_OWNER_ID):
            repository.delete_document(conn, DEV_OWNER_ID, d.id)
        print("Wiped the dev user's documents.")

    if args.fake_embedder:
        sys.path.insert(0, str(ROOT / "backend"))
        from tests.fakes import HashEmbedder
        embedder = HashEmbedder()
        print("Embedder: FAKE (the similarity ranking below is NOT meaningful)")
    else:
        embedder = SentenceTransformerEmbedder()
        print(f"Embedder: {embedder.model_name} (first run downloads about 90 MB, please wait)")
    print(f"Embedding recipe: {args.recipe}")
    print(f"Chunk size / overlap in effect: {get_settings().chunk_size_chars} / {get_settings().chunk_overlap_chars} characters")

    try:
        for path in sorted(SAMPLES.iterdir()):
            if path.suffix.lower() in {".pdf", ".docx", ".txt"}:
                r = add_document(conn, DEV_OWNER_ID, path, embedder, args.recipe)
                print(f"  {'stored ' if r.created else 'skipped'} {r.name:44} {r.chunk_count} chunks")
    except EmbeddingModelMismatch as exc:
        print(f"FAIL: {exc}\nFix: run again with --wipe (it deletes the dev user's documents and re-embeds them).")
        return 1
    except (EmbeddingError, IngestionError) as exc:
        print(f"FAIL: {exc}")
        return 1

    docs = repository.list_documents(conn, DEV_OWNER_ID)
    total = repository.count_chunks(conn, DEV_OWNER_ID)
    dims = conn.execute("select distinct vector_dims(embedding) from chunks where owner_id = %s",
                        (DEV_OWNER_ID,)).fetchall()
    print(f"\nStored for the dev user: {len(docs)} documents, {total} chunks, vector sizes {[d[0] for d in dims]}")

    try:
        query = repository.to_vector_literal(embedder.embed_query(QUESTION))
    except EmbeddingError as exc:
        print(f"FAIL: {exc}")
        return 1
    rows = conn.execute(
        "select d.name, c.page_number, c.chunk_id, c.embedding <=> %s::vector as distance"
        " from chunks c join documents d on d.id = c.document_id and d.owner_id = c.owner_id"
        " where c.owner_id = %s order by distance limit 3", (query, DEV_OWNER_ID)).fetchall()
    print(f'\nSmoke test, nearest 3 chunks to: "{QUESTION}"')
    for name, page, chunk_id, dist in rows:
        print(f"  distance {dist:.3f}  {name}  page {page}  {chunk_id}")
    ok = len(docs) == 12 and total == 36 and [d[0] for d in dims] == [get_settings().embedding_dimensions]
    print("\nPASS" if ok else "\nCHECK: expected 12 documents, 36 chunks, 384-wide vectors")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
