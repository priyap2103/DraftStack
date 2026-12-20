"""Guardrails: plain Python checks that run AFTER the model answers. They never ask the model anything.

What they guarantee:
  1. Citations come from our database. The model only names a label ("C2"); we look up the document name,
     page and chunk id ourselves. An unknown label is dropped.
  2. A price is shown only if the cited chunk really contains that price next to that service, with the
     same billing type. Otherwise the line says "To be confirmed" and is flagged for a human.
  3. Totals are added up here, with exact decimals. One-time and monthly fees are never added together.
"""
import math
import re
from decimal import Decimal

from app.database.repository import SearchHit
from app.services.proposal_models import Citation, CitedText, DraftLine, DraftText, PricedLine, Totals

AMOUNT_RE = re.compile(r"(?:INR|Rs\.?|₹)\s*([\d][\d,]*(?:\.\d+)?)", re.IGNORECASE)
LABEL_RE = re.compile(r"^\[?\s*c\s*(\d{1,2})\s*\]?$", re.IGNORECASE)
GENERIC_WORDS = {"plan", "package", "service", "services", "the", "a", "an", "of", "for", "and", "fee",
                 "fees", "monthly", "retainer", "one", "time", "per", "month", "onetime"}
TO_BE_CONFIRMED = "To be confirmed"
MIN_NAME_MATCH = 0.6   # share of the service-name words that must appear next to the price
SEGMENT_CHARS = 90     # how far before a price we look for the service name
BILLING_LOOKAHEAD = 60  # how far after a price we look for "monthly" / "one-time"


def label_for(index: int) -> str:
    return f"C{index + 1}"


def build_label_map(hits: list[SearchHit]) -> dict[str, SearchHit]:
    return {label_for(i): h for i, h in enumerate(hits)}


def normalise_label(raw: str | None) -> str | None:
    m = LABEL_RE.match((raw or "").strip())
    return f"C{int(m.group(1))}" if m else None


def to_citation(label: str, hit: SearchHit) -> Citation:
    return Citation(label=label, document_name=hit.document_name, page_number=hit.page_number, chunk_id=hit.chunk_id)


def resolve_citations(raw_labels: list[str], label_map: dict[str, SearchHit]) -> tuple[list[Citation], int]:
    """Valid labels -> trusted citations (no duplicates). Also returns how many labels were unknown."""
    citations, seen, bad = [], set(), 0
    for raw in raw_labels:
        label = normalise_label(raw)
        if label is None or label not in label_map:
            bad += 1
        elif label not in seen:
            seen.add(label)
            citations.append(to_citation(label, label_map[label]))
    return citations, bad


def cite_text(item: DraftText, label_map: dict[str, SearchHit], source_required: bool = True) -> CitedText:
    citations, bad = resolve_citations(item.sources, label_map)
    reason = None
    if source_required and not citations:
        reason = "No valid source: this statement is not backed by a retrieved document."
    elif bad:
        reason = f"{bad} source label(s) did not match any retrieved document and were removed."
    return CitedText(text=item.text.strip(), citations=citations, needs_review=reason is not None, review_reason=reason)


# ---- price verification ----------------------------------------------------------------------
def _words(text: str) -> list[str]:
    """Lower-case words; a trailing 's' is dropped so 'article' matches 'articles'."""
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return out


def _service_words(service: str) -> set[str]:
    return {w for w in _words(service) if w not in GENERIC_WORDS}


def _billing_after(text: str, end: int) -> str | None:
    """Which billing word comes first right after the price: monthly or one-time?"""
    tail = text[end:end + BILLING_LOOKAHEAD].lower()
    found = [(tail.find(k), kind) for k, kind in (("monthly", "monthly"), ("per month", "monthly"), ("/month", "monthly"),
                                                   ("one-time", "one-time"), ("one time", "one-time")) if k in tail]
    return min(found)[1] if found else None


