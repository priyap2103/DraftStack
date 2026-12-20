# DraftStack

AI-powered proposal workspace for digital agencies. Upload past proposals and pricing documents, enter a client brief, and get a structured, source-grounded proposal draft that a human reviews and approves.

> **Status:** Phase 0 complete (project skeleton and health endpoint). Features are added phase by phase.
> **Data note:** All sample data in this project is fictional.

## Planned architecture
FastAPI backend, Supabase PostgreSQL with pgvector, sentence-transformers embeddings (384 dimensions), Gemini behind a provider interface, Streamlit frontend that calls the API only.

## Run locally (Windows PowerShell)
From the project root:

```powershell
cd backend
python -m venv ..\.venv
..\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy ..\.env.example ..\.env
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000/health and http://127.0.0.1:8000/docs.

## Run tests
```powershell
cd backend
pytest -v
```

## Project layout
```
backend/app/     main.py, config.py, routes/, services/, ai/, database/
backend/tests/   pytest tests
frontend/        Streamlit app (later phase)
data/sample_docs fictional agency documents (Phase 1)
eval/            evaluation datasets and results (later phases)
```

## Phase 1: regenerate the fictional documents
Run from the project root (the folder containing `backend` and `scripts`), with the venv active:
```powershell
python scripts\generate_knowledge_base.py
cd backend
pytest -v
```

## Phase 2: see how documents are split
From the project root with the venv active:
```powershell
python scripts\inspect_chunks.py
python scripts\inspect_chunks.py pricing_and_terms.pdf   # also print that file's chunks
cd backend
pytest -v
```

## Phase 3: database and embeddings
Needs a Supabase project with pgvector on, and `DATABASE_URL` in `backend\.env` (never commit it).
From the project root with the venv active:
```powershell
pip install -r backend\requirements.txt
python scripts\check_db.py --fake-embedder     # database check only, fast
pip install -r backend\requirements-ml.txt     # large download (PyTorch)
python scripts\check_db.py --wipe              # real model; --wipe replaces the fake vectors
cd backend
pytest -v                                      # database tests are skipped unless TEST_DATABASE_URL is set
```

## Phase 4: retrieval and evaluation
From the project root with the venv active (the 12 sample documents must be stored with the REAL model first):
```powershell
python scripts\check_db.py --wipe      # only if you stored fake vectors before
python scripts\run_eval.py             # asks 40 questions, prints Hit@4, Precision@4, Recall@4 and MRR
cd backend
pytest -v
```
Results are saved in `eval\results\`. Add this line to `.gitignore` so fake runs are never committed:
`eval/results/FAKE-*`

## Phase 5: generate a checked proposal
Needs `ANTHROPIC_API_KEY=` in `backend\.env` (never commit it) and the 12 sample documents stored with the real model.
From the project root with the venv active:
```powershell
pip install -r backend\requirements.txt      # adds anthropic (Claude) and google-genai (optional)
python scripts\check_db.py --wipe            # only if the sample documents are not stored yet
python scripts\check_llm.py                  # one real Gemini call, then the guardrail checks
pytest -q
```

## Phase 6: evaluate the whole pipeline
From the project root with the venv active:
```powershell
python eval\run_eval.py            # deterministic layer: no network, no key, about 2 seconds
python eval\run_eval.py --live     # also runs all briefs through the real model (needs the sample documents stored and a working key)
python eval\run_eval.py --report   # only rebuild eval\results.md
cd backend
pytest -q
```
Results are saved in `eval\results\` and summarised in `eval\results.md`. The briefs are in `eval\briefs.json` (all fictional). `scripts\run_eval.py` is the separate retrieval-only evaluation from Phase 4.

## Database (phase DB-1)
Identity and tenancy tables (profiles, organizations, memberships, invitations). See `docs/DATABASE.md`.
From the project root with the venv active:
```powershell
python scripts\check_db.py     # applies migrations 003 and 004 to the database in DATABASE_URL (additive), then the smoke test
pytest -q                      # database tests run only if TEST_DATABASE_URL is set; otherwise they are skipped
```

## Security setup for the database (phase DB-4, do this once)
The running application uses a restricted database role, not the owner. From the project root, venv active:
1. Put `APP_DATABASE_URL=postgresql://draftstack_app.YOURPROJECTREF:A_LONG_PASSWORD@HOST:5432/postgres` in `backend\.env` (same host as `DATABASE_URL`; letters and digits only in the password; never paste it in chat or commit it).
2. `python scripts\setup_app_role.py` creates the role if missing, sets the password from that line, applies `backend\sql\grant_app_role.sql` and tests a real login. It prints no secrets and is safe to repeat.
(The SQL Editor route, with a copy of `create_app_role.sql`, still works but copying the password by hand is error-prone.)
Details and limits: `docs\DATABASE.md`, section 5.

## Database performance check (phase DB-5)
`python scripts\db_benchmark.py` measures vector search on synthetic data in a throw-away schema. Set `TEST_DATABASE_URL` to a test database
first (never your real Supabase project). Results and what they mean: `docs\DB_PERFORMANCE.md`. Security checklist: `docs\SECURITY_REVIEW.md`.

## API (phase 7)
Endpoints, login rules and limits: `docs\API.md` (plain-language explanation of how it all works: `docs\UNDERSTANDING.md`). To run it you need, in `backend\.env`: `DATABASE_URL` (migrations), `APP_DATABASE_URL` (the restricted role, see the DB-4 section),
`SUPABASE_URL` (and `SUPABASE_JWT_SECRET` only if your project still uses the old shared secret), and your LLM key.
```powershell
# from the project root, venv active
pip install -r backend\requirements.txt
cd backend
uvicorn app.main:app --reload       # then open http://127.0.0.1:8000/docs (development only)
```
```powershell
# from the project root
pytest -q                           # database tests run only if TEST_DATABASE_URL is set
```
