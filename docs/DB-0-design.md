# DraftStack database: Phase DB-0 design (design only, nothing implemented)

Status: proposal for approval. No file in the repository was modified, no dependency installed, no migration run. Everything below is a design. Nothing in it has been tested yet, and every claim about Supabase is marked as unverified until it is run on a real Supabase project.

## 0. Five-line execution summary

1. Keep the working psycopg 3 + plain SQL migrations approach (400+ tests depend on it); do not add SQLAlchemy or Alembic.
2. Move tenancy from `owner_id` (a user) to `organization_id` with an additive "expand" migration: existing rows keep working, because each existing owner id becomes the id of a legacy organization.
3. Add 21 tables in five phases (DB-1 to DB-5). Twelve tables from the proposed list are deliberately deferred, each with a reason.
4. Enforce isolation in the database: a restricted `draftstack_app` role (no BYPASSRLS, not the table owner), a transaction-local verified user id, membership-based RLS policies that fail closed, and composite foreign keys so a child can never point at another organization's parent.
5. Prove it with tests that run as the restricted role against a real PostgreSQL with pgvector, report only what was actually run, and separate "tested on PostgreSQL" from "needs a real Supabase project".

---

## 1. Current repository assessment (read from the actual files)

| Question | Finding |
|---|---|
| Layout | `backend/app/{ai,database,routes,services}`, `backend/migrations`, `backend/tests`, `scripts`, `eval`, `data`, `frontend` (empty). This is the "simple layout" chosen in NOTES decision 1, not the full Clean Architecture tree. |
| `CLAUDE.md` | **Does not exist** in the repository, although the prompt says to follow it. Recommendation: save your master instructions as `CLAUDE.md` in the project root. |
| `docs/` | Does not exist (will be created for `docs/DATABASE.md`). |
| SQL migrations | `001_init.sql` (documents, chunks, pgvector, HNSW, RLS on with no policies) and `002_embedding_recipe.sql`. Applied by `backend/app/database/migrate.py`, recorded in `schema_migrations`, each in one transaction. |
| SQLAlchemy / Alembic | Not installed, not used anywhere. No `alembic.ini`. |
| Raw SQL repository | Yes: `backend/app/database/repository.py` (psycopg 3.3.10, synchronous, 7 functions, every query takes `owner_id`). 47 mentions of `owner` in application code and scripts, plus tests. |
| Connection | `connect()` opens an autocommit psycopg connection from `DATABASE_URL` (a `SecretStr`), sets `search_path` to `public, extensions`. One connection, no pool. Connects as the table owner (bypasses RLS). |
| Tests | 383 pass and 37 are skipped without a database; 420 pass with Postgres (counted in my sandbox, 2026-12-17). The skipped tests need `TEST_DATABASE_URL`. |
| Versions | Python 3.12.4 locally; fastapi 0.168.0, pydantic 2.14.4, psycopg 3.3.10; pgvector 0.8.2 and PostgreSQL 17.12 on your Supabase project (from your `check_db.py` output). |
| API | Only `GET /health` exists. |

## 2. Existing database implementation (what must keep working)

- `documents(id, owner_id, name, file_type, file_hash, page_count, chunk_count, embedding_model, embedding_recipe, created_at)`, with `unique(owner_id, file_hash)` and `unique(id, owner_id)`.
- `chunks(id, document_id, owner_id, chunk_id, chunk_index, page_number, text, embedding vector(384), created_at)`, with composite FK `(document_id, owner_id)` to documents, cascade delete, HNSW index (cosine).
- Same-owner-same-file is stored once; a document stored with another model or recipe raises `EmbeddingModelMismatch`.
- Dev data: one fake owner per test corpus (`owner_for_corpus`), including the `agency-sample` corpus (12 documents, 36 chunks) on your Supabase project.

## 3. Recommended database access strategy

