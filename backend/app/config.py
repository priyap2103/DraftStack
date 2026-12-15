"""Central application configuration.

All settings come from environment variables (or a local .env file),
so secrets are never hardcoded in the source code.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    # Reads variables from a .env file if present. Unknown variables are ignored,
    # so later phases can add keys to .env without breaking this phase.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Return one cached Settings object for the whole application."""
    return Settings()