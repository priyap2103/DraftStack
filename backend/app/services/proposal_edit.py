"""A person edits a proposal -> a checked new version.

What the person may change: the summary, every statement, every price line, the timeline, the open questions.
What the person may NOT do: invent a source. A statement can cite only labels that the proposal already has (C1, C2, ...), and
our code looks the document name and page up again. A price that matches the cited document becomes "verified"; one that does not
stays "To be confirmed" unless the person ticks "I confirm this price", which makes it "manual" (visibly different from verified).
Totals, notes and needs_review are worked out again by the SAME code that checks a generated draft, never taken from the request.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.database.repository import SearchHit
from app.services import guardrails
from app.services.proposal import assemble_proposal
from app.services.proposal_models import CitedText, DraftLine, DraftText, Proposal


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EditText(Strict):
    text: str = Field(min_length=1, max_length=600)
    sources: list[str] = Field(default_factory=list, max_length=6)
    confirm: bool = False      # "I wrote or checked this myself": accepted even without a source


class EditLine(Strict):
    service: str = Field(min_length=1, max_length=200)
    quantity: int = Field(default=1, ge=1, le=1000)
    unit_price: float | None = Field(default=None, ge=0, le=1e9)
    billing: Literal["one-time", "monthly"]
    source: str | None = Field(default=None, max_length=10)
    confirm: bool = False      # "I confirm this price": accepted even if no document shows it


class EditProposal(Strict):
    base_version_no: int = Field(ge=1)   # the version the person was looking at; a newer save elsewhere makes this a conflict
    summary: str = Field(min_length=1, max_length=1200)
    scope: list[EditText] = Field(default_factory=list, max_length=15)
    line_items: list[EditLine] = Field(default_factory=list, max_length=25)
    timeline: EditText | None = None
    assumptions: list[EditText] = Field(default_factory=list, max_length=15)
    exclusions: list[EditText] = Field(default_factory=list, max_length=15)
    open_questions: list[str] = Field(default_factory=list, max_length=10)


def _text(item: EditText, label_map: dict[str, SearchHit]) -> CitedText:
    cited = guardrails.cite_text(DraftText(text=item.text, sources=item.sources), label_map)
    return guardrails.confirm_text_manually(cited) if cited.needs_review and item.confirm else cited


def _line(item: EditLine, label_map: dict[str, SearchHit]):
    line = guardrails.price_line(DraftLine(service=item.service, quantity=item.quantity, unit_price=item.unit_price,
                                           billing=item.billing, source=item.source), label_map)
    if not line.verified and item.confirm and item.unit_price is not None:
        return guardrails.confirm_line_manually(line, item.unit_price)
    return line


def apply_edit(edit: EditProposal, label_map: dict[str, SearchHit]) -> Proposal:
    return assemble_proposal(
        edit.summary, [_text(i, label_map) for i in edit.scope], [_line(i, label_map) for i in edit.line_items],
        _text(edit.timeline, label_map) if edit.timeline else None, [_text(i, label_map) for i in edit.assumptions],
        [_text(i, label_map) for i in edit.exclusions], [q[:300] for q in edit.open_questions if q.strip()])