| | Keep psycopg 3 + SQL files (recommended) | Move to SQLAlchemy 2 async + Alembic |
|---|---|---|
| Existing work | Reused as is | Repository, connection, migration runner and most DB tests rewritten |
| Cost | Low | High (days), with regression risk in the part that is working and measured |
| RLS and `set_config` per transaction | Direct, explicit, easy to test | Possible (event hooks), but one more layer between you and the SQL you must explain |
| pgvector | Already working with a plain literal cast | Needs the `pgvector` SQLAlchemy add-on (a new dependency) |
| Migrations | Plain SQL, readable, already tested for "apply twice" | Alembic autogenerate cannot express RLS, roles, triggers or HNSW; you would still hand-write SQL inside Alembic |
| Interview value | "I wrote and tested the SQL myself" | "Standard stack" |
| Async | Sync psycopg in FastAPI works (runs in a threadpool). `psycopg.AsyncConnection` can be added later behind the same functions. | Native |

**Recommendation:** keep it, and add nothing. The prompt itself says not to replace a substantial working raw-SQL implementation automatically. The one real argument for SQLAlchemy is async ergonomics in the API phase, which psycopg's own async API also provides. Your master brief lists SQLAlchemy and Alembic, so this is a deviation from it that needs your explicit approval (decision D1 below).

Two additions are needed regardless: a connection **pool** (`psycopg_pool`, one new pinned dependency, added in Phase 7 when the API arrives, not in this task) and a small helper that opens a transaction and sets the verified user id (section 8).

## 4. Proposed architecture: what to build, and what to defer

Rule applied: every table must have a reason you can explain and a feature that will use it. "Just in case" tables are rejected.

### Build (21 tables, grouped by phase)

| Phase | Tables |
|---|---|
| DB-1 identity and tenancy | `profiles`, `organizations`, `organization_memberships`, `invitations` |
| DB-2 documents and knowledge base | `documents` (extended), `document_versions`, `ingestion_jobs`, `chunks` (extended, name kept), `knowledge_base_versions` |
| DB-3 clients, pricing, proposals | `clients`, `client_briefs`, `services`, `pricing_items`, `proposals`, `proposal_versions`, `proposal_line_items`, `proposal_sources`, `proposal_approvals` |
| DB-4 operations and privacy | `generation_runs`, `usage_events`, `audit_logs` |
| existing | `schema_migrations` |

### Deliberately deferred or merged (with reasons)

| Proposed | Decision | Why |
|---|---|---|
| `roles`, `permissions`, `role_permissions` | Replace with a `role` column (owner / admin / manager / member, CHECK constraint) and one permission matrix in code and in RLS policies | Four fixed roles do not need three tables. Revisit only when customers need custom roles. |
| `document_storage_objects` | Merge into `document_versions.storage_path` | One file per version, no many-to-many. |
| `service_categories` | `services.category` with a CHECK list | A lookup table with 8 fixed values is overhead. |
| `pricing_rules`, `terms_and_conditions` | Defer | No feature reads them yet; the guardrails verify against document text. Adding them now would be schema without behaviour. |
| `organization_settings` | `organizations.settings jsonb` (genuinely flexible data) | Same reason. |
| `client_contacts` | Defer | Personal data nobody uses yet. Collecting it increases privacy duty. Add with the first feature that needs it. |
| `proposal_sections` | Keep sections inside `proposal_versions.proposal_json` | A version is an immutable snapshot; a sections table would duplicate it and could drift. |
| `export_jobs` | Defer; exports are synchronous and recorded in `usage_events` (kind = export) | No background export worker exists. |
| `retrieval_runs` | Merge into `generation_runs.retrieval` (jsonb of chunk ids and distances, no text) | One retrieval belongs to one generation. |
| `response_cache` | **Defer to the API phase** | The cache saves model cost, but it is wrong whenever invalidation is wrong, and today nothing calls the API. When added, its key must include organization id, knowledge-base version, model, prompt version and a config hash. The `knowledge_base_versions` table (built now) is its prerequisite. |
| `idempotency_keys` | Defer to the API phase | Needed for retry-safe `POST /proposals/generate`; meaningless before endpoints exist. |
| `pg_trgm` index | Defer | Only needed if client-name search is slow, which cannot be known yet. |
| `pgcrypto` | Not needed | `gen_random_uuid()` is built into PostgreSQL 13+. Invitation tokens are hashed with `sha256` in Python. |