def verify_price(service: str, unit_price: float, billing: str, chunk_text: str) -> tuple[bool, str]:
    """True only if the chunk shows `unit_price` right after (most of) the service name, with the same billing.

    The text we search for the name is only the part BETWEEN the previous price and this price, so a
    price that belongs to the neighbouring row cannot be mistaken for ours (two services cost INR 25,000).
    """
    wanted = _service_words(service)
    if not wanted:
        return False, "The service name is too generic to check."
    need = max(1, math.ceil(len(wanted) * MIN_NAME_MATCH - 1e-9))
    target = Decimal(str(unit_price))
    previous_end, saw_price, saw_name = 0, False, False
    for m in AMOUNT_RE.finditer(chunk_text):
        amount = Decimal(m.group(1).replace(",", ""))
        segment = chunk_text[max(previous_end, m.start() - SEGMENT_CHARS):m.start()]
        previous_end = m.end()
        if amount != target:
            continue
        saw_price = True
        if len(wanted & set(_words(segment))) < need:
            continue
        saw_name = True
        found = _billing_after(chunk_text, m.end())
        if found is not None and found != billing:
            return False, f"The document says this price is {found}, the draft says {billing}."
        return True, "Verified in the cited chunk."
    if saw_price and not saw_name:
        return False, "The cited chunk has this amount, but not next to this service."
    return False, "The cited chunk does not contain this price."


def price_line(item: DraftLine, label_map: dict[str, SearchHit]) -> PricedLine:
    def result(unit: Decimal | None, verified: bool, reason: str | None, citation: Citation | None) -> PricedLine:
        total = unit * item.quantity if unit is not None else None
        display = f"INR {unit:,.0f}" if unit is not None and unit == unit.to_integral_value() else (
            f"INR {unit:,.2f}" if unit is not None else TO_BE_CONFIRMED)
        return PricedLine(service=item.service.strip(), quantity=item.quantity, billing=item.billing, unit_price=unit,
                          price_display=display, line_total=total, citation=citation, verified=verified,
                          needs_review=not verified, review_reason=reason,
                          price_status="verified" if verified else "unconfirmed")

    label = normalise_label(item.source)
    hit = label_map.get(label) if label else None
    citation = to_citation(label, hit) if hit else None
    if item.unit_price is None:
        return result(None, False, "No price was found in the documents. A person must confirm it.", citation)
    if hit is None:
        return result(None, False, "The price has no valid source chunk, so it cannot be verified.", None)
    ok, reason = verify_price(item.service, item.unit_price, item.billing, hit.text)
    if not ok:
        return result(None, False, reason, citation)
    return result(Decimal(str(item.unit_price)), True, None, citation)


MANUAL_PRICE_NOTE = "Price entered and confirmed by a person (not found in a document)."
MANUAL_TEXT_NOTE = "Written or confirmed by a person."


def confirm_line_manually(line: PricedLine, unit_price: float) -> PricedLine:
    """A person typed this price and ticked 'I confirm it'. It is accepted, but labelled differently from a verified price."""
    unit = Decimal(str(unit_price))
    display = f"INR {unit:,.0f}" if unit == unit.to_integral_value() else f"INR {unit:,.2f}"
    return line.model_copy(update={"unit_price": unit, "price_display": display, "line_total": unit * line.quantity,
                                   "verified": False, "needs_review": False, "review_reason": MANUAL_PRICE_NOTE,
                                   "price_status": "manual"})


def confirm_text_manually(item: CitedText) -> CitedText:
    return item.model_copy(update={"needs_review": False, "review_reason": MANUAL_TEXT_NOTE})


def compute_totals(lines: list[PricedLine]) -> Totals:
    """Sum verified lines only, keeping one-time and monthly apart. complete=False if any line is unconfirmed."""
    one_time, monthly, complete = Decimal(0), Decimal(0), True
    for line in lines:
        if line.line_total is None:
            complete = False
        elif line.billing == "monthly":
            monthly += line.line_total
        else:
            one_time += line.line_total
    return Totals(one_time=one_time, monthly=monthly, complete=complete)
