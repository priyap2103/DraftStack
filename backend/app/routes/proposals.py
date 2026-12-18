"""Generating, reading and moving proposals through their life (draft -> review -> approved -> sent ...)."""
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.ai.embeddings import EmbeddingProvider
from app.ai.llm import LLMError, LLMProvider
from app.api.deps import (acting_as, check_access, current_user, embedder_dep, get_db, limit_default, limit_generate, llm_dep,
                          settings_dep)
from app.api.schemas import GenerateRequest, StatusChange
from app.auth import AuthUser
from app.config import Settings
from app.database import proposals_repo as repo
from app.services.proposal import DraftParseError, clean_brief, generate_proposal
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
