# DraftStack API (phase 7)

A small FastAPI service. Everything except `/health` needs a login token. This page says what exists, how a request is checked, and
what is NOT verified yet. Tested in the Claude sandbox (PostgreSQL 16, fake login, fake embedder, scripted fake model) AND run once by hand against the real
Supabase project on 2026-12-19 (section 7).

## 1. What a request goes through

```
browser --(Authorization: Bearer <Supabase access token>)--> API
  1. request_guard   : request id, refuses a body that announces itself as too big, logs method + path + status + time (never the body or headers)
  2. current_user    : checks the token (app/auth.py). The user id is the token's `sub`. This is the ONLY source of a user id.
  3. rate limit      : per user and per kind of action (generate is the strict one)
  4. get_db          : opens a connection as the RESTRICTED role draftstack_app (APP_DATABASE_URL), never the owner
  5. acting_as       : starts a transaction and tells the database who is asking (set_config 'app.user_id', transaction-local)
  6. check_access    : "am I a member of this organization, with at least this role?" (app_has_role). Not a member -> 404.
  7. the query       : row-level security filters again, so a forgotten check in step 6 still cannot show another organization's rows
```

Two independent walls (6 and 7) is on purpose. Test `test_the_database_itself_refuses_even_if_the_code_forgot_to_check` proves wall 7 alone.

## 2. Endpoints (all under `/v1`, all need a token)

| Method and path | What | Role needed |
|---|---|---|
| GET `/v1/me` | who am I + my organizations (creates my profile on first call) | any |
| POST `/v1/organizations` | create an organization; I become its owner (max 5 owned) | any |
| GET `/v1/organizations/{org}/documents` | list documents (no file hash, no text) | member |
| POST `/v1/organizations/{org}/documents` | upload PDF / DOCX / TXT (multipart field `file`) | member |
| DELETE `/v1/organizations/{org}/documents/{id}` | delete a document and its chunks | admin |
| GET, POST `/v1/organizations/{org}/clients` | list / create clients | member |
| POST `/v1/organizations/{org}/proposals` | generate a proposal `{client_id, brief, title?}` | member |
| GET `/v1/organizations/{org}/proposals` | list proposals | member |
| GET `/v1/organizations/{org}/proposals/{id}` | one proposal with its current version | member |
| POST `/v1/organizations/{org}/proposals/{id}/status` | move it: review, approved, rejected, sent, accepted, archived, draft | member; approved, rejected, sent, accepted need manager |
| PUT `/v1/organizations/{org}/proposals/{id}` | save edits as the NEXT version `{base_version_no, summary, scope, line_items, timeline, ...}`; totals, sources and needs_review are recomputed by the server | member (draft or review only) |
| GET `/v1/organizations/{org}/proposals/{id}/versions` | list versions, newest first | member |
| GET `/v1/organizations/{org}/proposals/{id}/versions/{n}` | read one old version | member |
| POST `/v1/organizations/{org}/proposals/{id}/regenerate` | new version written again from the stored brief plus `{base_version_no, feedback}`; same strict rate limit as generate | member (draft or review only) |
| GET `/v1/organizations/{org}/proposals/{id}/export?version=n&format=docx` | Word file; unconfirmed prices print "To be confirmed"; DRAFT mark unless approved | member |
| DELETE `/v1/organizations/{org}/proposals/{id}` | delete a draft proposal | creator or manager |
| DELETE `/v1/organizations/{org}/clients/{id}` | delete a client (its drafts go with it; refused while it has a proposal past draft) | admin |

The database refuses an illegal move (for example draft -> sent, or approving a proposal that still has unconfirmed prices) with 409 and
the rule in plain words. A request body never contains a user id or an organization id: the body schemas forbid unknown fields, so
`{"user_id": ...}` is a 422.

## 3. Generating a proposal (three steps, on purpose)

1. Short transaction: check access, check the client belongs to the organization, retrieve the top chunks, read the knowledge-base version.
2. NO transaction: the model call (can take many seconds; holding a transaction open would waste a connection).
3. One transaction: save the brief, the proposal, version 1, its line items, its sources, the generation run, the usage event and the audit row. All or nothing.

No documents -> 409 and the model is not called. Model failure -> 502 and a `generation_runs` row with the error class only.
Prices come from the guardrails exactly as in phase 5: an unverified price is stored as "To be confirmed" with `needs_review`.

## 4. Login (app/auth.py)

* Newer Supabase projects sign with an asymmetric key pair (ES256 or RS256). Set `SUPABASE_URL`; the public keys are downloaded from
  `<SUPABASE_URL>/auth/v1/.well-known/jwks.json` and cached by PyJWT. No secret needed.
* Older projects sign with a shared secret (HS256). Set `SUPABASE_JWT_SECRET` as well. Without it, HS256 tokens are refused.
* Allowed algorithms are a fixed list; "none" and anything else is refused. An HS256 token is never checked with a public key.
* `exp`, `aud` (authenticated), `iss` (`<SUPABASE_URL>/auth/v1`) and `sub` (a UUID) must be present and correct. Anonymous sign-ins and tokens without an e-mail are refused.
* Key server unreachable -> 503 (not 401), so a client does not think its login is wrong.
* There is NO development bypass. Tests replace the verifier with `app.dependency_overrides`; nothing in the shipped code can skip the check.

