"""Generating, reading and moving proposals through their life (draft -> review -> approved -> sent ...)."""
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError

from app.ai.embeddings import EmbeddingProvider
from app.ai.llm import LLMError, LLMProvider
from app.api.deps import (acting_as, check_access, current_user, embedder_dep, get_db, limit_default, limit_generate, llm_dep,
                          settings_dep)
from app.api.schemas import GenerateRequest, RegenerateRequest, StatusChange
from app.auth import AuthUser
from app.config import Settings
from app.database import proposals_repo as repo
from app.services.export_docx import build_docx
from app.services.proposal import DraftParseError, clean_brief, clean_feedback, generate_proposal
from app.services.proposal_edit import EditProposal, apply_edit
from app.services.proposal_models import Proposal
from app.services.uploads import safe_name
from app.services.retrieval import MAX_QUESTION_CHARS, retrieve

router = APIRouter(prefix="/v1/organizations/{org_id}/proposals", tags=["proposals"])

PROMPT_VERSION = "proposal-v1"   # bump when the instructions in app/services/proposal.py change, so old runs stay explainable
# Who may make each move (the database ALSO enforces which moves are legal at all).
ROLE_FOR_STATUS = {"approved": "manager", "rejected": "manager", "sent": "manager", "accepted": "manager"}


@router.post("", status_code=201)
def generate(org_id: UUID, body: GenerateRequest, request: Request, user: AuthUser = Depends(current_user),
             _=Depends(limit_generate), conn=Depends(get_db), embedder: EmbeddingProvider = Depends(embedder_dep),
             llm: LLMProvider = Depends(llm_dep), settings: Settings = Depends(settings_dep)) -> dict:
    brief = clean_brief(body.brief)
    request_id = UUID(request.state.request_id)
    provider, model = settings.llm_provider, getattr(llm, "model_name", "unknown")

    # Step 1 (short transaction): am I allowed, does the client exist, what do the documents say?
    with acting_as(conn, user):
        check_access(conn, org_id)
        client = repo.client_name(conn, org_id, body.client_id)
        if client is None:
            raise HTTPException(404, "Client not found.")
        hits = retrieve(conn, org_id, embedder, brief[:MAX_QUESTION_CHARS], settings.retrieval_top_k)
        kb_version = repo.knowledge_base_version(conn, org_id)
    if not hits:
        raise HTTPException(409, "This organization has no documents to base a proposal on. Upload some first.")

    # Step 2 (NO database transaction open): the slow model call. Holding a transaction for 30 seconds would waste a connection.
    started = time.perf_counter()
    try:
        proposal = generate_proposal(brief, hits, llm)
    except LLMError as exc:
        ms = int((time.perf_counter() - started) * 1000)
        with acting_as(conn, user):
            repo.record_generation_run(conn, org_id, user.id, None, provider, model, PROMPT_VERSION, kb_version,
                                       "invalid_output" if isinstance(exc, DraftParseError) else "error", None, ms, hits,
                                       type(exc).__name__)
            repo.record_usage(conn, org_id, user.id, "generate", "error", ms, provider, model, request_id)
        raise
    ms = int((time.perf_counter() - started) * 1000)

    # Step 3 (one transaction): save everything or nothing.
    with acting_as(conn, user):
        proposal_id = repo.save_generated_proposal(conn, org_id, user.id, body.client_id, body.title or f"Proposal for {client}",
                                                   brief, proposal, hits, provider, model, PROMPT_VERSION, kb_version)
        repo.record_generation_run(conn, org_id, user.id, proposal_id, provider, model, PROMPT_VERSION, kb_version, "ok",
                                   "flagged" if proposal.needs_review else "passed", ms, hits)
        repo.record_usage(conn, org_id, user.id, "generate", "ok", ms, provider, model, request_id)
        repo.audit(conn, org_id, user.id, "proposal_created", "proposal", proposal_id)
    return {"proposal_id": proposal_id, "status": "draft", "needs_review": proposal.needs_review,
            "proposal": proposal.model_dump(mode="json")}


@router.get("")
def list_proposals(org_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db), _=Depends(limit_default)) -> list[dict]:
    with acting_as(conn, user):
        check_access(conn, org_id)
        return repo.list_proposals(conn, org_id)


