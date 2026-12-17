# AgencyDesk: Development Notes

## Phase 3: Database and embeddings (code complete, Supabase run pending)
**Done**
- `migrations/001_init.sql` + `app/database/migrate.py` (applies each file once, records it in `schema_migrations`)
- Tables `documents` and `chunks` (`vector(384)` column, HNSW cosine index, `owner_id` on both)
- `app/database/connection.py` (`DATABASE_URL` is a `SecretStr`, never printed), `repository.py` (all SQL, every query filtered by owner)
- `app/ai/embeddings.py`: `EmbeddingProvider` interface + `SentenceTransformerEmbedder` (all-MiniLM-L6-v2, normalised)
- `app/services/knowledge_base.py`: `add_document` = ingest, check duplicate, embed, save
- `scripts/check_db.py`: connects, migrates, stores the 12 sample docs, prints counts, one similarity smoke test
- 39 new tests (116 pass without a database; 17 database tests run when `TEST_DATABASE_URL` is set)

**Verified (Linux)**
- Without a database: 116 passed, 17 skipped
- With a real PostgreSQL 16.15 + pgvector 0.8.7 (throwaway local server): 133 passed
- Broke the code on purpose three ways (owner filter removed, transaction removed, owner foreign key weakened). A test failed each time, then all passed after restoring
- `check_db.py --fake-embedder` ran twice against that server: first run stored 12 docs / 36 chunks / 384-wide vectors, second run skipped all as duplicates

**NOT verified**
- Not run on your Supabase project yet (needs your `check_db.py` run)
- The real all-MiniLM-L6-v2 model was never run: HuggingFace is blocked in my sandbox. `SentenceTransformerEmbedder` was tested only with stubs. Its calls (`encode(..., batch_size, normalize_embeddings, show_progress_bar)`) were checked against the sentence-transformers 6.3.0 source
- Not run on Windows

**Decisions**
- Tests never read `DATABASE_URL`. Database tests use `TEST_DATABASE_URL` and a temporary schema that is dropped afterwards
- Dropped the `pgvector` Python package: vectors go in as text cast with `%s::vector`. One dependency fewer
- RLS is ON for both tables with no policies, so Supabase's public API (anon key) can read nothing. The backend connects as the table owner (skips RLS) and filters by `owner_id` itself. Revisit in Phase 7
- A foreign key `(document_id, owner_id)` makes the database itself reject a chunk whose owner differs from its document's owner
- Same owner + same file hash = stored once. The same file with a different embedding model is REFUSED (`EmbeddingModelMismatch`), because mixed vectors would make search silently wrong
- Embedding input is the chunk text only (no document name prefix). Revisit if retrieval is weak
- Heavy ML dependencies live in `requirements-ml.txt`, so tests and the API do not need PyTorch

**Known issues / to do**
- `requirements-ml.txt` pins only `sentence-transformers==6.3.0`. Its dependencies (torch, transformers) are not pinned yet. Pin them from `pip freeze` after the first successful run on Windows
- No search function in the app yet (Phase 4). The smoke test uses raw SQL inside the script
- Assumption: Supabase's `postgres` role skips RLS (it owns the tables). `check_db.py` working proves it for your project

## Phase 2: Ingestion: extract and chunk (complete)
**Done**
- `services/extraction.py`: PDF/DOCX/TXT to pages of clean text. Allowlist of 3 types, 10 MB cap, 200-page PDF cap, safe errors that never include document text
- `services/chunking.py`: line-based packing, 800 chars, 150 overlap, never crosses a page, table rows never split
- `services/ingestion.py`: `ingest_file`, `ingest_directory`; sha256 file hash; chunk IDs like `3fa9c1d2e8b4-0007`
- `services/models.py`: frozen dataclasses `Page`, `Chunk`, `IngestedDocument`
- `scripts/inspect_chunks.py`: shows how each sample file was split
- Chunk size and overlap are settings in `config.py` (`chunk_size_chars`, `chunk_overlap_chars`)
- 35 new tests (14 chunking, 21 ingestion). Total 94.

**Verified:** 94 passed on Linux (Python 3.13.18) and on Windows (Python 3.12.4). I also broke the chunker on purpose (no overlap; no size limit) and the tests failed each time, then passed again after restoring it.

**Result on the 12 sample files:** 36 chunks, longest 782 chars, every price-table row whole inside one chunk.

**Bug found while checking:** PDF bullet glyphs extract as the invisible control character `\x7f`. `clean_text` now strips control characters, and a test covers it.

