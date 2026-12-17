"""Print how each sample document was split. Run from the project root:

    python scripts/inspect_chunks.py                       (summary table)
    python scripts/inspect_chunks.py pricing_and_terms.pdf  (also show that file's chunks)

Only use --show style output on fictional sample data, never on private documents.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.services.ingestion import ingest_directory  # noqa: E402

docs = ingest_directory(ROOT / "data" / "sample_docs")
print(f"{'file':44} {'type':5} {'pages':>5} {'chunks':>6} {'avg len':>7} {'max len':>7}")
for d in docs:
    lengths = [len(c.text) for c in d.chunks]
    print(f"{d.name:44} {d.file_type:5} {len(d.pages):>5} {len(d.chunks):>6} "
          f"{sum(lengths) // len(lengths):>7} {max(lengths):>7}")
print(f"\nTotal: {len(docs)} documents, {sum(len(d.chunks) for d in docs)} chunks")

for name in sys.argv[1:]:
    doc = next((d for d in docs if d.name == name), None)
    if doc is None:
        print(f"\nNo such document: {name}")
        continue
    for c in doc.chunks:
        print(f"\n--- {c.chunk_id} | page {c.page_number} | {len(c.text)} chars ---\n{c.text}")