@router.get("/{proposal_id}")
def get_proposal(org_id: UUID, proposal_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                 _=Depends(limit_default)) -> dict:
    with acting_as(conn, user):
        check_access(conn, org_id)
        found = repo.get_proposal(conn, org_id, proposal_id)
    if found is None:
        raise HTTPException(404, "Proposal not found.")
    return found


@router.post("/{proposal_id}/status")
def change_status(org_id: UUID, proposal_id: UUID, body: StatusChange, user: AuthUser = Depends(current_user),
                  conn=Depends(get_db), _=Depends(limit_default)) -> dict:
    with acting_as(conn, user):
        check_access(conn, org_id, ROLE_FOR_STATUS.get(body.status, "member"))
        if not repo.change_status(conn, org_id, user.id, proposal_id, body.status, body.comment):
            raise HTTPException(404, "Proposal not found.")
    return {"proposal_id": proposal_id, "status": body.status}


# ---- versions: edit, list, read -----------------------------------------------------------------------------------------------------
def _normalised(stored: dict) -> dict:
    """Stored JSON through the model, so old versions gain newer fields (price_status). If it no longer fits, return it as stored."""
    try:
        return Proposal.model_validate(stored).model_dump(mode="json")
    except ValidationError:
        return stored


def _must_be_editable(row: dict | None, base_version_no: int | None = None) -> dict:
    if row is None:
        raise HTTPException(404, "Proposal not found.")
    if row["status"] not in repo.EDITABLE:
        raise HTTPException(409, f"This proposal is {row['status']}. Only a draft or a proposal in review can get a new version.")
    if base_version_no is not None and base_version_no != row["current_version_no"]:
        raise HTTPException(409, f"This proposal changed: it is now version {row['current_version_no']}. Reload it before saving.")
    return row


@router.put("/{proposal_id}")
def edit_proposal(org_id: UUID, proposal_id: UUID, body: EditProposal, user: AuthUser = Depends(current_user),
                  conn=Depends(get_db), _=Depends(limit_default)) -> dict:
    """Save a person's edits as the NEXT version. Totals, sources and needs_review are recomputed here, not taken from the request."""
    with acting_as(conn, user):
        check_access(conn, org_id)
        row = _must_be_editable(repo.lock_proposal(conn, org_id, proposal_id), body.base_version_no)
        proposal = apply_edit(body, repo.version_label_map(conn, org_id, row["version_id"]))
        version_no = row["current_version_no"] + 1
        repo.save_edited_version(conn, org_id, user.id, proposal_id, row["version_id"], version_no, proposal)
        repo.audit(conn, org_id, user.id, "proposal_edited", "proposal", proposal_id)
    return {"proposal_id": proposal_id, "version_no": version_no, "needs_review": proposal.needs_review,
            "proposal": proposal.model_dump(mode="json")}


@router.get("/{proposal_id}/versions")
def list_versions(org_id: UUID, proposal_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                  _=Depends(limit_default)) -> list[dict]:
    with acting_as(conn, user):
        check_access(conn, org_id)
        if repo.proposal_status(conn, org_id, proposal_id) is None:
            raise HTTPException(404, "Proposal not found.")
        return repo.list_versions(conn, org_id, proposal_id)


@router.get("/{proposal_id}/versions/{version_no}")
def get_version(org_id: UUID, proposal_id: UUID, version_no: int, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                _=Depends(limit_default)) -> dict:
    with acting_as(conn, user):
        check_access(conn, org_id)
        found = repo.get_version(conn, org_id, proposal_id, version_no)
    if found is None:
        raise HTTPException(404, "Version not found.")
    found["proposal"] = _normalised(found["proposal"])
    return found


