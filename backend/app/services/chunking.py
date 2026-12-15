"""Step 2 of ingestion: split page text into overlapping chunks.

Why chunk? An embedding model works best on a focused piece of text, and the LLM
prompt has limited room. Why overlap? So a fact near a boundary appears whole
in at least one chunk.

How it works (deliberately simple):
  1. Treat every LINE as an unbreakable unit. This keeps a pricing-table row
     like "SEO Growth | INR 45,000 | Monthly" together, never half in one chunk.
  2. Pack units into a chunk until adding the next one would exceed `size`.
  3. Start the next chunk with the last few units of the previous one (the overlap).
  4. A single line longer than `size` is split by words as a last resort.
Chunks are built per page, so a chunk never crosses a page boundary and a page
citation is always correct.
"""
from app.services.models import Chunk, Page


def _split_long_line(line: str, size: int) -> list[str]:
    """Split a line longer than `size` into pieces of at most `size` characters."""
    pieces, current = [], ""
    for word in line.split(" "):
        while len(word) > size:                    # a single huge "word" (e.g. a long URL)
            if current:
                pieces.append(current)
                current = ""
            pieces.append(word[:size])
            word = word[size:]
        candidate = f"{current} {word}" if current else word
        if len(candidate) > size:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def _joined_length(units: list[str]) -> int:
    return sum(len(u) for u in units) + max(len(units) - 1, 0)  # +1 per newline between units


def chunk_text(text: str, size: int = 800, overlap: int = 150) -> list[str]:
    """Split text into chunks of at most `size` characters with about `overlap` characters shared."""
    if size <= 0:
        raise ValueError("size must be positive")
    if not 0 <= overlap < size:
        raise ValueError("overlap must be at least 0 and smaller than size")

    units: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        units += _split_long_line(line, size) if len(line) > size else [line]

    chunks: list[str] = []
    current: list[str] = []
    for unit in units:
        if current and _joined_length(current + [unit]) > size:
            chunks.append("\n".join(current))
            # Carry the last few units forward as overlap (never more than `overlap` chars).
            tail: list[str] = []
            for previous in reversed(current):
                if _joined_length([previous] + tail) > overlap:
                    break
                tail.insert(0, previous)
            # If the overlap leaves no room for the new unit, shrink it.
            while tail and _joined_length(tail + [unit]) > size:
                tail.pop(0)
            current = tail
        current.append(unit)
    if current:
        chunks.append("\n".join(current))
    return chunks


def chunk_pages(pages: list[Page], document_name: str, document_hash: str,
                size: int = 800, overlap: int = 150) -> list[Chunk]:
    """Chunk every page and attach trusted metadata to each chunk."""
    chunks: list[Chunk] = []
    for page in pages:
        for text in chunk_text(page.text, size, overlap):
            index = len(chunks)
            chunks.append(Chunk(
                chunk_id=f"{document_hash[:12]}-{index:04d}",
                document_name=document_name,
                document_hash=document_hash,
                page_number=page.number,
                chunk_index=index,
                text=text,
            ))
    return chunks