**Decisions**
- Character-based sizes (simple to explain). Token-based sizing is more precise but needs the tokenizer; revisit if retrieval quality is poor.
- A DOCX or TXT has no page numbers, so `page_number` is `None`. We never invent one. Citations for those show the document name only.
- Chunk ID = hash prefix + position, so the same file always gives the same IDs. Re-uploading an unchanged file can be detected by hash (Phase 3).
- Overlap works in whole lines. If the last line is longer than 150 chars, that boundary gets no overlap.

**Limits (not handled yet)**
- Scanned PDFs (images) give "No readable text". No OCR.
- Text order for multi-column PDFs depends on pypdf and may be wrong. Untested here.
- Nothing yet detects prompt-injection text inside documents. Phase 5/6 treat all chunk text as untrusted data in the prompt.

## Phase 1: Fictional knowledge base (complete)
**Done**
- `scripts/generate_knowledge_base.py`: one script, one `RATE_CARD` dict (the only place prices are typed)
- 12 documents in `data/sample_docs/`: 3 service docs (DOCX, PDF, TXT) and 9 proposals (3 DOCX, 3 PDF, 3 TXT) for a fictional agency, BrightPixel Digital
- `INDEX.md` (documents and retrieval topics) and `manifest.json` (used by tests)
- `backend/tests/test_sample_docs.py`: 57 tests

**What the tests check**
- every file opens and text extracts (PDF via pypdf, DOCX via python-docx, TXT)
- every file says it is fictional
- every `INR` amount is a rate-card price, the ad budget, or a computed total
- proposal totals recompute correctly; one-time and monthly totals stay separate
- each proposal has scope, timeline, assumptions, exclusions

**Verified:** 59 passed on Linux (Python 3.13.18) and on Windows (Python 3.12.4).

**Honest limits**
- The PDFs were text-extracted but not visually inspected. They are simple generated PDFs.
- The documents are small and clean. Real client documents are messier (scanned PDFs, tables), which Phase 2 does not handle yet.
- Two services share a price (SEO Starter and Brand Guidelines, INR 25,000) on purpose: a good retrieval test.

**Decisions**
- No bundle discounts, so bundle totals are always plain sums per billing type.
- Prices use the text `INR 1,10,000` (Indian grouping), not the rupee symbol, because it extracts reliably from PDFs.
- `data/sample_docs/` is committed. It is fictional, unlike the user documents that `.gitignore` excludes.

## Phase 0: Project initialization (complete)
**Done**
- Folder structure, virtual-environment instructions, pinned `requirements.txt`
- `config.py` reading settings from environment variables (pydantic-settings)
- FastAPI app with `GET /health`
- 2 pytest tests (health OK, unknown route 404)
- `.gitignore` (ignores `.env`), `.env.example`, README

**Verified (in a Linux environment with Python 3.12.3)**
- `pytest`: 2 passed, no warnings
- Live Uvicorn server: `/health` returned 200, unknown route returned 404
- `requirements.txt` installs and passes tests in a fresh virtual environment
- **Not yet verified:** a run on Windows/PowerShell with Python 3.12.4. Run the commands in the README and report any error.

## Decisions
1. **Simple layout** (`routes/`, `services/`, `ai/`, `database/`) instead of the full clean-architecture tree. Easier to build and to explain. Interfaces only where we really swap things (LLM, embeddings).
2. **Project name is `agencydesk`** everywhere (the reference tree said `draftstack`).
3. **Source references (planned):** retrieved chunks are labelled [C1], [C2] in the prompt, the model returns only labels, and the backend maps them to real document/page/chunk IDs. The model never writes IDs.
4. **Auth (planned):** one `get_current_user` dependency returning a fixed dev user until Phase 7, then replaced by Supabase auth.
5. **RLS (open question, decide in Phase 7):** a direct Postgres connection bypasses Row-Level Security. Backend ownership checks on every query are mandatory regardless.
6. **`httpx2`** is pinned instead of `httpx` because Starlette's test client deprecates plain `httpx`.

## Dependencies added
psycopg[binary] 3.3.10 (Phase 3), sentence-transformers 6.3.0 in requirements-ml.txt (Phase 3, not installed by requirements.txt); fastapi 0.168.0, uvicorn 0.57.0, pydantic 2.14.4, pydantic-settings 2.16.4, pytest 9.2.0, httpx2 2.18.1; Phase 1 adds python-docx 1.2.0, pypdf 7.4.0, reportlab 5.1.3

## Known issues
None.

## Next phase prerequisites (Phase 4: retrieval)
No new accounts. Needs Phase 3 run successfully on Supabase with the real model (`check_db.py` prints PASS), so the 12 documents are embedded. Phase 4 adds a search function (top 4 chunks by cosine distance, owner-filtered) and the evaluation questions for Hit@4, Precision@4, Recall@4 and MRR.
