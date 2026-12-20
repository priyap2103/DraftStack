"""SQL for clients, proposals and the operations records (runs, usage, audit).

Same rules as repository.py: every query names the organization, values go in as %s parameters, nothing is logged, and no brief or
document text is ever written to a log. These functions run inside acting_as(): the database ALSO filters by the user's memberships
(row-level security), so a mistake here cannot show another organization's data.
"""
import hashlib
import json
from uuid import UUID

import psycopg

from app.database.repository import SearchHit
from app.services import guardrails
from app.services.proposal_models import Citation, Proposal

BILLING_TO_DB = {"one-time": "one_time", "monthly": "monthly"}


# ---- clients ----------------------------------------------------------------------------------------------------------------
def create_client(conn: psycopg.Connection, org: UUID, user: UUID, name: str, industry: str | None, website: str | None,
                  notes: str | None) -> dict:
    row = conn.execute(
        "insert into clients (organization_id, name, industry, website, notes, created_by) values (%s, %s, %s, %s, %s, %s)"
        " returning id, name, industry, website, notes, created_at", (org, name, industry, website, notes, user)).fetchone()
    return _client(row)


def list_clients(conn: psycopg.Connection, org: UUID) -> list[dict]:
    rows = conn.execute("select id, name, industry, website, notes, created_at from clients"
                        " where organization_id = %s order by lower(name)", (org,)).fetchall()
    return [_client(r) for r in rows]


def client_name(conn: psycopg.Connection, org: UUID, client_id: UUID) -> str | None:
    """The client's name, or None if there is no such client in this organization."""
    row = conn.execute("select name from clients where id = %s and organization_id = %s", (client_id, org)).fetchone()
    return row[0] if row else None


def _client(r) -> dict:
    return {"id": r[0], "name": r[1], "industry": r[2], "website": r[3], "notes": r[4], "created_at": r[5]}


# ---- generation inputs ------------------------------------------------------------------------------------------------------
def knowledge_base_version(conn: psycopg.Connection, org: UUID) -> int | None:
    row = conn.execute("select version from knowledge_base_versions where organization_id = %s", (org,)).fetchone()
    return row[0] if row else None


# ---- saving a generated proposal ---------------------------------------------------------------------------------------------
def _labels_used(proposal: Proposal) -> list[str]:
    seen: list[str] = []
    cites: list[Citation] = []
    for item in [*proposal.scope, *proposal.assumptions, *proposal.exclusions, *([proposal.timeline] if proposal.timeline else [])]:
        cites += item.citations
    cites += [line.citation for line in proposal.line_items if line.citation]
    for c in cites:
        if c.label not in seen:
            seen.append(c.label)
    return seen


def _insert_version(conn: psycopg.Connection, org: UUID, user: UUID, proposal_id: UUID, version_no: int, proposal: Proposal,
                    origin: str, llm_provider: str | None, llm_model: str | None, prompt_version: str | None,
                    kb_version: int | None) -> UUID:
    """One version row plus its line items. The database trigger checks the number and moves proposals.current_version_no."""
    version_id = conn.execute(
        "insert into proposal_versions (proposal_id, organization_id, version_no, proposal_json, origin, llm_provider, llm_model,"
        "                               prompt_version, knowledge_base_version, created_by)"
        " values (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s) returning id",
        (proposal_id, org, version_no, json.dumps(proposal.model_dump(mode="json")), origin, llm_provider, llm_model, prompt_version,
         kb_version, user)).fetchone()[0]
    with conn.cursor() as cur:
        cur.executemany(
            "insert into proposal_line_items (proposal_version_id, organization_id, position, description, quantity, unit_price,"
            "                                 billing_type, source_label, verified, review_reason)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(version_id, org, i, line.service[:500], line.quantity, line.unit_price, BILLING_TO_DB[line.billing],
              line.citation.label if line.citation else None, line.verified,
              (line.review_reason or None) and line.review_reason[:300])
             for i, line in enumerate(proposal.line_items, start=1)])
    conn.execute("update proposals set needs_review = %s where id = %s and organization_id = %s",
                 (proposal.needs_review, proposal_id, org))
    return version_id


