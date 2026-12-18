"""Safely receiving an uploaded file.

An uploaded file is UNTRUSTED. Before any parser sees it we:
  * keep only a plain, harmless file name (no folders, no odd characters), and allow only .pdf .docx .txt,
  * stream it to disk and stop as soon as it passes the size limit (a 5 GB upload never fills the disk),
  * check that the first bytes match the claimed type (a renamed .exe is refused),
  * for DOCX (a zip file), check the unpacked size so a "zip bomb" cannot eat the memory,
  * work in a private temporary folder that is removed afterwards, even on an error.
"""
import re
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

from app.services.extraction import SUPPORTED_EXTENSIONS, IngestionError

MAX_UNPACKED_DOCX_BYTES = 100 * 1024 * 1024


class UploadTooLarge(Exception):
    """The file is bigger than the limit (HTTP 413)."""


def safe_name(raw: str | None) -> str:
    """The file name only (never a path), with just letters, digits, space, dot, dash and underscore, at most 100 characters."""
    name = Path((raw or "").replace("\\", "/")).name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = re.sub(r"[^\w .-]", "_", stem, flags=re.ASCII).strip(" .") or "upload"
    ext = re.sub(r"[^A-Za-z0-9]", "", ext).lower()
    return f"{stem[:90]}.{ext}" if ext else stem[:90]


def _check_content(path: Path, ext: str) -> None:
    with path.open("rb") as f:
        head = f.read(8)
    if ext == ".pdf" and not head.startswith(b"%PDF-"):
        raise IngestionError("This file is not a real PDF.")
    if ext == ".docx":
        if not head.startswith(b"PK"):
            raise IngestionError("This file is not a real DOCX.")
        try:
            with zipfile.ZipFile(path) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED_DOCX_BYTES:
                    raise IngestionError("This DOCX unpacks to too much data.")
        except zipfile.BadZipFile:
            raise IngestionError("This file is not a real DOCX.") from None
    if ext == ".txt" and b"\x00" in path.read_bytes()[:4096]:
        raise IngestionError("This file does not look like plain text.")


@contextmanager
def received_file(source: BinaryIO, filename: str | None, max_bytes: int) -> Iterator[Path]:
    name = safe_name(filename)
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise IngestionError("Unsupported file type. Allowed: PDF, DOCX, TXT.")
    with tempfile.TemporaryDirectory(prefix="draftstack-upload-") as folder:
        path = Path(folder) / name
        written = 0
        with path.open("wb") as out:
            while chunk := source.read(64 * 1024):
                written += len(chunk)
                if written > max_bytes:
                    raise UploadTooLarge()
                out.write(chunk)
        if written == 0:
            raise IngestionError("The file is empty.")
        _check_content(path, ext)
        yield path
