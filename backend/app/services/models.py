"""Plain data containers shared by the ingestion code.

Frozen dataclasses: once created they cannot be changed, so metadata that
later becomes a citation cannot be altered by accident.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    """One page of extracted text. `number` is None for formats without real pages (DOCX, TXT)."""
    number: int | None
    text: str


@dataclass(frozen=True)
class Chunk:
    """A piece of text that will be embedded and retrieved.

    Everything except `text` is TRUSTED metadata created by our code. The LLM never
    writes these values; it only points at a chunk by label, and we look the rest up.
    """
    chunk_id: str          # e.g. "3fa9c1d2e8b4-0007": document hash prefix + chunk number
    document_name: str     # file name only, never a full path
    document_hash: str     # sha256 of the file bytes (detects duplicates and changed files)
    page_number: int | None
    chunk_index: int       # position within the document, starting at 0
    text: str


@dataclass(frozen=True)
class IngestedDocument:
    name: str
    file_type: str         # "pdf" | "docx" | "txt"
    document_hash: str
    pages: list[Page]
    chunks: list[Chunk]