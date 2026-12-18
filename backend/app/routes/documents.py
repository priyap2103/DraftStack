"""The knowledge base: upload, list and delete documents of ONE organization (the organization is in the URL)."""
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile

from app.ai.embeddings import EmbeddingProvider
from app.api.deps import acting_as, check_access, current_user, embedder_dep, get_db, limit_default, limit_upload, settings_dep
from app.auth import AuthUser
from app.config import Settings
from app.database import proposals_repo as ops
from app.database import repository
from app.services.knowledge_base import add_document
from app.services.uploads import UploadTooLarge, received_file

router = APIRouter(prefix="/v1/organizations/{org_id}/documents", tags=["documents"])


def _public(d: repository.DocumentRecord) -> dict:
    # No file hash and no text: only what a screen needs.
    return {"id": d.id, "name": d.name, "file_type": d.file_type, "page_count": d.page_count, "chunk_count": d.chunk_count,
            "embedding_model": d.embedding_model, "created_at": d.created_at}


@router.get("")
def list_documents(org_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db), _=Depends(limit_default)) -> list[dict]:
    with acting_as(conn, user):
        check_access(conn, org_id)
        return [_public(d) for d in repository.list_documents(conn, org_id)]


@router.post("", status_code=201)
def upload_document(org_id: UUID, file: UploadFile, response: Response, request: Request,
                    user: AuthUser = Depends(current_user), _=Depends(limit_upload), conn=Depends(get_db),
                    embedder: EmbeddingProvider = Depends(embedder_dep), settings: Settings = Depends(settings_dep)) -> dict:
    with acting_as(conn, user):
        check_access(conn, org_id)
    started = time.perf_counter()
    try:
        with received_file(file.file, file.filename, settings.max_upload_bytes) as path:
            with acting_as(conn, user):
                result = add_document(conn, org_id, path, embedder)
                if result.created:
                    ops.audit(conn, org_id, user.id, "document_uploaded", "document", result.document_id)
                ops.record_usage(conn, org_id, user.id, "upload", "ok", int((time.perf_counter() - started) * 1000))
    except UploadTooLarge:
        raise HTTPException(413, f"The file is too large (limit {settings.max_upload_bytes // (1024 * 1024)} MB).") from None
    if not result.created:
        response.status_code = 200   # the same file was already stored: nothing was added
    return {"id": result.document_id, "name": result.name, "chunk_count": result.chunk_count, "created": result.created}


@router.delete("/{document_id}", status_code=204)
def delete_document(org_id: UUID, document_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                    _=Depends(limit_default)) -> Response:
    with acting_as(conn, user):
        check_access(conn, org_id, "admin")
        if not repository.delete_document(conn, org_id, document_id):
            raise HTTPException(404, "Document not found.")
        ops.audit(conn, org_id, user.id, "document_deleted", "document", document_id)
    return Response(status_code=204)