Deferred tables are not forgotten: each is listed in NOTES.md with its trigger.

## 5. ER diagram

```mermaid
erDiagram
    profiles ||--o{ organization_memberships : "belongs via"
    organizations ||--o{ organization_memberships : has
    organizations ||--o{ invitations : issues
    organizations ||--o{ documents : owns
    organizations ||--|| knowledge_base_versions : "has counter"
    documents ||--o{ document_versions : "has versions"
    document_versions ||--o{ ingestion_jobs : "processed by"
    document_versions ||--o{ chunks : contains
    organizations ||--o{ clients : owns
    clients ||--o{ client_briefs : "has"
    organizations ||--o{ services : offers
    services ||--o{ pricing_items : "priced by"
    document_versions ||--o{ pricing_items : "sourced from"
    clients ||--o{ proposals : receives
    client_briefs ||--o{ proposals : "basis for"
    proposals ||--o{ proposal_versions : "history"
    proposal_versions ||--o{ proposal_line_items : lists
    proposal_versions ||--o{ proposal_sources : cites
    proposal_versions ||--o{ proposal_approvals : "approved by"
    proposals ||--o{ generation_runs : "produced by"
    organizations ||--o{ usage_events : records
    organizations ||--o{ audit_logs : records
```

## 6. Table specifications

Conventions for every table: `id uuid primary key default gen_random_uuid()`, `created_at timestamptz not null default now()`, tenant tables have `organization_id uuid not null`, `updated_at` where rows change (maintained by one shared trigger), money is `numeric(14,2)`, currency is `char(3)` with a check `~ '^[A-Z]{3}$'`, every text column has a length check, every status column has a CHECK list.

### 6.1 Identity and tenancy (DB-1)

**profiles**: `id uuid pk` (equals the Supabase Auth user id; no foreign key to `auth.users`, because that schema may not exist on local PostgreSQL), `email citext-free text` (unique, lower-cased, check length), `display_name`, `status` (active / suspended / deleted), timestamps. No passwords, ever. *Auth mapping:* the backend verifies the Supabase JWT, takes its `sub` claim as the user id, and creates the profile row on first login. A Supabase-only trigger on `auth.users` is optional and marked "not verified until run on Supabase".

**organizations**: `slug` (unique, `^[a-z0-9-]{3,40}$`), `name`, `plan` (free / pro / team), `status` (active / suspended / deleted), `settings jsonb` (default `{}`), timestamps.

**organization_memberships**: `organization_id`, `user_id`, `role` (owner / admin / manager / member), `status` (active / invited / removed), `joined_at`; `primary key (organization_id, user_id)`. FKs: organization (cascade), profile (cascade). A user may belong to many organizations. **Invariant (constraint trigger):** an organization can never be left without an active owner (blocks removing or demoting the last owner).

**invitations**: `organization_id`, `email`, `role` (admin / manager / member, never owner), `token_hash` (sha256 of a random token; the token itself is never stored), `status` (pending / accepted / revoked / expired), `expires_at`, `invited_by`; partial unique index on `(organization_id, lower(email)) where status = 'pending'`.

### 6.2 Documents and knowledge base (DB-2)

**documents** (existing table, extended; keeps its id so chunks keep working): add `organization_id`, `title`, `created_by`, `status` (active / archived / deleted), `current_version_id` (nullable). The columns `owner_id`, `file_hash`, `page_count`, `chunk_count`, `embedding_model`, `embedding_recipe`, `name`, `file_type` stay for now (see the migration plan; removing them is a later, separately approved "contract" step).

