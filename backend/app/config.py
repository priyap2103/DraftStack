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

    # Reads variables from a .env file if present. Unknown variables are ignored,
    # so later phases can add keys to .env without breaking this phase.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Return one cached Settings object for the whole application."""
    return Settings()
