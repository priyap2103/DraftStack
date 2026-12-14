# AgencyDesk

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
