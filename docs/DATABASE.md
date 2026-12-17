# DraftStack database

Status: **phase DB-1 of 5 is done** (identity and tenancy). Later phases add their sections. Everything below says what was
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
    documents ||--o{ chunks : contains
```
`documents` and `chunks` still use `owner_id`; they move to `organization_id` in phase DB-2.

## 3. Data dictionary (DB-1 tables)

| Table | Columns (key points) | Rules enforced by the database |
|---|---|---|
| `profiles` | `id` (= Supabase Auth user id), `email`, `display_name`, `status`, timestamps | email lower-case, valid shape, unique; name 1 to 100 chars; status active / suspended / deleted. No passwords. No foreign key to `auth.users`. |
| `organizations` | `id`, `slug`, `name`, `plan`, `status`, `settings jsonb`, timestamps | slug `^[a-z0-9][a-z0-9-]{2,39}$` and unique; plan free / pro / team; settings must be a JSON object. |
| `organization_memberships` | `(organization_id, user_id)` primary key, `role`, `status`, `joined_at` | role owner / admin / manager / member; status active / invited / removed; cascades from organization and profile; **an organization that has an active owner can never lose its last one** (deferred constraint trigger). |
| `invitations` | `id`, `organization_id`, `email`, `role`, `token_hash`, `status`, `invited_by`, `expires_at` | role can never be owner; only the sha256 hash of the token is stored; one pending invitation per e-mail per organization; must expire after creation; deleting the inviter keeps the invitation. |

Shared: `touch_updated_at()` keeps `updated_at` correct on `profiles` and `organizations`.

## 4. Multi-tenant design

- Every tenant table will carry `organization_id`, and children use composite foreign keys `(parent_id, organization_id)` so a child can
  never point at another organization's parent (pattern already proven on `chunks`).
- **Legacy data** (migration 004): each distinct existing `owner_id` becomes an organization with the same uuid, named
  "Legacy workspace", with `settings.legacy = true` and no members (those owners were fake dev users).
- **Ownership hand-over** is allowed inside one transaction (promote the new owner, then demote the old one), because the
  last-owner rule is checked at COMMIT. Deleting an organization is not blocked by the rule; deleting a person who is the last
  owner of an organization is.

## 5. Row-level security (current state)

All four new tables have RLS **enabled with no policies**, like `documents` and `chunks`: Supabase's public API (anon and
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
This is additive: it creates four tables and two functions and one organization per existing owner. It does not delete or
change documents or chunks. To undo, see the "HOW TO UNDO" comment at the top of each migration file.

## 7. What was verified

| Item | Status |
|---|---|
| Migrations 001 to 004 apply to an empty PostgreSQL 17 with pgvector, and again (second run applies nothing) | tested in the Claude sandbox |
| Migration 004 on a database already holding documents (two owners, four documents): one organization per owner, ids reused, nothing lost, nobody invented as a member | tested in the Claude sandbox |
| Constraints, cascades, last-owner rule, invitation rules, user context helper | tested in the Claude sandbox (34 tests) |
| Same on **your Supabase project** | **not yet run**: run `python scripts\check_db.py` and `pytest -q` and report |
| Restricted role, RLS policies, privacy deletion, vector retrieval under tenancy | not implemented yet (DB-4 and DB-5) |

## 8. Known limitations (DB-1)

- No tenant isolation by policy yet (see section 5).
- `documents` and `chunks` do not reference organizations yet.
- A Supabase trigger that creates a profile when someone signs up is not part of this phase; the backend will create the profile on first verified login.