def _sources_from_hits(conn: psycopg.Connection, org: UUID, version_id: UUID, proposal: Proposal, hits: list[SearchHit]) -> None:
    label_map = guardrails.build_label_map(hits)
    labels = _labels_used(proposal)
    doc_ids = list({label_map[label].document_id for label in labels})
    current_versions = dict(conn.execute("select id, current_version_id from documents"
                                         " where organization_id = %s and id = any(%s)", (org, doc_ids)).fetchall()) if doc_ids else {}
    # A source row keeps WHERE a fact came from (name, page, chunk id) and a hash of the passage, never the passage itself.
    with conn.cursor() as cur:
        cur.executemany(
            "insert into proposal_sources (proposal_version_id, organization_id, label, document_id, document_version_id,"
            "                              document_name, page_number, chunk_id, content_sha256)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(version_id, org, label, label_map[label].document_id, current_versions.get(label_map[label].document_id),
              label_map[label].document_name, label_map[label].page_number, label_map[label].chunk_id,
              hashlib.sha256(label_map[label].text.encode("utf-8")).hexdigest()) for label in labels])


def save_generated_proposal(conn: psycopg.Connection, org: UUID, user: UUID, client_id: UUID, title: str, brief: str,
                            proposal: Proposal, hits: list[SearchHit], llm_provider: str, llm_model: str,
                            prompt_version: str, kb_version: int | None) -> UUID:
    """Brief, proposal, version 1, its line items and its sources, in the caller's transaction (all or nothing)."""
    brief_id = conn.execute("insert into client_briefs (organization_id, client_id, brief_text, created_by)"
                            " values (%s, %s, %s, %s) returning id", (org, client_id, brief, user)).fetchone()[0]
    proposal_id = conn.execute(
        "insert into proposals (organization_id, client_id, client_brief_id, title, needs_review, created_by)"
        " values (%s, %s, %s, %s, %s, %s) returning id", (org, client_id, brief_id, title, proposal.needs_review, user)).fetchone()[0]
    version_id = _insert_version(conn, org, user, proposal_id, 1, proposal, "generated", llm_provider, llm_model, prompt_version, kb_version)
    _sources_from_hits(conn, org, version_id, proposal, hits)
    return proposal_id


# ---- new versions of an existing proposal ------------------------------------------------------------------------------------------
EDITABLE = ("draft", "review")


def lock_proposal(conn: psycopg.Connection, org: UUID, proposal_id: UUID) -> dict | None:
    """Read the proposal row and lock it until the transaction ends, so two saves cannot both become 'the next version'."""
    r = conn.execute("select p.status, p.current_version_no, p.client_brief_id, p.title, v.id from proposals p"
                     " left join proposal_versions v on v.proposal_id = p.id and v.version_no = p.current_version_no"
                     " where p.id = %s and p.organization_id = %s for update of p", (proposal_id, org)).fetchone()
    return None if r is None else {"status": r[0], "current_version_no": r[1], "brief_id": r[2], "title": r[3], "version_id": r[4]}


def brief_text(conn: psycopg.Connection, org: UUID, brief_id: UUID | None) -> str | None:
    if brief_id is None:
        return None
    row = conn.execute("select brief_text from client_briefs where id = %s and organization_id = %s", (brief_id, org)).fetchone()
    return row[0] if row else None


def version_label_map(conn: psycopg.Connection, org: UUID, version_id: UUID) -> dict[str, SearchHit]:
    """The sources of one version as SearchHit objects, so edits can be checked by the same guardrails as a generated draft.
    The passage text is read from the stored chunk, but ONLY if it still hashes to what was recorded when the proposal was made.
    If the document was deleted or changed since, the text is left empty, so a price can no longer be 'verified' against it."""
    rows = conn.execute(
        "select s.label, s.document_id, s.document_name, s.page_number, s.chunk_id, s.content_sha256, c.id, c.chunk_index, c.text"
        " from proposal_sources s left join chunks c on c.organization_id = s.organization_id and c.document_id = s.document_id"
        "                                           and c.chunk_id = s.chunk_id"
        " where s.proposal_version_id = %s and s.organization_id = %s order by s.label", (version_id, org)).fetchall()
    out: dict[str, SearchHit] = {}
    for label, doc_id, doc_name, page, chunk_id, sha, chunk_row, chunk_index, text in rows:
        intact = text is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() == sha
        out[label] = SearchHit(chunk_row_id=chunk_row or UUID(int=0), document_id=doc_id or UUID(int=0), document_name=doc_name,
                               chunk_id=chunk_id, chunk_index=chunk_index or 0, page_number=page, text=text if intact else "",
                               distance=0.0)
    return out


