# DraftStack database

Status: **phases DB-1 and DB-2 of 5 are done** (identity and tenancy; documents and knowledge base). Later phases add their sections. Everything below says what was
actually tested and what was not. The full design (all tables, the deferred ones and the reasons) is in `docs/DB-0-design.md`,
which was the approved plan; this file describes what exists.

## 1. Overview

PostgreSQL 17 (Supabase) with pgvector. Plain SQL migration files in `backend/migrations/`, applied in order by
`backend/app/database/migrate.py` and recorded in `schema_migrations`. Data access is psycopg 3 and explicit SQL
(`backend/app/database/repository.py`). No ORM, no Alembic (decision D1, see NOTES.md).

The product is multi-tenant: an organization (an agency workspace) owns all business data. A person (profile) may belong to
several organizations through memberships.

## 2. ER diagram (what exists after DB-1)

```mermaid
erDiagram
    profiles ||--o{ organization_memberships : "belongs via"
    organizations ||--o{ organization_memberships : has
    organizations ||--o{ invitations : issues
    profiles ||--o{ invitations : "invited_by (set null)"
    organizations ||--o{ documents : owns
    organizations ||--|| knowledge_base_versions : "counter"
    documents ||--|{ document_versions : "has versions"
    documents }o--|| document_versions : "current_version_id"
    document_versions ||--o{ chunks : contains
    documents ||--o{ chunks : "same document"
    document_versions ||--o{ ingestion_jobs : "processed by"
```
`documents.owner_id` and `chunks.owner_id` still exist and are held equal to `organization_id` by a temporary check (see section 4).

## 3. Data dictionary (DB-1 and DB-2 tables)

| Table | Columns (key points) | Rules enforced by the database |
|---|---|---|
| `profiles` | `id` (= Supabase Auth user id), `email`, `display_name`, `status`, timestamps | email lower-case, valid shape, unique; name 1 to 100 chars; status active / suspended / deleted. No passwords. No foreign key to `auth.users`. |
| `organizations` | `id`, `slug`, `name`, `plan`, `status`, `settings jsonb`, timestamps | slug `^[a-z0-9][a-z0-9-]{2,39}$` and unique; plan free / pro / team; settings must be a JSON object. |
| `organization_memberships` | `(organization_id, user_id)` primary key, `role`, `status`, `joined_at` | role owner / admin / manager / member; status active / invited / removed; cascades from organization and profile; **an organization that has an active owner can never lose its last one** (deferred constraint trigger). |
| `invitations` | `id`, `organization_id`, `email`, `role`, `token_hash`, `status`, `invited_by`, `expires_at` | role can never be owner; only the sha256 hash of the token is stored; one pending invitation per e-mail per organization; must expire after creation; deleting the inviter keeps the invitation. |

| `documents` (extended) | + `organization_id`, `title`, `created_by`, `status`, `current_version_id` | organization must exist (cascade); `unique (organization_id, file_hash)`; `status` active / archived / deleted; the current version must belong to the same organization (composite foreign key, deferred). |
| `document_versions` | `document_id`, `organization_id`, `version_no`, `original_filename`, `mime_type`, `file_type`, `file_size`, `storage_path`, `file_hash`, `page_count`, `chunk_count`, `embedding_model`, `embedding_recipe`, `uploaded_by`, `processing_status` | composite FK to the document's organization; `file_size <= 5 MB`; a completed version must have pages, chunks and an embedding model; one file hash per organization; version numbers unique per document. `file_size` and `storage_path` are NULL for documents stored before DB-2 (the original file is not kept). |
| `chunks` (extended) | + `organization_id`, `document_version_id`, `token_count`, `service_type` | composite FKs to the document and to the version, both in the same organization. `token_count` and `service_type` exist but **nothing fills them yet**. |
| `ingestion_jobs` | `document_version_id`, `organization_id`, `status`, `attempt`, `max_attempts`, `error_code`, timestamps | `attempt <= max_attempts`; a failed job needs an `error_code` from a fixed list (never text from a document). **Nothing writes to this table yet**; storing a document is still one synchronous step. It exists for the API phase. |
| `knowledge_base_versions` | `organization_id` (primary key), `version`, `updated_at` | a trigger raises the counter whenever a document version is added or removed; deleting an organization removes its counter. Proposals will record it. |

Shared: `touch_updated_at()` keeps `updated_at` correct on `profiles` and `organizations`.