**document_versions**: `document_id`, `organization_id`, `version_no`, `original_filename`, `mime_type`, `file_type` (pdf / docx / txt), `file_size` (`<= 5242880`), `storage_path`, `file_hash` (64 chars), `page_count`, `chunk_count`, `embedding_model`, `embedding_recipe`, `uploaded_by`, `processing_status` (pending / processing / completed / failed). `unique (document_id, version_no)`, `unique (organization_id, file_hash)` (duplicate detection, same rule as today), `unique (id, organization_id)`. Composite FK `(document_id, organization_id)` to documents.
*Deviation to note:* the prompt asks for the embedding model and recipe on every chunk. Here they live on the version, because all chunks of a version are embedded together; this makes mixing models inside one version impossible by construction. If per-chunk re-embedding is ever needed, denormalise then.

**ingestion_jobs**: `document_version_id`, `organization_id`, `status` (pending / processing / completed / failed), `attempt`, `max_attempts`, `error_code` (a short code from a fixed list, never text from the document), `started_at`, `finished_at`, `next_retry_at`. Check: `attempt <= max_attempts`.

**chunks** (existing, extended, name kept to avoid rewriting working code): add `organization_id`, `document_version_id`, `token_count`, `service_type` (nullable, CHECK list). Composite FK `(document_version_id, organization_id)` to document_versions, cascade. Existing `unique (document_id, chunk_index)` stays. Embedding stays `vector(384)`.

**knowledge_base_versions**: `organization_id pk`, `version bigint`, `updated_at`; a trigger on document_versions inserts / deletes (and chunk changes via version rows) increments it. Used for proposal metadata now, cache keys later.

### 6.3 Clients, pricing and proposals (DB-3)

**clients**: `organization_id`, `name`, `industry`, `website`, `notes` (length-limited), `created_by`; `unique (organization_id, lower(name))`; `unique (id, organization_id)`.

**client_briefs**: `organization_id`, `client_id`, `brief_text` (`<= 4000`, matches `BRIEF_MAX_CHARS`), `created_by`. Personal/business content: protected by RLS, never logged, deleted with the organization.

**services**: `organization_id`, `name`, `category` (seo / redesign / development / ppc / social / content / branding / bundle / custom), `description`, `active`; `unique (organization_id, lower(name))`.

**pricing_items**: `organization_id`, `service_id`, `billing_type` (one_time / monthly / annual / hourly / custom), `amount_min numeric(14,2)`, `amount_max numeric(14,2)` (equal for a fixed price; null both for custom), `currency`, `effective_from`, `effective_to`, `source_document_version_id` (nullable FK, `on delete set null`), `verification_status` (unverified / verified / conflicting), `verified_by`, `verified_at`. Checks: `amount_min <= amount_max`, `effective_to > effective_from`, no overlapping effective ranges per `(service_id, billing_type)` (exclusion constraint with `btree_gist`, one extension to evaluate in DB-3). *Honest limit:* this table is only useful once something fills it. Nothing does yet: today prices are verified against chunk text. DB-3 creates and tests the table; a later feature (extracting a catalogue from the rate card, with human confirmation) populates it. LLM output is never written here.

**proposals**: `organization_id`, `client_id`, `client_brief_id`, `title`, `status` (draft / review / approved / rejected / sent / accepted / archived), `current_version_no`, `needs_review boolean`, `created_by`, timestamps. A trigger enforces the legal status transitions (draft to review to approved or rejected, approved to sent, sent to accepted, anything to archived, no going back from sent).

**proposal_versions** (immutable): `proposal_id`, `organization_id`, `version_no`, `proposal_json jsonb`, `origin` (generated / edited / approved), `llm_provider`, `llm_model`, `prompt_version`, `knowledge_base_version`, `created_by`. `unique (proposal_id, version_no)`. A trigger blocks UPDATE and DELETE, except while the privacy-deletion function runs.

**proposal_line_items**: `proposal_version_id`, `organization_id`, `position`, `description`, `quantity int > 0`, `unit_price numeric(14,2)` (nullable: null means "To be confirmed"), `currency`, `billing_type` (one_time / monthly / annual / hourly), `tax_rate numeric(5,2)`, `source_label`, `verified boolean`, `review_reason`. Totals are NOT stored: Python computes them (as today), and the database only enforces integrity. Same immutability trigger as versions.

