"""Phase 5 guardrails. Pure Python: no database, no model, no network."""
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.database.repository import SearchHit
from app.services import guardrails as g
from app.services.ingestion import ingest_directory
from app.services.proposal_models import DraftLine, DraftText

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
DOCS = ingest_directory(SAMPLES)
CHUNKS = {(d.name, c.chunk_index): c.text for d in DOCS for c in d.chunks}
MANIFEST = json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))
RATE_CARD = CHUNKS[("pricing_and_terms.pdf", 0)] + "\n" + CHUNKS[("pricing_and_terms.pdf", 1)]


def hit(text: str, name="pricing_and_terms.pdf", page=1, chunk_id="abc123-0000", index=0) -> SearchHit:
    return SearchHit(uuid4(), uuid4(), name, chunk_id, index, page, text, 0.3)


# ---- labels and citations ------------------------------------------------------------------
@pytest.mark.parametrize("raw,expected", [("C1", "C1"), ("[C2]", "C2"), (" c3 ", "C3"), ("[ c4 ]", "C4"),
                                          ("D1", None), ("C", None), ("C1; drop table", None), ("", None), (None, None)])
def test_normalise_label(raw, expected):
    assert g.normalise_label(raw) == expected


def test_citations_come_from_our_records_never_from_the_model():
    m = g.build_label_map([hit("x", name="a.pdf", page=2, chunk_id="h-0001"), hit("y", name="b.txt", page=None, chunk_id="h-0002")])
    cites, bad = g.resolve_citations(["C2", "[C1]", "C2", "C9", "evil.pdf"], m)
    assert [(c.label, c.document_name, c.page_number, c.chunk_id) for c in cites] == [
        ("C2", "b.txt", None, "h-0002"), ("C1", "a.pdf", 2, "h-0001")]
    assert bad == 2  # C9 and "evil.pdf"


def test_a_statement_without_any_valid_source_is_flagged():
    m = g.build_label_map([hit("x")])
    flagged = g.cite_text(DraftText(text="Free hosting for life", sources=["C7"]), m)
    ok = g.cite_text(DraftText(text="Revisions: 2 rounds", sources=["C1"]), m)
    assert flagged.needs_review and not flagged.citations and "No valid source" in flagged.review_reason
    assert not ok.needs_review and ok.citations[0].document_name == "pricing_and_terms.pdf"


def test_a_partly_wrong_source_list_keeps_the_good_one_and_says_so():
    m = g.build_label_map([hit("x")])
    item = g.cite_text(DraftText(text="t", sources=["C1", "C5"]), m)
    assert item.needs_review and len(item.citations) == 1 and "1 source label" in item.review_reason


# ---- price verification: every service of the real rate card must verify against its own rate card ----
@pytest.mark.parametrize("key", sorted(MANIFEST["rate_card"]))
def test_every_real_rate_card_price_verifies_in_the_rate_card_chunks(key):
    item = MANIFEST["rate_card"][key]
    billing = "monthly" if item["billing"] == "monthly" else "one-time"
    ok, why = g.verify_price(item["name"], item["amount"], billing, RATE_CARD)
    assert ok, why


@pytest.mark.parametrize("key", sorted(MANIFEST["rate_card"]))
def test_a_wrong_price_never_verifies(key):
    item = MANIFEST["rate_card"][key]
    billing = "monthly" if item["billing"] == "monthly" else "one-time"
    ok, _ = g.verify_price(item["name"], item["amount"] + 1, billing, RATE_CARD)
    assert not ok


@pytest.mark.parametrize("key", sorted(MANIFEST["rate_card"]))
def test_the_wrong_billing_type_never_verifies(key):
    item = MANIFEST["rate_card"][key]
    other = "one-time" if item["billing"] == "monthly" else "monthly"
    ok, why = g.verify_price(item["name"], item["amount"], other, RATE_CARD)
    assert not ok and "says this price is" in why


def test_the_same_price_trap_two_services_cost_inr_25000():
    """SEO Starter (monthly) and the Brand Guidelines Document (one-time) both cost 25,000."""
    assert g.verify_price("SEO Starter", 25000, "monthly", RATE_CARD)[0]
    assert g.verify_price("Brand Guidelines Document", 25000, "one-time", RATE_CARD)[0]
    # swapped: the right amount, the wrong service
    assert not g.verify_price("Logo and Brand Identity Kit", 25000, "one-time", RATE_CARD)[0]
    assert not g.verify_price("SEO Growth", 25000, "monthly", RATE_CARD)[0]
    # only the chunk that does NOT list the service: not verified
    assert not g.verify_price("SEO Starter", 25000, "monthly", CHUNKS[("pricing_and_terms.pdf", 1)])[0]