## 4. Multi-tenant design

- Every tenant table will carry `organization_id`, and children use composite foreign keys `(parent_id, organization_id)` so a child can
  never point at another organization's parent (pattern already proven on `chunks`).
- **Legacy data** (migration 004): each distinct existing `owner_id` becomes an organization with the same uuid, named
  "Legacy workspace", with `settings.legacy = true` and no members (those owners were fake dev users).
- **Documents (DB-2):** `organization_id` is filled from `owner_id`, so existing rows stay valid. Both columns are kept equal by the
  temporary check `documents_org_equals_owner_tmp` (and `chunks_org_equals_owner_tmp`). Removing `owner_id` and these checks is the later
  "contract" step (migration 009) and needs your approval; it is not part of DB-2. The repository now filters by `organization_id`.
- **Versions:** each stored document has version 1. `search_chunks` and `get_chunks` use only chunks of the document's **current** version, so
  old versions can never surface in a proposal. Nothing creates version 2 yet; the database supports it and tests cover it with SQL.
- **Development workspaces:** scripts and tests use fixed fake ids, so `repository.ensure_dev_workspace()` creates an organization for them.
  It is for development and tests only. Real organizations will be created by `create_organization()` in DB-4.
- **Ownership hand-over** is allowed inside one transaction (promote the new owner, then demote the old one), because the
  last-owner rule is checked at COMMIT. Deleting an organization is not blocked by the rule; deleting a person who is the last
  owner of an organization is.

## 5. Row-level security (current state)

All seven new tables have RLS **enabled with no policies**, like `documents` and `chunks`: Supabase's public API (anon and
authenticated roles) can read and write nothing. The backend still connects as the table owner, which bypasses RLS, so **no
tenant isolation is enforced by policies yet**. Real policies, the restricted `draftstack_app` role and the tests that run as
that role arrive in phase DB-4. Until then, isolation rests on the backend filtering every query, as before.

`backend/app/database/context.py` is the first piece: `user_context(conn, user_id)` opens a transaction and sets
`app.user_id` with `set_config(..., true)` (transaction-local). It refuses non-UUID values and refuses to run inside an already
open transaction, so an identity can never outlive its request or be injected as text. `current_user_id(conn)` reads it back.

## 6. Migration instructions (Windows PowerShell)

From the project root with the venv active:
```powershell
python scripts\check_db.py          # applies pending migrations to the database in DATABASE_URL, then runs its smoke test
```
This is additive: DB-1 creates four tables and two functions; DB-2 adds columns to documents and chunks, three tables, one function and one
trigger, and copies existing values into the new columns (one version per existing document). It deletes nothing and changes no existing value. To undo, see the "HOW TO UNDO" comment at the top of each migration file.

## 7. What was verified

| Item | Status |
|---|---|
| Migrations 001 to 004 apply to an empty PostgreSQL 17 with pgvector, and again (second run applies nothing) | tested in the Claude sandbox |
| Migration 004 on a database already holding documents (two owners, four documents): one organization per owner, ids reused, nothing lost, nobody invented as a member | tested in the Claude sandbox |
| Constraints, cascades, last-owner rule, invitation rules, user context helper | tested in the Claude sandbox (34 tests) |
| Migration 005 on a database already holding documents and chunks: counts unchanged, one version per document, chunks linked, counter correct, second run does nothing | tested in the Claude sandbox |
| Versions, current-version rule, cross-organization rejections, counter, ingestion-job rules, repository (35 tests) | tested in the Claude sandbox |
| Each new rule was checked by breaking it on purpose (removed trigger, FK, join) and seeing a test fail | done in the sandbox |
| Same on **your Supabase project** | **not yet run**: run `python scripts\check_db.py` and `pytest -q` and report |
| Restricted role, RLS policies, privacy deletion, vector retrieval under tenancy | not implemented yet (DB-4 and DB-5) |

## 8. Known limitations (DB-1)

- No tenant isolation by policy yet (see section 5).
- `owner_id` still exists next to `organization_id` (see section 4).
- Retrieval speed under tenant filtering (HNSW with an organization filter) is not measured yet; that is DB-5.
- `ingestion_jobs`, `chunks.token_count` and `chunks.service_type` are created but unused.
- A Supabase trigger that creates a profile when someone signs up is not part of this phase; the backend will create the profile on first verified login.
