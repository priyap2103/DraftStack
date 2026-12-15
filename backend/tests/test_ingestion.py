"""Phase 2: extraction and ingestion, tested on temporary files and the 12 sample documents."""
import re
from pathlib import Path

import pytest
from docx import Document

from app.services import extraction
from app.services.extraction import IngestionError, extract_pages
from app.services.ingestion import ingest_directory, ingest_file

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"


@pytest.fixture(scope="module")
def sample_docs():
    if not (SAMPLES / "manifest.json").exists():
        pytest.fail("Sample documents are missing. Run: python scripts\\generate_knowledge_base.py")
    return {d.name: d for d in ingest_directory(SAMPLES)}


# ---- safety checks on untrusted files ------------------------------------

def test_rejects_unsupported_type(tmp_path):
    f = tmp_path / "malware.exe"
    f.write_bytes(b"MZ not a document")
    with pytest.raises(IngestionError, match="Unsupported"):
        extract_pages(f)


def test_rejects_missing_file(tmp_path):
    with pytest.raises(IngestionError, match="not found"):
        extract_pages(tmp_path / "nope.txt")


def test_rejects_empty_file(tmp_path):
    f = tmp_path / "empty.txt"
    f.write_bytes(b"")
    with pytest.raises(IngestionError, match="empty"):
        extract_pages(f)


def test_rejects_whitespace_only_file(tmp_path):
    f = tmp_path / "blank.txt"
    f.write_text("   \n\n  \t ")
    with pytest.raises(IngestionError, match="No readable text"):
        extract_pages(f)


def test_rejects_oversized_file(tmp_path, monkeypatch):
    monkeypatch.setattr(extraction, "MAX_FILE_BYTES", 10)
    f = tmp_path / "big.txt"
    f.write_text("this is more than ten bytes")
    with pytest.raises(IngestionError, match="too large"):
        extract_pages(f)


def test_corrupt_pdf_gives_safe_error(tmp_path):
    f = tmp_path / "broken.pdf"
    f.write_bytes(b"%PDF-1.4 this is not really a pdf")
    with pytest.raises(IngestionError, match="Could not read this PDF"):
        extract_pages(f)


def test_corrupt_docx_gives_safe_error(tmp_path):
    f = tmp_path / "broken.docx"
    f.write_bytes(b"not a zip file")
    with pytest.raises(IngestionError, match="Could not read this DOCX"):
        extract_pages(f)


def test_error_messages_never_contain_document_text(tmp_path):
    f = tmp_path / "secret.pdf"
    f.write_bytes(b"SECRET-CLIENT-BUDGET-9999 not a pdf")
    with pytest.raises(IngestionError) as err:
        extract_pages(f)
    assert "SECRET" not in str(err.value)


def test_extension_check_is_case_insensitive(tmp_path):
    f = tmp_path / "NOTES.TXT"
    f.write_text("hello there")
    assert extract_pages(f)[0].text == "hello there"


# ---- extraction details ---------------------------------------------------

def test_txt_has_no_invented_page_number(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("hello")
    assert extract_pages(f)[0].number is None


def test_docx_tables_are_kept_in_order(tmp_path):
    f = tmp_path / "t.docx"
    d = Document()
    d.add_paragraph("Before the table")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "SEO Audit", "INR 15,000"
    d.add_paragraph("After the table")
    d.save(f)
    text = extract_pages(f)[0].text
    assert text.index("Before") < text.index("SEO Audit | INR 15,000") < text.index("After")


def test_no_control_characters_in_any_sample_chunk(sample_docs):
    bad = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
    for doc in sample_docs.values():
        assert not any(bad.search(c.text) for c in doc.chunks), doc.name


def test_clean_text_removes_nulls_and_extra_blank_lines():
    assert extraction.clean_text("a\x00b  c\n\n\n\n\nd\xa0e") == "ab c\n\nd e"


# ---- the 12 sample documents ----------------------------------------------

def test_all_twelve_documents_ingest(sample_docs):
    assert len(sample_docs) == 12
    for doc in sample_docs.values():
        assert doc.chunks, f"{doc.name} produced no chunks"


def test_chunk_sizes_respect_settings(sample_docs):
    for doc in sample_docs.values():
        assert all(0 < len(c.text) <= 800 for c in doc.chunks)


def test_every_chunk_has_trusted_metadata(sample_docs):
    for doc in sample_docs.values():
        for c in doc.chunks:
            assert c.document_name == doc.name and "/" not in c.document_name and "\\" not in c.document_name
            assert c.document_hash == doc.document_hash and len(c.document_hash) == 64
            assert c.chunk_id.startswith(doc.document_hash[:12])


def test_chunk_ids_unique_across_all_documents(sample_docs):
    ids = [c.chunk_id for d in sample_docs.values() for c in d.chunks]
    assert len(ids) == len(set(ids))


def test_pdf_chunks_carry_real_page_numbers(sample_docs):
    doc = sample_docs["pricing_and_terms.pdf"]
    assert len(doc.pages) == 2
    pages_by_text = {c.page_number for c in doc.chunks}
    assert pages_by_text == {1, 2}
    payment = next(c for c in doc.chunks if "50% advance" in c.text)
    rate_row = next(c for c in doc.chunks if "Technical SEO Audit" in c.text)
    assert payment.page_number == 2      # after the page break
    assert rate_row.page_number == 1


def test_rate_card_rows_are_never_split(sample_docs):
    """Each price row (service name + amount + billing) must sit whole inside one chunk."""
    doc = sample_docs["pricing_and_terms.pdf"]
    rows = [l for l in doc.pages[0].text.splitlines() if re.search(r"INR [\d,]+ (One-time|Monthly)$", l)]
    assert len(rows) == 15
    for row in rows:
        assert any(row in c.text for c in doc.chunks), f"row was split: {row}"


def test_same_file_gives_same_hash_and_ids():
    a, b = ingest_file(SAMPLES / "service_catalogue.docx"), ingest_file(SAMPLES / "service_catalogue.docx")
    assert a.document_hash == b.document_hash
    assert [c.chunk_id for c in a.chunks] == [c.chunk_id for c in b.chunks]


def test_different_files_have_different_hashes(sample_docs):
    hashes = [d.document_hash for d in sample_docs.values()]
    assert len(hashes) == len(set(hashes))


def test_fictional_notice_survives_chunking(sample_docs):
    for doc in sample_docs.values():
        assert any("FICTIONAL SAMPLE DATA" in c.text for c in doc.chunks)