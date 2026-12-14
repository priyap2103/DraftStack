# AgencyDesk: Development Notes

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
fastapi 0.168.0, uvicorn 0.57.0, pydantic 2.14.4, pydantic-settings 2.16.4, pytest 9.2.0, httpx2 2.18.1

## Known issues
None.

## Next phase prerequisites (Phase 1)
No new tools needed. Phase 1 creates the fictional BrightPixel Digital documents (PDF, DOCX, TXT). That may add `reportlab` and `python-docx` for generating files.
