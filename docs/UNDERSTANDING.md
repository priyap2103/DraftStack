# How DraftStack works, in plain words

Read this top to bottom once, then use it as a map. Every section says WHAT happens, WHY it was built that way, and WHERE the code is.

## 1. The big idea
A freelancer or small agency pastes a client's brief. DraftStack finds the relevant parts of the agency's OWN documents (price lists, past proposals), asks a language model to write a proposal from only those parts, and then checks the result with ordinary code. The model is never trusted with money.

## 2. The RAG pipeline (documents -> proposal)
1. Upload: a file is checked (name, type, size, real file signature) and its text is extracted. (`services/uploads.py`)
2. Chunk: text is cut into pieces of about 800 characters with 150 overlap, so a sentence cut at the edge still appears whole in the next piece.
3. Embed: each piece becomes 384 numbers (`all-MiniLM-L6-v2`). Pieces with similar meaning get similar numbers.
4. Store: pieces and numbers go to Postgres with the pgvector extension.
5. Retrieve: the brief is embedded the same way; the 4 nearest pieces (cosine distance) are fetched.
6. Generate: the model gets the brief and those pieces, labelled C1, C2... and must answer in JSON.
7. Check (`services/guardrails.py`): code, not the model, checks every citation exists and every price appears in the cited piece. Prices that cannot be found are shown as "To be confirmed" and the proposal is flagged needs_review. Totals are added with exact decimals, one-time and monthly kept apart.
WHY: a model can sound sure and be wrong about a price. Checking in code makes the dangerous part testable.

## 3. Who can see what (multi-tenancy)
Every row belongs to an organization. Two walls protect it:
- Wall 1, the API: a request carries a Supabase login token. The server verifies it (signature, expiry, audience, issuer) and takes the user id ONLY from it. Then it checks membership and role (404 if you are not a member, 403 if your role is too low). (`auth.py`, `api/deps.py`)
- Wall 2, the database: row-level security policies. The API connects as a restricted role, and before each request sets "who is acting" for that transaction. Even a bug in wall 1 cannot read another organization's rows.
WHY two: if one has a mistake, the other still holds.

## 4. Proposal life
draft -> review -> approved -> sent -> accepted (plus rejected and archived). The database enforces which moves are legal, who may approve (managers), and refuses approving a proposal with unconfirmed prices. Approved proposals are frozen.

## 5. Versions (new in this step)
Each proposal keeps a numbered history. Nothing is overwritten.
- Generate = version 1. Edit = next version (origin "edited"). Regenerate = next version (origin "generated").
- Saving sends `base_version_no`. If someone saved meanwhile, you get 409. This is optimistic concurrency: cheap, no locks held while a person types.
- On edit, the server recomputes totals, citations and needs_review. The browser can only say "I confirm this price" for a price no document shows; it is then labelled "confirmed by hand", a different status from "verified".
- Regenerate: the model is called outside any database transaction (a slow model call must not hold the database), then the result is saved in a short transaction.

## 6. Export
`services/export_docx.py` writes a Word file from the stored version only. DRAFT banner unless approved; unconfirmed prices read "To be confirmed"; a Sources list explains every [C1].

## 7. Records and privacy
audit_logs, usage_events and generation_runs hold ids, timings and counts, never brief text or document text. Audit actions are limited by a database check, which is why adding new actions needed migration 010.

## 8. Words to know for interviews
RAG, embedding, cosine distance, chunk overlap, JWT and JWKS, algorithm allow-list, row-level security, SECURITY DEFINER, optimistic concurrency, idempotent migration, rate limiting, prompt injection (documents and feedback are passed as labelled data).

## 9. Where to start reading the code
`main.py` -> `routes/proposals.py` -> `services/proposal.py` -> `services/guardrails.py` -> `database/proposals_repo.py` -> the migrations in order.
