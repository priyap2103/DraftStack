"""Step 1 of ingestion: turn an uploaded file into pages of clean text.

Uploaded files are UNTRUSTED. We only allow three known types, cap the size,
and raise IngestionError with a safe message (never including document text).
"""
import re
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from app.services.models import Page

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_PDF_PAGES = 200


class IngestionError(Exception):
    """A file could not be ingested. The message is safe to show to the user."""


def clean_text(text: str) -> str:
    """Remove junk without changing meaning: control characters, odd spaces, extra blank lines."""
    text = text.replace("\xa0", " ")
    # Drop control characters (null, DEL and similar). PDF bullet glyphs often extract as these.
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)                       # collapse runs of spaces
    text = "\n".join(line.strip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text)                    # at most one blank line
    return text.strip()


def validate_file(path: Path) -> str:
    """Check the file is allowed. Returns the extension without the dot."""
    if not path.is_file():
        raise IngestionError("File not found.")
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise IngestionError("Unsupported file type. Allowed: PDF, DOCX, TXT.")
    size = path.stat().st_size
    if size == 0:
        raise IngestionError("The file is empty.")
    if size > MAX_FILE_BYTES:
        raise IngestionError("The file is too large (limit 10 MB).")
    return ext.lstrip(".")


def _pdf_pages(path: Path) -> list[Page]:
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise IngestionError("Password-protected PDFs are not supported.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise IngestionError(f"The PDF has too many pages (limit {MAX_PDF_PAGES}).")
        # Page numbers start at 1, the way a person counts them.
        return [Page(i, page.extract_text() or "") for i, page in enumerate(reader.pages, start=1)]
    except IngestionError:
        raise
    except Exception as exc:  # pypdf raises many different errors for broken files
        raise IngestionError("Could not read this PDF. It may be corrupt.") from exc


def _docx_pages(path: Path) -> list[Page]:
    try:
        doc = Document(str(path))
        lines = []
        # iter_inner_content keeps paragraphs and tables in their real order.
        for block in doc.iter_inner_content():
            if hasattr(block, "rows"):  # a table: one line per row, cells joined by " | "
                lines += [" | ".join(cell.text.strip() for cell in row.cells) for row in block.rows]
            else:
                lines.append(block.text)
    except Exception as exc:
        raise IngestionError("Could not read this DOCX file. It may be corrupt.") from exc
    # DOCX has no fixed pages (they depend on the viewer), so we do not invent page numbers.
    return [Page(None, "\n".join(lines))]


def _txt_pages(path: Path) -> list[Page]:
    return [Page(None, path.read_text(encoding="utf-8-sig", errors="replace"))]


def extract_pages(path: Path) -> list[Page]:
    """Return the non-empty pages of a file, with cleaned text."""
    ext = validate_file(path)
    raw = {"pdf": _pdf_pages, "docx": _docx_pages, "txt": _txt_pages}[ext](path)
    pages = [Page(p.number, clean_text(p.text)) for p in raw]
    pages = [p for p in pages if p.text]
    if not pages:
        raise IngestionError("No readable text found. Scanned documents (images) are not supported yet.")
    return pages