How to find which kind your project uses: Supabase dashboard > Project Settings > JWT Keys. If it lists signing keys (ECC P-256 / RSA), use
`SUPABASE_URL` only. If it shows only a "legacy JWT secret", also set `SUPABASE_JWT_SECRET`. (Verified on 2026-12-19: this project signs with ES256 and publishes its key at that address; a real token was accepted.)

## 5. Limits and safety

| What | Limit | Where |
|---|---|---|
| JSON body | 64 KB (413) | `request_guard`, from the Content-Length header |
| Upload | 10 MB, checked while streaming (413); PDF, DOCX, TXT only; first bytes must match the type; DOCX unpacked size capped | `services/uploads.py` |
| Brief | 4,000 characters (422) | schema + `clean_brief` |
| Generate | 5 per minute per user (429 + Retry-After) | `rate_limit_generate_per_minute` |
| Upload | 10 per minute per user | `rate_limit_upload_per_minute` |
| Everything else | 120 per minute per user | `rate_limit_default_per_minute` |

Errors are uniform JSON `{"detail", "request_id"}`. A 500 never shows the cause. The log gets the error CLASS and the request id, never the message
(database messages can contain row values), never a brief, a document, a prompt, a model answer or a token.
The interactive `/docs` page is on only when `APP_ENV=development`.

## 6. Honest limits (not done, or not verifiable here)

* **The running API needs `APP_DATABASE_URL`.** Without the restricted role the API answers 503. It deliberately does not fall back to the owner connection. Set it up with `python scripts\setup_app_role.py`.
* **Rate limit counters are per process.** With several server copies the real limit is the limit times the copies. Phase 9.
* **No limit on requests with no token.** An attacker can still make the server verify garbage tokens. A reverse proxy or the host's limiter should cover that; Phase 9/10.
* **Chunked bodies without Content-Length** skip the early size check for JSON (uploads are still capped while streaming).
* **No CORS configuration.** The Streamlit frontend (phase 8) talks to the API from the server side, not from browser JavaScript. If a browser app ever calls the API directly, CORS needs adding.
* **Suspended users.** The API does not look at `profiles.status`; a suspended person who still has a valid token and an active membership is not blocked yet.
* **Prompt version** `proposal-v1` is a label stored with each run. It is not derived from the prompt text, so change it by hand when the prompt changes.
* **Token counts and cost** are not recorded (the model interface returns only text). `usage_events` keeps timings and status. Cost tracking is Phase 9.
* **Caching:** none. I planned a cache but dropped it: the only slow, pure step is embedding the question, and a cache of organization data would need invalidation by knowledge-base version and must never be shared between organizations. Not worth the risk before measuring a real need.
* **Invitations, member management, services and prices, proposal editing and versions 2+** have no endpoints yet (the tables exist).

## 7. What was run by hand on the real project (2026-12-19)
Against Supabase (session pooler), as the restricted role, with a real Supabase access token (ES256):
`GET /v1/me` (profile created), create organization, upload of the 12 fictional sample documents (36 chunks), create client, generate a proposal
(Gemini; stored as draft, needs_review False), draft -> review -> approved, an illegal move (approved -> draft) refused with the rule in plain words,
a request with no token refused (401), an expired token refused with a clear message, uploads beyond 10 per minute refused (429),
unsupported file types refused (422).
Not checked by hand: the prices inside the generated proposal against the documents (the owner reads them), a second user trying to read the first user's
organization, the 413 and zip-bomb paths (tested only in the sandbox), and anything with more than one server copy.
Problems met on the way (all fixed): a `SUPABASE_URL` line written without the project ref; on Supabase ALTER ROLE may not mention SUPERUSER or
BYPASSRLS (the owner is not a true superuser), so `setup_app_role.py` sets only the password; a role password typed by hand in the SQL Editor
did not match `.env`, which is why the script now reads the password from `APP_DATABASE_URL` instead of the clipboard.

## 8. Editing, versions, regenerate, export (Set A)
- Every save is a NEW version; old versions are never changed. `base_version_no` must be the version you were looking at, otherwise 409 ("reload it"), so two people cannot silently overwrite each other.
- Only draft and review proposals can get new versions. Approved proposals are frozen.
- An edit cannot invent a source: a statement may cite only labels (C1, C2...) the proposal already has, and the document name and page are looked up again by the server. The stored passage is used only if it still matches the hash saved when the proposal was made.
- A price becomes `verified` only if the cited passage really contains it. Otherwise it is `unconfirmed` ("To be confirmed", no total), unless the person sets `confirm: true`, which makes it `manual` (shown as "confirmed by hand", never as verified).
- Regenerate keeps the original brief and adds your feedback as clearly labelled data; the rules and checks are the same as for a first draft. The feedback text is not written to audit or usage tables.
- Export is built only from the stored version, nothing is recalculated. Unconfirmed prices never print as numbers; one-time and monthly are never added together.
- Needs migration `010_audit_actions.sql` (adds five audit action names; no data touched).
- Tested in the Claude sandbox with a real PostgreSQL 16, restricted role, fake login and scripted model: 21 tests in `tests/test_api_set_a.py`. NOT yet run by you on your Supabase project.