def save_edited_version(conn: psycopg.Connection, org: UUID, user: UUID, proposal_id: UUID, previous_version_id: UUID,
                        version_no: int, proposal: Proposal) -> UUID:
    version_id = _insert_version(conn, org, user, proposal_id, version_no, proposal, "edited", None, None, None, None)
    used = _labels_used(proposal)
    if used:   # carry over the source rows of the labels that are still cited
        conn.execute(
            "insert into proposal_sources (proposal_version_id, organization_id, label, document_id, document_version_id,"
            "                              document_name, page_number, chunk_id, content_sha256)"
            " select %s, organization_id, label, document_id, document_version_id, document_name, page_number, chunk_id, content_sha256"
            " from proposal_sources where proposal_version_id = %s and organization_id = %s and label = any(%s)",
            (version_id, previous_version_id, org, used))
    return version_id


def save_regenerated_version(conn: psycopg.Connection, org: UUID, user: UUID, proposal_id: UUID, version_no: int, proposal: Proposal,
                             hits: list[SearchHit], llm_provider: str, llm_model: str, prompt_version: str,
                             kb_version: int | None) -> UUID:
    version_id = _insert_version(conn, org, user, proposal_id, version_no, proposal, "generated", llm_provider, llm_model,
                                 prompt_version, kb_version)
    _sources_from_hits(conn, org, version_id, proposal, hits)
    return version_id


def list_versions(conn: psycopg.Connection, org: UUID, proposal_id: UUID) -> list[dict]:
    rows = conn.execute(
        "select version_no, origin, created_by, created_at, llm_model, (proposal_json ->> 'needs_review')::boolean"
        " from proposal_versions where proposal_id = %s and organization_id = %s order by version_no desc", (proposal_id, org)).fetchall()
    return [{"version_no": r[0], "origin": r[1], "created_by": r[2], "created_at": r[3], "llm_model": r[4], "needs_review": r[5]}
            for r in rows]


def get_version(conn: psycopg.Connection, org: UUID, proposal_id: UUID, version_no: int) -> dict | None:
    r = conn.execute(
        "select v.version_no, v.origin, v.created_by, v.created_at, v.proposal_json, p.title, p.status, c.name"
        " from proposal_versions v join proposals p on p.id = v.proposal_id and p.organization_id = v.organization_id"
        " join clients c on c.id = p.client_id and c.organization_id = p.organization_id"
        " where v.proposal_id = %s and v.organization_id = %s and v.version_no = %s", (proposal_id, org, version_no)).fetchone()
    if r is None:
        return None
    return {"version_no": r[0], "origin": r[1], "created_by": r[2], "created_at": r[3], "proposal": r[4], "title": r[5],
            "status": r[6], "client_name": r[7]}


# ---- deleting ------------------------------------------------------------------------------------------------------------------------
def proposal_status(conn: psycopg.Connection, org: UUID, proposal_id: UUID) -> str | None:
    row = conn.execute("select status from proposals where id = %s and organization_id = %s", (proposal_id, org)).fetchone()
    return row[0] if row else None


def delete_proposal(conn: psycopg.Connection, org: UUID, proposal_id: UUID) -> bool:
    """False if row-level security hid the row from the delete (only the creator or a manager may delete)."""
    return conn.execute("delete from proposals where id = %s and organization_id = %s", (proposal_id, org)).rowcount == 1


def client_exists(conn: psycopg.Connection, org: UUID, client_id: UUID) -> bool:
    return client_name(conn, org, client_id) is not None


def delete_client(conn: psycopg.Connection, org: UUID, client_id: UUID) -> bool:
    return conn.execute("delete from clients where id = %s and organization_id = %s", (client_id, org)).rowcount == 1


