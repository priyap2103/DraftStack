# DraftStack database

Status: **all five database phases are done** (DB-1 identity and tenancy; DB-2 documents and knowledge base; DB-3 clients, pricing and proposals; DB-4 security, audit and privacy; DB-5 optimisation and verification). Related documents: `docs\\DB-0-design.md` (the plan), `docs\\DB_PERFORMANCE.md` (measurements), `docs\\SECURITY_REVIEW.md` (checklist with evidence). Later phases add their sections. Everything below says what was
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
    organizations ||--o{ clients : has
    clients ||--o{ client_briefs : wrote
    clients ||--o{ proposals : "asked for"
    client_briefs |o--o{ proposals : "based on"
    organizations ||--o{ services : offers
    services ||--o{ pricing_items : "priced by"
    document_versions |o--o{ pricing_items : "source"
    proposals ||--|{ proposal_versions : "history"
    proposal_versions ||--o{ proposal_line_items : lists
    proposal_versions ||--o{ proposal_sources : cites
    proposal_versions ||--o{ proposal_approvals : "decided by"
```
`documents.owner_id` and `chunks.owner_id` still exist and are held equal to `organization_id` by a temporary check (see section 4).

## 3. Data dictionary (DB-1 to DB-4 tables)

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

| `clients` | `name`, `industry`, `website`, `notes`, `created_by` | name unique per organization ignoring case; website must start with http(s). |
| `client_briefs` | `client_id`, `brief_text` (1 to 4000 chars), `created_by` | composite FK: the client must be in the same organization. Business content: never logged. |
| `services` | `name`, `category`, `description`, `active` | name unique per organization ignoring case; category from a fixed list. |
| `pricing_items` | `service_id`, `billing_type`, `amount_min`, `amount_max`, `currency`, `effective_from/to`, `source_document_version_id`, `verification_status` | min <= max; a `custom` price has no amount and every other type has one; periods of one service and billing type may not overlap (trigger, not an extension); deleting the source document clears only the link. **Nothing fills this table yet**, and a model's output is never written to it. |
| `proposals` | `client_id`, `client_brief_id`, `title`, `status`, `current_version_no`, `needs_review` | the brief must belong to the same client; legal status changes only (see below); only a draft can be deleted directly. |
| `proposal_versions` | `proposal_id`, `version_no`, `proposal_json`, `origin`, `llm_provider`, `llm_model`, `prompt_version`, `knowledge_base_version` | history: never changed. Numbers must be consecutive, and a version can be added only while the proposal is draft or review. A `generated` version must name its model. |
| `proposal_line_items` | `position`, `description`, `quantity`, `unit_price` (NULL = "To be confirmed"), `billing_type`, `tax_rate`, `source_label`, `verified`, `review_reason` | history. A line marked verified must have a price and a source label (the same rule as the Python guardrails). **Totals are not stored**: Python computes them. |
| `proposal_sources` | `label` (C1...), `document_id`, `document_version_id`, `document_name`, `page_number`, `chunk_id`, `content_sha256` | history. Holds no document text, only a hash. If the source document is deleted the row keeps its name, page and hash and only the two links are cleared. |
| `proposal_approvals` | `approved_by`, `decision`, `comment` | history. One decision per person per version. Deleting a person keeps the decision and clears who. |

| `generation_runs` | `user_id`, `proposal_id`, `llm_provider`, `llm_model`, `prompt_version`, `knowledge_base_version`, `status`, `validation_status`, `duration_ms`, token counts, `retrieval` (chunk ids and distances), `error_class` | one row per model call. **Never** a prompt, brief or answer. Kept without identity when the person is deleted. |
| `usage_events` | `user_id`, `kind`, model, token counts, `estimated_cost_usd`, `latency_ms`, `status`, `request_id` | cost and rate-limit counting. Nothing writes to it yet. |
| `audit_logs` | `organization_id`, `actor_user_id` (plain uuids, **no foreign keys**), `action` (fixed list), `entity_type`, `entity_id` | append-only (a trigger refuses update and delete, and the app role has no such privilege). No content columns at all. |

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
- **Proposal statuses (DB-3):** draft -> review -> approved | rejected; review -> draft (sent back); rejected -> draft (rework);
  approved -> sent -> accepted; any state except archived -> archived; archived is final. A proposal needs a version before review and
  cannot be approved or sent while `needs_review` is true (a person must clear it).
- **History cannot be edited:** versions, line items, sources and approvals can never be updated (the only allowed change is clearing a
  link to a deleted person or document). They can be deleted only together with their parent, or by code running as a different
  identity than the login (the SECURITY DEFINER privacy-deletion functions of DB-4). A normal login cannot delete them.
- **Deleting:** a client's drafts go with the client; a client with a proposal beyond draft cannot be deleted. Deleting the whole
  organization removes everything.
- **Ownership hand-over** is allowed inside one transaction (promote the new owner, then demote the old one), because the
  last-owner rule is checked at COMMIT. Deleting an organization is not blocked by the rule; deleting a person who is the last
  owner of an organization is.

## 5. Row-level security and the application role (DB-4)

**What exists.** Every table has row-level security on and policies (`select * from pg_policies`; 64 policies, one test checks that no
protected table is without one). The policies call four small functions: `app_user_id()` (the verified user of this transaction, or
NULL), `app_my_orgs()` (the organizations where that user is an active member of an active organization), `app_has_role(org, min_role)`
(member < manager < admin < owner), and two SECURITY DEFINER lookups that stop the policies on `organization_memberships` from looping.

**Two connections, two jobs.**
| | Owner connection (`DATABASE_URL`) | Application connection (`APP_DATABASE_URL`, role `draftstack_app`) |
|---|---|---|
| Used for | migrations, `check_db.py`, maintenance, tests | everything the running application does |
| Row-level security | **bypassed** (the owner always is) | **enforced**; the role has no BYPASSRLS and owns nothing |
| Can create or drop tables | yes | no |

The running application must never use the owner connection. `connect_app()` (in `connection.py`) opens the restricted one and refuses
if `APP_DATABASE_URL` is unset. For each request: `with user_context(conn, verified_user_id): ...` sets `app.user_id` for that one
transaction, then every query is filtered by the policies. **No user id, an invalid one, or a person without an active membership gives
zero rows, never an error and never everything** (tested for every table).

**Who may do what** (enforced by the policies and by column privileges):
| Data | Read | Add / change | Delete |
|---|---|---|---|
| documents, versions, chunks, ingestion jobs, clients, briefs | any active member | any active member | admin or owner |
| services, prices | any active member | manager or above | admin or owner |
| proposals | any active member | any active member (status rules in section 4) | the creator or a manager, drafts only |
| proposal versions, lines, sources | any active member | add only | never (only together with the proposal, or by the privacy functions) |
| approvals | any active member | manager or above, in their own name only | never |
| usage and run records | admin or owner see all, a member sees their own | a person adds rows about themselves only | never |
| audit log | admin or owner | a person adds rows naming themselves as actor | never |
| memberships | a person sees their own row; admin or owner see all | admin or owner; **only an owner may grant or remove `owner`**; anyone may leave (the last owner cannot) | as left |
| invitations | admin or owner only | admin or owner, in their own name; never for `owner` | admin or owner |
| organizations | members see their own | admin or owner may change only `name` and `settings` | only `delete_organization()` (an owner) |
| profiles | a person sees only their own | a person edits only their own `display_name` (not e-mail, not status) | only `delete_user_data()` |

Functions that do what a policy cannot (each is SECURITY DEFINER with a pinned search path and checks the caller):
`create_organization(name, slug)` (makes the caller the first owner; at most 5 owned organizations), `accept_invitation(token)` (every failure
gives the same message), `list_teammates(org)` (names and roles, **no e-mail addresses**), `delete_organization(org)` (owners only),
`delete_user_data()` (deletes the caller). Triggers that write to other tables (`bump_knowledge_base_version`, `prepare_proposal_version`,
`guard_pricing_overlap`, `enforce_last_owner`) also run with the owner's rights, because the caller's own policies would otherwise hide
what they must see.

**Setting up the role (you run this yourself; the password never goes in chat or git).**
1. Open `backend\sql\create_app_role.sql`, replace the placeholder with a long random password **in your own copy**, run it once as the
   database owner (Supabase: SQL Editor). Do not commit the edited file.
2. Run `backend\sql\grant_app_role.sql` in the same place. Run it again after any later migration that adds a table.
3. Put the connection string in `backend\.env` as `APP_DATABASE_URL=` (same host as `DATABASE_URL`; on Supabase's pooler the user is
   `draftstack_app.<project-ref>`).
The grants give the role no UPDATE or DELETE at all on history and audit tables, UPDATE only on `profiles.display_name` and on
`organizations.name, settings`, and nothing on `schema_migrations`.

**What this does NOT protect against (honest limits).**
- If an attacker can run arbitrary SQL **as the application role**, they can set `app.user_id` to anyone's id. Row-level security defends
  against bugs in the application's queries and against a compromised web request, not against a fully compromised backend. The
  protection that remains is the role's small privilege set (no deletes of history, no DDL) and the audit log.
- The owner connection bypasses everything. Keep `DATABASE_URL` out of the running application and never expose it.
- Supabase's own API (PostgREST) is not used by this project, and its public roles hold no privilege on these tables; if you later enable
  it for other purposes, policies for its `authenticated` role would be needed. The service-role key bypasses row-level security by
  design and must never reach the frontend.
- **Not yet verified on Supabase:** that `create role` works with your permissions, that the pooler passes the transaction-local setting
  correctly (it should in transaction mode, because `set_config(..., true)` lives inside the transaction), and that the pooler user name
  format accepts the new role. These are confirmed only when you run them and tell me the result.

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
| Clients, briefs, services, price rules and overlap trigger, status transitions, history protection, consecutive versions, line and source rules (44 tests) | tested in the Claude sandbox |
| Row-level security as a REAL login of a restricted role: isolation between organizations on every table, fail-closed, roles, history, invitations, organization creation, operations records (80 tests) | tested in the Claude sandbox |
| Privacy deletion of a person and of an organization, audit survival, policy coverage, grants (11 tests) | tested in the Claude sandbox |
| Vector search speed and accuracy under row-level security on synthetic data (30k and 100k chunks) | measured in the Claude sandbox; see DB_PERFORMANCE.md |
| Foreign-key index audit, security audit from the catalog, upgrade from an old database (14 tests) | tested in the Claude sandbox |
| Each new rule was checked by breaking it on purpose (removed trigger, FK, join) and seeing a test fail | done in the sandbox |
| Same on **your Supabase project** | **not yet run**: run `python scripts\check_db.py` and `pytest -q` and report |
| Restricted role, RLS policies, privacy deletion, vector retrieval under tenancy | not implemented yet (DB-4 and DB-5) |

## 8. Known limitations (DB-1)

- No tenant isolation by policy yet (see section 5).
- `owner_id` still exists next to `organization_id` (see section 4).
- Search cost grows with the size of the organization searched (about 1 ms per 1,000 chunks); the HNSW index is not used by the query. See `docs\\DB_PERFORMANCE.md`.
- `pricing_items` is created but nothing fills it, and nothing writes proposals to these tables yet (the API phase will).
- The role script, the grants, the pooler behaviour and `create role` permissions have not run on Supabase.
- The "only a privacy-deletion function may delete history" rule relies on `current_user <> session_user`; it is proven here with SET ROLE and must be re-tested with the real function and the restricted role in DB-4.
- `ingestion_jobs`, `chunks.token_count` and `chunks.service_type` are created but unused.
- A Supabase trigger that creates a profile when someone signs up is not part of this phase; the backend will create the profile on first verified login.

## 9. Privacy deletion (DB-4)

| Data | `delete_user_data()` (the caller) | `delete_organization(org)` (an owner) |
|---|---|---|
| Profile | deleted (memberships cascade) | not touched |
| Organizations | one the person alone owns **and is the only member of** is deleted with them; one with other members blocks the call until ownership is handed over | deleted |
| Documents, versions, chunks, clients, briefs, services, prices | stay; `created_by` becomes empty | deleted (embeddings go with their chunks) |
| Proposals, versions, lines, sources, approvals | stay; `created_by` / `approved_by` become empty | deleted, **including approved ones** |
| generation_runs, usage_events | stay without identity | deleted |
| audit_logs | stay; `actor_user_id` is cleared | stay (no foreign keys), plus one `organization_deleted` row |
| invitations | those addressed to the person's e-mail are deleted (in any organization) | deleted |

Each function is one transaction, so a refusal part-way leaves nothing half-deleted (tested). Neither takes a person as an argument: the
caller is the verified user. Tests prove that deleting organization A or a person never changes a row of organization B (apart from an
invitation addressed to that very person). One `user_data_deleted` audit row remains with the deleted person's id and nothing else; the
id no longer points to any profile. Things not covered because they do not exist yet: files in storage and the response cache. A
retention job for old audit rows is a later task.
