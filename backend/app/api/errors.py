"""One place that turns errors into safe HTTP answers.

Rules: the caller never sees a stack trace, a SQL message, a table name, a connection string or any document or brief text.
The log gets the error CLASS and a request id, never the message (messages from the database can contain row values).
"""
import logging
import time
import uuid

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.ai.llm import LLMError
from app.database.connection import DatabaseConfigError, DatabaseConnectionError
from app.services.extraction import IngestionError
from app.services.knowledge_base import EmbeddingModelMismatch
from app.services.proposal import InvalidBrief
from app.services.retrieval import InvalidQuestion

log = logging.getLogger("draftstack.api")


def _json(status: int, detail: str, request: Request, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail, "request_id": getattr(request.state, "request_id", None)},
                        status_code=status, headers=headers)


def install(app: FastAPI, max_json_body_bytes: int, max_upload_bytes: int) -> None:
    @app.middleware("http")
    async def request_guard(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        started = time.perf_counter()
        # Refuse a body that announces itself as too big before reading it. Uploads get their own, larger limit.
        declared = request.headers.get("content-length")
        is_upload = request.headers.get("content-type", "").startswith("multipart/form-data")
        limit = max_upload_bytes + 64 * 1024 if is_upload else max_json_body_bytes
        if declared and declared.isdigit() and int(declared) > limit:
            return _json(413, "The request is too large.", request)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        # Method, path, status and time only. No query string, no body, no headers (the token is in a header).
        log.info("%s %s -> %s in %d ms [%s]", request.method, request.url.path, response.status_code,
                 (time.perf_counter() - started) * 1000, request.state.request_id)
        return response

    @app.exception_handler(InvalidBrief)
    async def _brief(request, exc):
        return _json(422, str(exc), request)

    @app.exception_handler(InvalidQuestion)
    async def _question(request, exc):
        return _json(422, str(exc), request)

    @app.exception_handler(IngestionError)
    async def _ingestion(request, exc):
        return _json(422, str(exc), request)

    @app.exception_handler(EmbeddingModelMismatch)
    async def _mismatch(request, exc):
        return _json(409, "This file is already stored with a different embedding model. Delete it and upload it again.", request)

    @app.exception_handler(LLMError)
    async def _llm(request, exc):
        log.warning("model call failed: %s [%s]", type(exc).__name__, request.state.request_id)
        return _json(502, "The AI service could not write the proposal. Please try again.", request)

    @app.exception_handler(DatabaseConfigError)
    async def _dbconfig(request, exc):
        log.error("database is not configured [%s]", request.state.request_id)
        return _json(503, "The service is not ready yet.", request)

    @app.exception_handler(DatabaseConnectionError)
    async def _dbconn(request, exc):
        log.error("database unreachable [%s]", request.state.request_id)
        return _json(503, "The service is temporarily unavailable.", request)

    @app.exception_handler(psycopg.errors.InsufficientPrivilege)
    async def _denied(request, exc):   # row-level security refused a write
        return _json(403, "You are not allowed to do that.", request)

    @app.exception_handler(psycopg.errors.UniqueViolation)
    async def _unique(request, exc):
        return _json(409, "That already exists.", request)

    @app.exception_handler(psycopg.errors.ForeignKeyViolation)
    async def _fk(request, exc):
        return _json(404, "A related item was not found.", request)

    @app.exception_handler(psycopg.errors.CheckViolation)
    async def _check(request, exc):
        # Our own triggers raise readable rules ("A draft proposal cannot be sent..."). A plain column constraint reads
        # 'new row for relation "..." violates check constraint', which names internals, so it gets a generic answer.
        text = exc.diag.message_primary or ""
        safe = text if text and not text.startswith(("new row", "check constraint")) and len(text) < 200 else "That change is not allowed."
        return _json(409, safe, request)

    @app.exception_handler(Exception)
    async def _unexpected(request, exc):
        log.error("unexpected %s on %s %s [%s]", type(exc).__name__, request.method, request.url.path, request.state.request_id)
        return _json(500, "Something went wrong on our side.", request)
