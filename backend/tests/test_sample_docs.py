"""Phase 1 checks: the fictional knowledge base is readable and its prices are consistent.

These tests read the generated files back (PDF, DOCX, TXT) and re-check every INR amount
against the rate card saved in manifest.json. They do not import the generator.
"""
import json
import re
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader

DOCS = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
if not (DOCS / "manifest.json").exists():
    pytest.fail("Sample documents are missing. Run first (from the project root): python scripts\\generate_knowledge_base.py",
                pytrace=False)
MANIFEST = json.loads((DOCS / "manifest.json").read_text(encoding="utf-8"))
AMOUNT_RE = re.compile(r"INR\s?([\d,]+)")


def extract_text(path: Path) -> str:
    if path.suffix == ".txt":
        return path.read_text(encoding="utf-8")
    if path.suffix == ".pdf":
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if path.suffix == ".docx":
        d = Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                parts.append(" | ".join(c.text for c in row.cells))
        return "\n".join(parts)
    raise ValueError(path)


def amounts(text: str) -> set[int]:
    return {int(m.replace(",", "")) for m in AMOUNT_RE.findall(text)}


ALL_FILES = sorted(MANIFEST["documents"])


def test_expected_counts_and_formats():
    assert len(ALL_FILES) == 12
    kinds = [m["kind"] for m in MANIFEST["documents"].values()]
    assert kinds.count("service") == 3 and kinds.count("proposal") == 9
    suffixes = {Path(f).suffix for f in ALL_FILES}
    assert suffixes == {".pdf", ".docx", ".txt"}


@pytest.mark.parametrize("filename", ALL_FILES)
def test_file_opens_and_has_text(filename):
    text = extract_text(DOCS / filename)
    assert len(text) > 500, "extracted text is suspiciously short"


@pytest.mark.parametrize("filename", ALL_FILES)
def test_marked_fictional(filename):
    assert "FICTIONAL SAMPLE DATA" in extract_text(DOCS / filename)


@pytest.mark.parametrize("filename", ALL_FILES)
def test_every_amount_is_known(filename):
    """Every INR amount must be a rate-card price, the ad budget, or a total of rate-card items."""
    allowed = {v["amount"] for v in MANIFEST["rate_card"].values()} | {MANIFEST["min_ad_spend"]}
    meta = MANIFEST["documents"][filename]
    for key, qty in meta.get("items", []):
        allowed.add(MANIFEST["rate_card"][key]["amount"] * qty)
    allowed |= set(meta.get("totals", {}).values())
    found = amounts(extract_text(DOCS / filename))
    assert found <= allowed, f"unknown amounts: {sorted(found - allowed)}"


PROPOSALS = [f for f, m in MANIFEST["documents"].items() if m["kind"] == "proposal"]


@pytest.mark.parametrize("filename", PROPOSALS)
def test_proposal_totals_are_correct_and_separate(filename):
    """Recompute totals from the rate card; recurring and one-time are never mixed."""
    meta = MANIFEST["documents"][filename]
    text = extract_text(DOCS / filename)
    rc = MANIFEST["rate_card"]
    # Billing type is read back from the pricing PDF row for that service NAME
    # (two services can share a price, e.g. INR 25,000, so price alone is ambiguous).
    pricing = extract_text(DOCS / "pricing_and_terms.pdf")
    one_time = monthly = 0
    for key, qty in meta["items"]:
        item = rc[key]
        row = next(l for l in pricing.splitlines() if item["name"] in l)
        assert re.search(rf"INR {item['amount']}\b", row.replace(",", "")), f"price mismatch for {item['name']}"
        label = "Monthly" if item["billing"] == "monthly" else "One-time"
        assert label in row, f"billing mismatch for {item['name']}"
        if item["billing"] == "monthly":
            monthly += item["amount"] * qty
        else:
            one_time += item["amount"] * qty
    assert meta["totals"].get("one_time_total", 0) == one_time
    assert meta["totals"].get("monthly_total", 0) == monthly
    assert "not added together" in text
    for label, value in [("Total one-time fees", one_time), ("Total monthly fees", monthly)]:
        if value:
            assert re.search(rf"{label}: INR [\d,]+", text)
        else:
            assert label not in text


@pytest.mark.parametrize("filename", PROPOSALS)
def test_proposal_has_required_sections(filename):
    text = extract_text(DOCS / filename).lower()
    for section in ["scope of work", "timeline", "assumptions", "exclusions"]:
        assert section in text


def test_rate_card_in_pricing_pdf_matches_manifest():
    found = amounts(extract_text(DOCS / "pricing_and_terms.pdf"))
    assert {v["amount"] for v in MANIFEST["rate_card"].values()} <= found


def test_index_lists_every_document():
    index = (DOCS / "INDEX.md").read_text(encoding="utf-8")
    for f in ALL_FILES:
        assert f in index