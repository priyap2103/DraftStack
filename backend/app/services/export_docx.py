"""A proposal as a Word file (python-docx).

Honesty rules for the file, because it may leave the system and be sent to a client:
  * a price that nobody has confirmed prints as "To be confirmed" (never a guess),
  * a price a person typed is marked "confirmed by hand", a price found in a document is marked with its source,
  * a proposal that still needs review, or is not yet approved, carries a DRAFT line at the top,
  * the totals say "partial" when any price is unconfirmed, and one-time and monthly fees are never added together,
  * every [C1]-style reference is explained in a Sources list at the end.
The file is built only from the stored version. Nothing is recalculated here.
"""
import io
from decimal import Decimal

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

from app.services.proposal_models import CitedText, Proposal

GREY = RGBColor(0x59, 0x59, 0x59)
RED = RGBColor(0xB0, 0x2A, 0x2A)
FINAL_STATUSES = {"approved", "sent", "accepted"}


def _money(value: Decimal) -> str:
    return f"INR {value:,.0f}" if value == value.to_integral_value() else f"INR {value:,.2f}"


def _refs(item: CitedText) -> str:
    return " [" + ", ".join(c.label for c in item.citations) + "]" if item.citations else ""


def _bullets(doc, heading: str, items: list[CitedText]) -> None:
    if not items:
        return
    doc.add_heading(heading, level=2)
    for item in items:
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(item.text + _refs(item))


def build_docx(title: str, client_name: str, status: str, version_no: int, proposal: Proposal) -> bytes:
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)

    if proposal.needs_review or status not in FINAL_STATUSES:
        reason = "contains items that still need review" if proposal.needs_review else f"status: {status}"
        p = doc.add_paragraph()
        r = p.add_run(f"DRAFT - not approved ({reason})")
        r.bold = True
        r.font.color.rgb = RED
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    doc.add_heading(title, level=1)
    meta = doc.add_paragraph()
    run = meta.add_run(f"Prepared for {client_name}  |  version {version_no}")
    run.font.color.rgb = GREY

    doc.add_heading("Summary", level=2)
    doc.add_paragraph(proposal.summary or "(no summary)")
    _bullets(doc, "Scope of work", proposal.scope)

    doc.add_heading("Pricing", level=2)
    if proposal.line_items:
        table = doc.add_table(rows=1, cols=5)
        table.style = "Light Grid Accent 1"
        for cell, text in zip(table.rows[0].cells, ("Service", "Qty", "Unit price", "Billing", "Line total")):
            cell.text = text
        for line in proposal.line_items:
            cells = table.add_row().cells
            cells[0].text = line.service
            cells[1].text = str(line.quantity)
            note = {"verified": "", "manual": " (confirmed by hand)", "unconfirmed": ""}[line.price_status]
            cells[2].text = line.price_display + note + (f" [{line.citation.label}]" if line.citation and line.verified else "")
            cells[3].text = "monthly" if line.billing == "monthly" else "one-time"
            cells[4].text = _money(line.line_total) if line.line_total is not None else "To be confirmed"
        t = proposal.totals
        doc.add_paragraph()
        # A total that leaves out an unconfirmed price is not the real total, so it must never read like one.
        open_lines = [line for line in proposal.line_items if line.line_total is None]
        partial = {kind: any(line.billing == kind for line in open_lines) for kind in ("one-time", "monthly")}
        suffix = " (partial, some prices to be confirmed)"
        doc.add_paragraph(f"One-time total: {_money(t.one_time)}{suffix if partial['one-time'] else ''}")
        doc.add_paragraph(f"Monthly total: {_money(t.monthly)}{suffix if partial['monthly'] else ''}")
        if not t.complete:
            note = doc.add_paragraph()
            r = note.add_run("These totals are partial: at least one price is still to be confirmed.")
            r.bold = True
            r.font.color.rgb = RED
    else:
        doc.add_paragraph("No priced items.")

    if proposal.timeline:
        doc.add_heading("Timeline", level=2)
        doc.add_paragraph(proposal.timeline.text + _refs(proposal.timeline))
    _bullets(doc, "Assumptions", proposal.assumptions)
    _bullets(doc, "Exclusions", proposal.exclusions)
    if proposal.open_questions:
        doc.add_heading("Open questions", level=2)
        for q in proposal.open_questions:
            doc.add_paragraph(q, style="List Bullet")

    sources: dict[str, str] = {}
    for item in [*proposal.scope, *proposal.assumptions, *proposal.exclusions, *([proposal.timeline] if proposal.timeline else [])]:
        for c in item.citations:
            sources[c.label] = f"{c.document_name}" + (f", page {c.page_number}" if c.page_number else "")
    for line in proposal.line_items:
        if line.citation:
            c = line.citation
            sources[c.label] = f"{c.document_name}" + (f", page {c.page_number}" if c.page_number else "")
    if sources:
        doc.add_heading("Sources", level=2)
        for label in sorted(sources, key=lambda x: int(x[1:])):
            doc.add_paragraph(f"[{label}] {sources[label]}")

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