# ---- reading proposals -------------------------------------------------------------------------------------------------------
def list_proposals(conn: psycopg.Connection, org: UUID) -> list[dict]:
    rows = conn.execute(
        "select p.id, p.title, p.status, p.needs_review, p.current_version_no, p.client_id, c.name, p.created_at, p.updated_at"
        " from proposals p join clients c on c.id = p.client_id and c.organization_id = p.organization_id"
        " where p.organization_id = %s order by p.created_at desc limit 200", (org,)).fetchall()
    return [{"id": r[0], "title": r[1], "status": r[2], "needs_review": r[3], "current_version_no": r[4], "client_id": r[5],
             "client_name": r[6], "created_at": r[7], "updated_at": r[8]} for r in rows]


def get_proposal(conn: psycopg.Connection, org: UUID, proposal_id: UUID) -> dict | None:
    r = conn.execute(
        "select p.id, p.title, p.status, p.needs_review, p.current_version_no, p.client_id, p.created_at, p.updated_at,"
        "       v.proposal_json, v.origin, v.llm_model, v.created_at"
        " from proposals p left join proposal_versions v on v.proposal_id = p.id and v.version_no = p.current_version_no"
        " where p.id = %s and p.organization_id = %s", (proposal_id, org)).fetchone()
    if r is None:
        return None
    return {"id": r[0], "title": r[1], "status": r[2], "needs_review": r[3], "current_version_no": r[4], "client_id": r[5],
            "created_at": r[6], "updated_at": r[7], "proposal": r[8],
            "version": {"origin": r[9], "llm_model": r[10], "created_at": r[11]} if r[9] else None}


# ---- changing status -----------------------------------------------------------------------------------------------------------
def change_status(conn: psycopg.Connection, org: UUID, user: UUID, proposal_id: UUID, new_status: str,
                  comment: str | None) -> bool:
    """False if the proposal does not exist. The database refuses an illegal move (see guard_proposal_status) with a clear message."""
    row = conn.execute("select current_version_no from proposals where id = %s and organization_id = %s for update",
                       (proposal_id, org)).fetchone()
    if row is None:
        return False
    conn.execute("update proposals set status = %s where id = %s and organization_id = %s", (new_status, proposal_id, org))
    if new_status in ("approved", "rejected"):
        conn.execute(
            "insert into proposal_approvals (proposal_version_id, organization_id, approved_by, decision, comment)"
            " select id, organization_id, %s, %s, %s from proposal_versions"
            " where proposal_id = %s and organization_id = %s and version_no = %s",
            (user, new_status, comment, proposal_id, org, row[0]))
    if new_status in ("approved", "sent"):
        audit(conn, org, user, f"proposal_{new_status}", "proposal", proposal_id)
    return True


# ---- operations records (no content, only ids, counts, codes and timings) -----------------------------------------------------
def audit(conn: psycopg.Connection, org: UUID, user: UUID, action: str, entity_type: str, entity_id: UUID | None) -> None:
    conn.execute("insert into audit_logs (organization_id, actor_user_id, action, entity_type, entity_id) values (%s, %s, %s, %s, %s)",
                 (org, user, action, entity_type, entity_id))


def record_usage(conn: psycopg.Connection, org: UUID, user: UUID, kind: str, status: str, latency_ms: int,
                 llm_provider: str | None = None, llm_model: str | None = None, request_id: UUID | None = None) -> None:
    conn.execute("insert into usage_events (organization_id, user_id, kind, llm_provider, llm_model, latency_ms, status, request_id)"
                 " values (%s, %s, %s, %s, %s, %s, %s, %s)", (org, user, kind, llm_provider, llm_model, latency_ms, status, request_id))


def record_generation_run(conn: psycopg.Connection, org: UUID, user: UUID, proposal_id: UUID | None, llm_provider: str,
                          llm_model: str, prompt_version: str, kb_version: int | None, status: str, validation_status: str | None,
                          duration_ms: int, hits: list[SearchHit], error_class: str | None = None) -> None:
    """Chunk ids and distances only (never chunk text, never the brief, never the model's answer)."""
    retrieval = [{"chunk_id": h.chunk_id, "distance": round(h.distance, 4)} for h in hits]
    conn.execute(
        "insert into generation_runs (organization_id, user_id, proposal_id, llm_provider, llm_model, prompt_version,"
        "                             knowledge_base_version, status, validation_status, duration_ms, retrieval, error_class)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)",
        (org, user, proposal_id, llm_provider, llm_model, prompt_version, kb_version, status, validation_status, duration_ms,
         json.dumps(retrieval), error_class))
