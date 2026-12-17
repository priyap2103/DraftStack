r"""Store every PDF/DOCX/TXT in a folder as one named test corpus. Run from the project root, venv active:

    python scripts\ingest_folder.py --folder data\real_docs --corpus real-world --recipe context-v1
    python scripts\ingest_folder.py --folder data\real_docs --corpus real-world --recipe context-v1 --wipe

A corpus is a separate fake owner, so these documents never mix with the 12 sample documents.
One bad file does not stop the others: it is reported and skipped. Document text is never printed.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder  # noqa: E402
from app.config import SAMPLE_CORPUS, get_settings, owner_for_corpus  # noqa: E402
from app.database import repository  # noqa: E402
from app.database.connection import DatabaseConfigError, DatabaseConnectionError, connect  # noqa: E402
from app.database.migrate import apply_migrations  # noqa: E402
from app.services.embedding_text import DEFAULT_RECIPE, RECIPES  # noqa: E402
from app.services.extraction import IngestionError  # noqa: E402
from app.services.knowledge_base import EmbeddingModelMismatch, add_document  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--corpus", required=True, help="name of the test corpus, e.g. real-world")
    parser.add_argument("--recipe", choices=RECIPES, default=DEFAULT_RECIPE)
    parser.add_argument("--wipe", action="store_true", help="delete this corpus's documents first")
    parser.add_argument("--fake-embedder", action="store_true")
    args = parser.parse_args()

    if args.corpus == SAMPLE_CORPUS:
        print(f"FAIL: '{SAMPLE_CORPUS}' is the 12 sample documents. Use scripts\\check_db.py for those.")
        return 1
    folder = args.folder if args.folder.is_absolute() else ROOT / args.folder
    files = sorted(p for p in folder.glob("*") if p.suffix.lower() in {".pdf", ".docx", ".txt"}) if folder.is_dir() else []
    if not files:
        print(f"FAIL: no PDF, DOCX or TXT files in {folder}")
        return 1
    try:
        conn = connect()
        apply_migrations(conn)
    except (DatabaseConfigError, DatabaseConnectionError) as exc:
        print(f"FAIL: {exc}")
        return 1
    owner = owner_for_corpus(args.corpus)
    repository.ensure_dev_workspace(conn, owner)   # development only: a fake workspace per test corpus
    if args.wipe:
        for d in repository.list_documents(conn, owner):
            repository.delete_document(conn, owner, d.id)
        print(f"Wiped corpus '{args.corpus}'.")

    if args.fake_embedder:
        sys.path.insert(0, str(ROOT / "backend"))
        from tests.fakes import HashEmbedder
        embedder = HashEmbedder()
        print("Embedder: FAKE (plumbing only)")
    else:
        embedder = SentenceTransformerEmbedder()
        print(f"Embedder: {embedder.model_name}")
    print(f"Corpus: {args.corpus}   recipe: {args.recipe}")
    print(f"Chunk size / overlap in effect: {get_settings().chunk_size_chars} / {get_settings().chunk_overlap_chars} characters")
    print()

    failed = 0
    for path in files:
        try:
            r = add_document(conn, owner, path, embedder, args.recipe)
            print(f"  {'stored ' if r.created else 'skipped'} {r.name:60} {r.chunk_count:4} chunks")
        except EmbeddingModelMismatch as exc:
            print(f"FAIL: {exc}\nFix: run again with --wipe.")
            return 1
        except EmbeddingError as exc:
            print(f"FAIL: {exc}")
            return 1
        except IngestionError as exc:
            failed += 1
            print(f"  FAILED  {path.name}: {exc}")
    docs = repository.list_documents(conn, owner)
    print(f"\nCorpus '{args.corpus}' now holds {len(docs)} documents, {repository.count_chunks(conn, owner)} chunks."
          + (f" {failed} file(s) could not be read." if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