def test_prose_in_the_service_catalogue_also_verifies():
    cat0, cat4 = CHUNKS[("service_catalogue.docx", 0)], CHUNKS[("service_catalogue.docx", 4)]
    assert g.verify_price("SEO Starter plan", 25000, "monthly", cat0)[0]
    assert g.verify_price("Technical SEO Audit", 15000, "one-time", cat0)[0]
    assert g.verify_price("Blog Article (800 words)", 1500, "one-time", cat4)[0]  # "articles" vs "Article"


def test_indian_number_grouping_and_other_amount_styles():
    assert g.verify_price("Big site", 110000, "one-time", "Big site INR 1,10,000 One-time")[0]
    assert g.verify_price("Big site", 110000, "one-time", "Big site ₹1,10,000 (one-time)")[0]
    assert g.verify_price("Big site", 110000, "one-time", "Big site Rs. 110000 one time")[0]
    assert not g.verify_price("Big site", 1100, "one-time", "Big site INR 1,10,000 One-time")[0]


def test_a_price_without_a_billing_word_verifies_on_amount_and_name_only():
    assert g.verify_price("Audit", 15000, "one-time", "Audit INR 15,000 and more text without a keyword")[0]


def test_a_generic_service_name_cannot_verify_anything():
    assert not g.verify_price("The plan", 25000, "monthly", RATE_CARD)[0]
    assert not g.verify_price("", 25000, "monthly", RATE_CARD)[0]


def test_text_from_the_neighbouring_row_cannot_vouch_for_a_price():
    text = "Logo Kit INR 40,000 One-time Brand Guidelines INR 25,000 One-time"
    assert not g.verify_price("Logo Kit", 25000, "one-time", text)[0]
    assert g.verify_price("Brand Guidelines", 25000, "one-time", text)[0]


# ---- price lines -------------------------------------------------------------------------------
def line(service="SEO Starter", price=25000.0, billing="monthly", source="C1", qty=1):
    return DraftLine(service=service, quantity=qty, unit_price=price, billing=billing, source=source)


def test_a_verified_line_shows_the_price_and_the_citation():
    m = g.build_label_map([hit(RATE_CARD, chunk_id="r-0000")])
    out = g.price_line(line(qty=3), m)
    assert out.verified and not out.needs_review and out.price_display == "INR 25,000"
    assert out.unit_price == Decimal(25000) and out.line_total == Decimal(75000)
    assert out.citation.chunk_id == "r-0000" and out.citation.document_name == "pricing_and_terms.pdf"


def test_an_invented_price_becomes_to_be_confirmed_and_hides_the_models_number():
    m = g.build_label_map([hit(RATE_CARD)])
    out = g.price_line(line(price=19999.0), m)
    assert not out.verified and out.needs_review and out.price_display == "To be confirmed"
    assert out.unit_price is None and out.line_total is None


def test_a_missing_price_or_missing_source_is_to_be_confirmed():
    m = g.build_label_map([hit(RATE_CARD)])
    assert g.price_line(line(price=None), m).price_display == "To be confirmed"
    no_source = g.price_line(line(source=None), m)
    bad_source = g.price_line(line(source="C9"), m)
    for out in (no_source, bad_source):
        assert out.needs_review and out.unit_price is None and out.citation is None


def test_decimal_prices_are_exact():
    m = g.build_label_map([hit("Hosting INR 99.50 monthly")])
    out = g.price_line(line("Hosting", 99.5, "monthly", qty=3), m)
    assert out.verified and out.line_total == Decimal("298.50") and out.price_display == "INR 99.50"


# ---- totals ------------------------------------------------------------------------------------
def test_totals_keep_one_time_and_monthly_apart_and_ignore_unverified_lines():
    m = g.build_label_map([hit(RATE_CARD)])
    lines = [g.price_line(line("Technical SEO Audit", 15000.0, "one-time"), m),
             g.price_line(line("SEO Starter", 25000.0, "monthly", qty=2), m),
             g.price_line(line("Mystery service", 5000.0, "monthly"), m)]
    t = g.compute_totals(lines)
    assert (t.one_time, t.monthly, t.complete) == (Decimal(15000), Decimal(50000), False)


def test_totals_of_nothing_are_zero_and_complete():
    t = g.compute_totals([])
    assert (t.one_time, t.monthly, t.complete) == (0, 0, True)
