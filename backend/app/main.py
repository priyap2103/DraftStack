"""FastAPI application entry point."""
import logging

from fastapi import FastAPI

from app.config import get_settings
from app.routes import health

settings = get_settings()
logging.basicConfig(level=settings.log_level)

app = FastAPI(title=settings.app_name, version=settings.app_version)
app.include_router(health.router)
