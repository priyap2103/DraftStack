"""Ingestion entry points: file on disk -> IngestedDocument (pages + chunks).

Phase 2 stops here. Embedding and storing in the database come in later phases.
Never log document text: only names, counts and sizes.
"""
import hashlib
from pathlib import Path

from app.config import get_settings
from app.services.chunking import chunk_pages
from app.services.extraction import IngestionError, extract_pages, validate_file
from app.services.models import IngestedDocument


def file_hash(path: Path) -> str:
    """sha256 of the file bytes. Same file -> same hash, so duplicates can be detected."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ingest_file(path: Path, size: int | None = None, overlap: int | None = None) -> IngestedDocument:
    settings = get_settings()
    size = settings.chunk_size_chars if size is None else size
    overlap = settings.chunk_overlap_chars if overlap is None else overlap

    file_type = validate_file(path)
    pages = extract_pages(path)
    digest = file_hash(path)
    chunks = chunk_pages(pages, path.name, digest, size, overlap)
    return IngestedDocument(path.name, file_type, digest, pages, chunks)


def ingest_directory(directory: Path) -> list[IngestedDocument]:
    """Ingest every supported file in a folder (not subfolders), sorted by name."""
    docs = []
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() in {".pdf", ".docx", ".txt"}:
            docs.append(ingest_file(path))
    return docs


__all__ = ["ingest_file", "ingest_directory", "file_hash", "IngestionError"]