**proposal_sources**: snapshot per citation: `proposal_version_id`, `organization_id`, `label` (C1...), `document_id` / `document_version_id` (both nullable, `on delete set null`), `document_name`, `page_number`, `chunk_id` (text, the readable id), `content_sha256`. No chunk text is copied. When a source document is deleted the row remains with its name, page and hash, so an old proposal still shows where its facts came from (see the privacy matrix for deletion of a whole organization).

**proposal_approvals**: `proposal_version_id`, `organization_id`, `approved_by`, `decision` (approved / rejected), `comment` (length-limited), `decided_at`; one decision per version per user.

### 6.4 Operations and privacy (DB-4)

**generation_runs**: `organization_id`, `user_id`, `proposal_id` (nullable), `llm_provider`, `llm_model`, `prompt_version`, `knowledge_base_version`, `status` (ok / error / invalid_output), `validation_status` (passed / flagged / failed), `duration_ms`, `input_tokens`, `output_tokens`, `retrieval jsonb` (list of chunk ids and distances only), `error_class`. No prompt, no brief, no output.

**usage_events**: `organization_id`, `user_id`, `kind` (generate / upload / export), `llm_provider`, `llm_model`, `input_tokens`, `output_tokens`, `estimated_cost_usd numeric(12,6)`, `latency_ms`, `status` (ok / error / rejected), `request_id uuid`, `created_at`. Per-user and per-organization monthly totals are computed by query.

**audit_logs**: append-only. `organization_id` (plain uuid, **no foreign key**, so records can outlive an organization), `actor_user_id` (nullable, no FK), `action` (fixed list: document_uploaded, document_deleted, proposal_created, proposal_approved, member_invited, membership_changed, user_data_deletion_requested, ...), `entity_type`, `entity_id`, `created_at`. No content. Update and delete are blocked by trigger and by grants.

## 7. Organization-level tenancy design

- Every tenant table has `organization_id not null`, and every parent has `unique (id, organization_id)`. Child rows use composite foreign keys `(parent_id, organization_id)`, the pattern already proven on `chunks`. The database therefore rejects a child that points at another organization's parent even if application code is wrong.
- A user's organizations come only from `organization_memberships`. The request may carry an organization id (for example in the URL), but it is only a request: RLS checks that the verified user is an active member. A made-up or foreign organization id simply returns zero rows or an error.
- **Legacy data (expand step):** each distinct existing `owner_id` becomes an organization with that same uuid as its id (name "Legacy workspace"), with no members. The `organization_id` columns are backfilled with `owner_id`. This keeps every existing row valid and every existing test meaningful, without guessing real users. `owner_id` stays (it later means "uploaded by").
- **Chicken-and-egg rule:** RLS would stop a new user from inserting the first membership of a new organization. Two `SECURITY DEFINER` functions with a fixed `search_path` solve it: `create_organization(name, slug)` creates the organization, the first owner membership and the counter row in one transaction, and `accept_invitation(token)` validates and consumes an invitation. Everything else goes through ordinary policies.

## 8. RLS and security strategy

1. **Roles.** The migration owner (for example the Supabase `postgres` user) runs migrations. A new role `draftstack_app` is created with `LOGIN`, `NOBYPASSRLS`, not the owner of any table, and with only the grants it needs (select / insert / update / delete per table; no `create`, no `truncate`, no grants on `audit_logs` update or delete). The password is set by you on your own machine and never shared.
2. **Context.** For every request the backend opens a transaction and runs `select set_config('app.user_id', <verified user id>, true)`. The `true` makes it transaction-local, which is also correct behind a transaction-mode connection pooler. The user id comes from the verified Supabase JWT, never from a body or header the client controls.
3. **Helper functions** (in a private schema, `STABLE`, `SECURITY DEFINER`, fixed `search_path`, executable by the app role only): `app.current_user_id()` returns null when the setting is missing or not a valid uuid, which makes every policy false (**fail closed**); `app.my_org_ids()` returns the organizations where the user has an active membership; `app.has_role(org, roles[])`. They are `SECURITY DEFINER` so that policies on `organization_memberships` do not recurse into themselves.
4. **Policies** (always `organization_id in (select app.my_org_ids())` for membership, evaluated once per statement as an initplan instead of once per row):

