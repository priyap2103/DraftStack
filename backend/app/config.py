"""Central application configuration.

All settings come from environment variables (or a local .env file),
so secrets are never hardcoded in the source code.
"""
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/.env, found from this file's location so it works no matter which folder you run from.
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"

# Until real login exists (Phase 7), every request acts as this one fixed development user.
DEV_OWNER_ID = UUID("00000000-0000-0000-0000-000000000001")


class Settings(BaseSettings):
    """Application settings loaded from the environment."""

    app_name: str = "AgencyDesk"
    app_version: str = "0.1.0"
    app_env: str = "development"  # development | test | production
    log_level: str = "INFO"

    # Chunking (Phase 2). Measured in characters, which is easy to reason about.
    # 800 chars is roughly 200 tokens, inside the 256-token limit of all-MiniLM-L6-v2.
    chunk_size_chars: int = 800
    chunk_overlap_chars: int = 150

    # Database (Phase 3). SecretStr hides the value in print(), repr() and logs.
    # Read it only with .get_secret_value(), and only where we connect.
    database_url: SecretStr | None = None

    # Embeddings (Phase 3). The database column is vector(384), so this must match the model.
    embedding_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimensions: int = 384

    # Reads variables from a .env file if present. Unknown variables are ignored,
    # so later phases can add keys to .env without breaking this phase.
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Return one cached Settings object for the whole application."""
    return Settings()
