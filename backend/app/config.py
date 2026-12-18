"""Central application configuration.

All settings come from environment variables (or a local .env file),
so secrets are never hardcoded in the source code.
"""
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/.env, found from this file's location so it works no matter which folder you run from.
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"

# Until real login exists (Phase 7), every request acts as this one fixed development user.
DEV_OWNER_ID = UUID("00000000-0000-0000-0000-000000000001")
SAMPLE_CORPUS = "agency-sample"


def owner_for_corpus(name: str) -> UUID:
    """A fixed fake owner for each named test corpus, so real-world test documents never mix with the
    12 sample documents. The same name always gives the same id. Development tooling only: real users
    come from authentication in a later phase, never from a name."""
    if name == SAMPLE_CORPUS:
        return DEV_OWNER_ID
    # The text below is only an input to the hash. It keeps its old spelling on purpose: changing it would change every
    # test corpus owner id and make already stored documents invisible. It is not the project name.
    return uuid5(NAMESPACE_URL, f"agencydesk-test-corpus:{name}")


class Settings(BaseSettings):
    """Application settings loaded from the environment."""

    app_name: str = "DraftStack"
    app_version: str = "0.1.0"
    app_env: str = "development"  # development | test | production
    log_level: str = "INFO"

    # Chunking (Phase 2). Measured in characters, which is easy to reason about.
    # 800 chars is roughly 200 tokens, inside the 256-token limit of all-MiniLM-L6-v2.
    chunk_size_chars: int = 800
    chunk_overlap_chars: int = 150

    # Retrieval (Phase 4): how many chunks to fetch for a question.
    retrieval_top_k: int = 4

    # Database (Phase 3). SecretStr hides the value in print(), repr() and logs.
    # Read it only with .get_secret_value(), and only where we connect.
    database_url: SecretStr | None = None
    # The restricted role the running application uses (see backend/sql/create_app_role.sql). DATABASE_URL stays the owner, for migrations.
    app_database_url: SecretStr | None = None

    # Embeddings (Phase 3). The database column is vector(384), so this must match the model.
    embedding_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimensions: int = 384

    # Proposal generation (Phase 5). Keys are SecretStr: never printed, never logged, backend only.
    # llm_provider picks which company's model writes the draft. The rest of the app does not care which.
    llm_provider: Literal["anthropic", "gemini"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    llm_model_name: str | None = None  # empty = use the provider's default (see app/ai/llm.py); set it in backend\.env to change
    llm_temperature: float = 0.2  # used by Gemini only: current Claude models reject a temperature setting
    llm_max_output_tokens: int = 8000  # the limit counts the model's "thinking" tokens too, so keep it generous
    llm_timeout_seconds: float = 60.0
    brief_max_chars: int = 4000

    # Login (Phase 7). The API checks the Supabase access token the browser sends. It never trusts a user id from anywhere else.
    # SUPABASE_URL (like https://abcd.supabase.co) is enough for projects with the newer asymmetric signing keys (the public keys
    # are downloaded from the project). SUPABASE_JWT_SECRET is needed ONLY for an older project that still signs with a shared secret.
    supabase_url: str | None = None
    supabase_jwt_secret: SecretStr | None = None
    supabase_jwt_audience: str = "authenticated"

    # API limits (Phase 7). Upload size is checked while the file streams in, so a huge file is refused early.
    max_upload_bytes: int = 10 * 1024 * 1024
    max_json_body_bytes: int = 64 * 1024
    rate_limit_generate_per_minute: int = 5     # each generation costs money, so this one is strict
    rate_limit_upload_per_minute: int = 10      # each upload costs CPU for embedding
    rate_limit_default_per_minute: int = 120

    # Reads variables from a .env file if present. Unknown variables are ignored,
    # so later phases can add keys to .env without breaking this phase.
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Return one cached Settings object for the whole application."""
    return Settings()