| Table group | select | insert / update | delete |
|---|---|---|---|
| documents, versions, chunks, clients, briefs, proposals and children | any active member | member and above | admin and above (proposals: creator or manager and above) |
| pricing_items, services | any member | manager and above | admin and above |
| proposal_approvals | any member | manager and above (insert only) | never |
| proposal_versions, proposal_line_items, proposal_sources | any member | insert only | never (except erasure) |
| memberships, invitations | admin and above (a member sees their own row) | admin and above; only an owner may grant or remove owner | admin and above |
| profiles | self only; teammates through a function that returns display name and role, so e-mail addresses are not exposed | self | none |
| usage_events, generation_runs | admin and above (a member sees their own) | the app role inserts | none |
| audit_logs | admin and above | insert only | never |

5. **No user context means no rows**, never an error and never everything. This is tested.
6. **Supabase compatibility (unverified).** The same policies work on plain PostgreSQL, which is what the tests use. Optional extra policies for Supabase's own `authenticated` role would use `auth.uid()`. The service-role key bypasses RLS by design and must never reach the frontend or the restricted backend role. Whether a Supabase pooler passes the `app.user_id` setting correctly, and whether creating the `draftstack_app` role works with your Supabase permissions, will be confirmed only when run on your project and will be reported as such.
7. **Tests run as `draftstack_app`**, not as the owner (section 11).

## 9. Privacy, deletion and retention

| Data | On user deletion | On organization deletion | Retention note |
|---|---|---|---|
| Profile | Deleted (membership rows cascade) | Not touched unless the user is deleted | |
| Documents, versions, chunks, ingestion jobs | Stay if the organization lives on (`created_by` becomes null); removed with their organization | Deleted | Embeddings are deleted with their chunks. |
| Client briefs, clients | Stay (organization property; `created_by` set null) | Deleted | Contain business content: never logged. |
| Proposals, versions, line items, approvals | Stay; `created_by` / `approved_by` set null | Deleted | The immutability triggers are skipped only inside the deletion function. |
| Proposal sources | Stay | Deleted with the proposal. When only a document is deleted, the citation snapshot stays. | Holds name, page, hash, no text. |
| generation_runs, usage_events | Kept with `user_id` set to null | Deleted | Cost and abuse records without identity. |
| audit_logs | Kept, `actor_user_id` set to null, no personal content | Kept without foreign keys, but only the action and ids | Proposed: keep 12 months, then delete (a scheduled job is a later task). |
| invitations | Deleted | Deleted | |
| response cache (later) | Deleted | Deleted | |

Implementation: two `SECURITY DEFINER` functions, `delete_user_data(user_id)` and `delete_organization(org_id)`, each one transaction, each returning row counts per table and writing an audit row with no personal content. Only an owner may delete an organization. A user who is the last owner of an organization with other members must transfer ownership first (the function refuses). Tests prove that deleting organization A never changes a row of organization B. Nothing destructive is ever run against your Supabase project by me.

## 10. Indexing and pgvector strategy

| Index | Query it supports | Cost |
|---|---|---|
| `chunks (organization_id)`, `chunks (document_version_id)` | Tenant filter, delete by version, FK checks | Small. The old `owner_id` index is kept until the contract step. |
| `chunks` HNSW `(embedding vector_cosine_ops)` (exists) | Top-k semantic search | Largest storage and slowest writes. Kept: cosine matches the normalised MiniLM vectors and the measured retrieval results. |
| `proposals (organization_id, status, updated_at desc)` | "My proposals by status, newest first" | Cheap |
| `proposal_versions (proposal_id, version_no desc)` | Latest version, history | Covered by the unique constraint, so no extra index |
| `usage_events (organization_id, created_at desc)`, `(user_id, created_at desc)` | Monthly usage and limits | Append-heavy; keep two |
| `organization_memberships (user_id)` | "Which organizations am I in" (used by RLS on every request) | Essential for RLS speed |
| Foreign-key indexes on `client_id`, `service_id`, `source_document_version_id` | Joins and cascades | Small |
| `invitations` partial unique (pending) | One pending invite per e-mail | Cheap |