# ---- regenerate with feedback ------------------------------------------------------------------------------------------------------------
@router.post("/{proposal_id}/regenerate", status_code=201)
def regenerate(org_id: UUID, proposal_id: UUID, body: RegenerateRequest, request: Request, user: AuthUser = Depends(current_user),
               _=Depends(limit_generate), conn=Depends(get_db), embedder: EmbeddingProvider = Depends(embedder_dep),
               llm: LLMProvider = Depends(llm_dep), settings: Settings = Depends(settings_dep)) -> dict:
    """A new version written by the model again, from the original brief plus the person's feedback. Same retrieval and guardrails."""
    feedback = clean_feedback(body.feedback)
    request_id = UUID(request.state.request_id)
    provider, model = settings.llm_provider, getattr(llm, "model_name", "unknown")
    version_label = PROMPT_VERSION + "+feedback"

    with acting_as(conn, user):
        check_access(conn, org_id)
        row = _must_be_editable(repo.lock_proposal(conn, org_id, proposal_id), body.base_version_no)
        brief = repo.brief_text(conn, org_id, row["brief_id"])
        if brief is None:
            raise HTTPException(409, "The original brief is no longer stored, so this proposal cannot be regenerated.")
        hits = retrieve(conn, org_id, embedder, brief[:MAX_QUESTION_CHARS], settings.retrieval_top_k)
        kb_version = repo.knowledge_base_version(conn, org_id)
    if not hits:
        raise HTTPException(409, "This organization has no documents to base a proposal on. Upload some first.")

    started = time.perf_counter()
    try:
        proposal = generate_proposal(brief, hits, llm, feedback)
    except LLMError as exc:
        ms = int((time.perf_counter() - started) * 1000)
        with acting_as(conn, user):
            repo.record_generation_run(conn, org_id, user.id, proposal_id, provider, model, version_label, kb_version,
                                       "invalid_output" if isinstance(exc, DraftParseError) else "error", None, ms, hits,
                                       type(exc).__name__)
            repo.record_usage(conn, org_id, user.id, "generate", "error", ms, provider, model, request_id)
        raise
    ms = int((time.perf_counter() - started) * 1000)

    with acting_as(conn, user):   # lock again: someone may have saved while the model was working
        row = _must_be_editable(repo.lock_proposal(conn, org_id, proposal_id), body.base_version_no)
        version_no = row["current_version_no"] + 1
        repo.save_regenerated_version(conn, org_id, user.id, proposal_id, version_no, proposal, hits, provider, model,
                                      version_label, kb_version)
        repo.record_generation_run(conn, org_id, user.id, proposal_id, provider, model, version_label, kb_version, "ok",
                                   "flagged" if proposal.needs_review else "passed", ms, hits)
        repo.record_usage(conn, org_id, user.id, "generate", "ok", ms, provider, model, request_id)
        repo.audit(conn, org_id, user.id, "proposal_regenerated", "proposal", proposal_id)
    return {"proposal_id": proposal_id, "version_no": version_no, "needs_review": proposal.needs_review,
            "proposal": proposal.model_dump(mode="json")}


# ---- export ------------------------------------------------------------------------------------------------------------------------------------
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/{proposal_id}/export")
def export_proposal(org_id: UUID, proposal_id: UUID, format: str = Query("docx", pattern="^docx$"),
                    version: int | None = Query(None, ge=1), user: AuthUser = Depends(current_user), conn=Depends(get_db),
                    _=Depends(limit_default)) -> Response:
    with acting_as(conn, user):
        check_access(conn, org_id)
        current = repo.get_proposal(conn, org_id, proposal_id)
        if current is None:
            raise HTTPException(404, "Proposal not found.")
        found = repo.get_version(conn, org_id, proposal_id, version or current["current_version_no"])
        if found is None:
            raise HTTPException(404, "Version not found.")
        repo.audit(conn, org_id, user.id, "proposal_exported", "proposal", proposal_id)
    proposal = Proposal.model_validate(found["proposal"])
    data = build_docx(found["title"], found["client_name"], found["status"], found["version_no"], proposal)
    filename = safe_name(f"{found['title']} v{found['version_no']}.docx")
    return Response(data, media_type=DOCX_TYPE, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---- delete (drafts only; the database refuses anything else) -----------------------------------------------------------------------
@router.delete("/{proposal_id}", status_code=204)
def delete_proposal(org_id: UUID, proposal_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                    _=Depends(limit_default)) -> Response:
    with acting_as(conn, user):
        check_access(conn, org_id)
        status = repo.proposal_status(conn, org_id, proposal_id)
        if status is None:
            raise HTTPException(404, "Proposal not found.")
        if status != "draft":
            raise HTTPException(409, f"Only a draft proposal can be deleted. This one is {status}. Archive it instead.")
        if not repo.delete_proposal(conn, org_id, proposal_id):
            raise HTTPException(403, "Only the person who created the proposal, or a manager, can delete it.")
        repo.audit(conn, org_id, user.id, "proposal_deleted", "proposal", proposal_id)
    return Response(status_code=204)
