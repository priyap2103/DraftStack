"""FastAPI application entry point."""
import logging

from fastapi import FastAPI

from app.api import errors
from app.config import get_settings
from app.routes import clients, documents, health, me, proposals


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    # The interactive docs page would list every route to an anonymous visitor; keep it for development only.
    docs = settings.app_env == "development"
    app = FastAPI(title=settings.app_name, version=settings.app_version,
                  docs_url="/docs" if docs else None, redoc_url=None, openapi_url="/openapi.json" if docs else None)
    errors.install(app, settings.max_json_body_bytes, settings.max_upload_bytes)
    app.include_router(health.router)
    for module in (me, documents, clients, proposals):
        app.include_router(module.router)
    return app


app = create_app()