Rejected for now: trigram, GIN on `proposal_json` (no query reads inside it), IVFFlat (needs a trained list count and degrades on small, changing data), per-tenant partial HNSW indexes (do not scale with tenants).

**HNSW plus tenant filter.** HNSW finds nearest candidates first and the `organization_id` filter then removes some, so a query can return fewer than k rows when other tenants' vectors are closer (already noted in NOTES.md). Options, with costs:
1. Do nothing: fine while there are few tenants and small corpora; fails quietly with many tenants.
2. pgvector iterative scans (`hnsw.iterative_scan`, available from pgvector 0.8.0; your project runs 0.8.2): keeps scanning until k rows match the filter. Costs more latency on filtered queries and has a scan limit (`hnsw.max_scan_tuples`).
3. Exact scan: for a tenant with a few thousand chunks a sequential filtered scan can be as fast as ANN and always correct, but it does not scale to millions.
**Plan:** enable option 2 inside the retrieval transaction with `set_config(..., true)`, and measure in DB-5 with synthetic data (for example 20 organizations, 50,000 chunks): rows returned, latency, and `explain analyze`. The exact setting names are checked against the pgvector documentation before use.

## 11. Migration plan

The migrations are numbered after the real latest file (`002`). All are additive, wrapped in a transaction by the existing runner, and none rewrites history. Expand / contract: **expand now, contract later, only with your approval.**

| File | Content | Phase |
|---|---|---|
| `003_identity_tenancy.sql` | profiles, organizations, memberships, invitations, shared `touch_updated_at()` trigger, last-owner trigger | DB-1 |
| `004_tenancy_backfill.sql` | Create legacy organizations from distinct `owner_id`; add and backfill `organization_id` on documents and chunks; add composite foreign keys next to the old ones | DB-1/2 |
| `005_documents_versions.sql` | document_versions (one version per existing document, backfilled), ingestion_jobs, `chunks.document_version_id` backfill, knowledge_base_versions + trigger | DB-2 |
| `006_clients_pricing_proposals.sql` | clients, briefs, services, pricing_items, proposals, versions, line items, sources, approvals, immutability and transition triggers | DB-3 |
| `007_operations.sql` | generation_runs, usage_events, audit_logs (append-only) | DB-4 |
| `008_security_rls.sql` | helper functions, `draftstack_app` grants (role creation is a separate script you run), policies on every table, `create_organization`, `accept_invitation`, deletion functions | DB-4 |
| `009_contract.sql` (**NOT part of this task unless you approve**) | Drop `owner_id` uniqueness and old foreign keys once the code uses `organization_id` | later |

Safety:
- Tested on an empty database and on a database that already holds 12 documents and 36 chunks, and applied twice (second run changes nothing).
- Every migration file gets a "how to undo" comment. Undo is manual SQL for the expand steps, because dropping new tables is safe but dropping backfilled columns is not automatic.
- Role creation with a password is a separate script (`backend/sql/create_app_role.sql`) with a placeholder, never inside a committed migration.
- The repository code changes from `owner_id` to `organization_id` in small steps, with the existing 400+ tests staying green after each step. The first step keeps both columns equal.
- If any step could lose data, I stop and ask.

## 12. Proposed folder structure (adapted to what exists, no new layers)

```
backend/
  migrations/              003 to 008 (new SQL files)
  sql/create_app_role.sql  new: role script with a placeholder password (not a migration)
  app/database/
    connection.py          modified: optional app-role URL setting, same safe error handling
    context.py             new: open a transaction and set the verified user id (set_config, transaction-local)
    migrate.py             unchanged unless the runner needs a "run only these files" option
    repository.py          modified in small steps: owner_id -> organization_id (kept compatible)
  tests/
    test_db_schema.py, test_db_tenancy.py, test_db_rls.py, test_db_privacy.py,
    test_db_migrations.py  new, real PostgreSQL, skipped without TEST_DATABASE_URL
docs/DATABASE.md           new (the 16 sections the prompt lists)
NOTES.md, README.md, .env.example   updated (placeholders only)
```

