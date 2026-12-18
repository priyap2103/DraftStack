"""FastAPI dependencies: who is calling, which database connection to use, which model to use.

Tests replace these with `app.dependency_overrides`, so no network, no real model and no real login is needed.
"""
import math
from contextlib import contextmanager
from functools import lru_cache
from typing import Iterator
from uuid import UUID

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.ai.embeddings import EmbeddingProvider, SentenceTransformerEmbedder
from app.ai.llm import LLMProvider, make_provider
from app.api.ratelimit import limiter
from app.auth import AuthError, AuthUnavailable, AuthUser, TokenVerifier, build_verifier
from app.config import Settings, get_settings
from app.database.connection import connect_app
from app.database.context import user_context

_bearer = HTTPBearer(auto_error=False)


def settings_dep() -> Settings:
    return get_settings()


@lru_cache
def _verifier() -> TokenVerifier:
    return build_verifier(get_settings())


def verifier_dep() -> TokenVerifier:
    try:
        return _verifier()
    except AuthUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
                 verifier: TokenVerifier = Depends(verifier_dep)) -> AuthUser:
    """The verified caller. This is the ONLY source of a user id in the whole API."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(401, "Sign in first.", headers={"WWW-Authenticate": "Bearer"})
    try:
        return verifier.verify(credentials.credentials)
    except AuthError as exc:
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"}) from None
    except AuthUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


def get_db() -> Iterator[psycopg.Connection]:
    """One connection per request, as the RESTRICTED role (row-level security applies). Closed when the request ends."""
    conn = connect_app()
    try:
        yield conn
    finally:
        conn.close()


@lru_cache
def _embedder() -> EmbeddingProvider:
    return SentenceTransformerEmbedder()   # loads the model on first use, then keeps it


def embedder_dep() -> EmbeddingProvider:
    return _embedder()


def llm_dep() -> LLMProvider:
    return make_provider()


@contextmanager
def acting_as(conn: psycopg.Connection, user: AuthUser) -> Iterator[psycopg.Connection]:
    """One database transaction in which every row-level-security policy sees THIS user."""
    with user_context(conn, user.id):
        yield conn


def check_access(conn: psycopg.Connection, organization_id: UUID, min_role: str = "member") -> None:
    """Call inside acting_as(). Not a member of the organization (or it does not exist): 404, so existence is not revealed.
    A member without a high enough role: 403."""
    if not conn.execute("select app_has_role(%s, 'member')", (organization_id,)).fetchone()[0]:
        raise HTTPException(404, "Organization not found.")
    if min_role != "member" and not conn.execute("select app_has_role(%s, %s)", (organization_id, min_role)).fetchone()[0]:
        raise HTTPException(403, "Your role in this organization does not allow that.")


def rate_limited(name: str, setting: str):
    """A dependency that applies a per-user limit read from settings (setting = the attribute name)."""
    def dependency(user: AuthUser = Depends(current_user), settings: Settings = Depends(settings_dep)) -> None:
        wait = limiter.check(name, str(user.id), getattr(settings, setting))
        if wait is not None:
            raise HTTPException(429, "Too many requests. Please wait a moment.", headers={"Retry-After": str(math.ceil(wait))})
    return dependency


limit_generate = rate_limited("generate", "rate_limit_generate_per_minute")
limit_upload = rate_limited("upload", "rate_limit_upload_per_minute")
limit_default = rate_limited("default", "rate_limit_default_per_minute")
