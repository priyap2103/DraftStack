r"""Do our chunks fit inside the embedding model's reading limit? Run from the project root, venv active:

    python scripts\check_token_lengths.py

all-MiniLM-L6-v2 reads at most 256 tokens (word pieces). Anything after that is silently ignored, so a
chunk longer than that is only partly "seen" by the search. This script measures our 12 sample documents
with the model's own tokenizer, for both embedding recipes. It needs no database and prints no document text.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.ai.embeddings import EmbeddingError, SentenceTransformerEmbedder  # noqa: E402
from app.services.embedding_text import RECIPES, embedding_texts, token_lengths  # noqa: E402
from app.services.ingestion import ingest_file  # noqa: E402

SAMPLES = ROOT / "data" / "sample_docs"


def main() -> int:
    embedder = SentenceTransformerEmbedder()
    try:
        model = embedder._load()
    except EmbeddingError as exc:
        print(f"FAIL: {exc}")
        return 1
    limit = model.max_seq_length
    docs = [ingest_file(p) for p in sorted(SAMPLES.iterdir()) if p.suffix.lower() in {".pdf", ".docx", ".txt"}]
    print(f"Model reads at most {limit} tokens per text. {len(docs)} documents.\n")
    for recipe in RECIPES:
        rows = []
        for d in docs:
            for chunk, n in zip(d.chunks, token_lengths(model.tokenizer, embedding_texts(d, recipe))):
                rows.append((n, d.name, chunk.chunk_index))
        lengths = [r[0] for r in rows]
        over = [r for r in rows if r[0] > limit]
        print(f"recipe {recipe}: {len(rows)} chunks, tokens min {min(lengths)}, "
              f"mean {sum(lengths) / len(lengths):.0f}, max {max(lengths)}, "
              f"{len(over)} chunk(s) over the limit")
        for n, name, idx in sorted(over, reverse=True):
            print(f"    {name} chunk {idx}: {n} tokens ({n - limit} ignored)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