The simple layout stays (NOTES decision 1). Domain-style rules are still applied: no psycopg or FastAPI import in `services/` business code, no business logic in SQL beyond invariants.

## 13. Dependencies

None for this task, with psycopg 3.3.10 already pinned. `psycopg_pool` (pinned) is added in Phase 7 together with the API. `btree_gist` is a PostgreSQL extension, not a Python package, to be evaluated in DB-3 for the price-overlap constraint (on Supabase it is available; to be verified).

## 14. Implementation phases (each ends with tests, PowerShell commands, NOTES update, and a stop)

- **DB-1** identity and tenancy: migrations 003 and the identity part of 004; `context.py`; tests for constraints, last-owner rule, backfill.
- **DB-2** documents: 005; repository switched to `organization_id`; chunk and version tests; all 400+ existing tests still green.
- **DB-3** clients, pricing, proposals: 006; immutability and transition triggers.
- **DB-4** security and privacy: 007 and 008; the app role script; RLS tests as the restricted role; deletion functions.
- **DB-5** optimisation and verification: query plans, vector retrieval measurements, migration tests on empty and populated databases, `docs/DATABASE.md`, final security review.

## 15. Risks and decisions needed from you

**Decisions**
- **D1. Access strategy:** approve keeping psycopg + SQL migrations and skipping SQLAlchemy / Alembic (my recommendation, a deviation from your master brief), or ask for the migration.
- **D2. Tenancy migration:** approve "legacy organization id = old owner id" (my recommendation) or choose a different backfill.
- **D3. Scope:** approve building 21 tables and deferring 12 (section 4), or tell me which deferred table you want now. Smallest honest alternative: build DB-1, DB-2 and DB-4 first (tenancy, documents, security) and delay clients, pricing and proposals until the API phase needs them.
- **D4. Deviations:** embedding model and recipe on the version instead of every chunk (section 6.2); `pricing_items` exists but nothing fills it yet (6.3).
- **D5. Role creation on Supabase:** you will run one SQL script on your project to create the restricted role and set its password yourself.
- **D6. Contract step (`009`)** is out of scope until you approve it separately.

**Risks**
- *Largest:* changing `owner_id` to `organization_id` touches about 47 code locations and many tests. Mitigation: expand step first, tiny steps, existing tests green after each.
- *RLS surprises:* a wrong policy can show up as "my query returns nothing". Mitigation: write the failing tests first, test as `draftstack_app` every time.
- *Supabase differences* (pooler behaviour, which roles you may create, `auth` schema): unverifiable from my sandbox; every such item will be listed as "not verified" until you run it.
- *RLS performance:* a membership lookup on every query. Mitigation: index `organization_memberships (user_id)`, initplan-style policies, measured in DB-5.
- *HNSW filter issue:* measured, not assumed (section 10).
- *pricing_items* may stay empty for a long time; it is the weakest justified table and the first one to cut if you prefer less.
- *Your existing Supabase data:* all migrations are additive; I will never run anything against your project myself. You run the commands I give you.
- *Missing `CLAUDE.md`:* the master instructions are not in the repository, so a different assistant would not see them.

## Files I intend to create or modify when you say GO (DB-1 only)

Create: `backend/migrations/003_identity_tenancy.sql`, the identity part of `004_tenancy_backfill.sql`, `backend/app/database/context.py`, `backend/tests/test_db_schema.py`, `backend/tests/test_db_tenancy.py`, `docs/DATABASE.md` (started).
Modify: `NOTES.md`, `README.md`, possibly `backend/tests/test_migration_files.py` (it checks migration naming).
Not touched: `repository.py` and the application code until DB-2, your `.env` files, your data.
