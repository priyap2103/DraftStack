"""Data shapes for proposal generation.

Draft*  : what the LLM is allowed to write. Untrusted: it is validated, then checked by guardrails.
Proposal: what the rest of the app receives. Every citation and every price in it comes from our code.
"""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# ---- what the LLM writes (extra fields are ignored, so it cannot smuggle in names or ids) ----
class DraftText(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = Field(max_length=600)
    sources: list[str] = Field(default_factory=list, max_length=6)  # chunk labels such as "C1"


class DraftLine(BaseModel):
    model_config = ConfigDict(extra="ignore")
    service: str = Field(max_length=200)
    quantity: int = Field(default=1, ge=1, le=1000)
    unit_price: float | None = Field(default=None, ge=0, le=1e9)  # INR, null when the documents have no price
    billing: Literal["one-time", "monthly"]
    source: str | None = None  # one chunk label


class Draft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    summary: str = Field(max_length=1200)
    scope: list[DraftText] = Field(default_factory=list, max_length=15)
    line_items: list[DraftLine] = Field(default_factory=list, max_length=25)
    timeline: DraftText | None = None
    assumptions: list[DraftText] = Field(default_factory=list, max_length=15)
    exclusions: list[DraftText] = Field(default_factory=list, max_length=15)
    open_questions: list[str] = Field(default_factory=list, max_length=10)


# ---- what the app receives (built by our code) ----
class Citation(BaseModel):
    label: str
    document_name: str
    page_number: int | None
    chunk_id: str


class CitedText(BaseModel):
    text: str
    citations: list[Citation]
    needs_review: bool
    review_reason: str | None = None


class PricedLine(BaseModel):
    service: str
    quantity: int
    billing: Literal["one-time", "monthly"]
    unit_price: Decimal | None  # None means "To be confirmed"
    price_display: str
    line_total: Decimal | None
    citation: Citation | None
    verified: bool
    needs_review: bool
    review_reason: str | None = None


class Totals(BaseModel):
    one_time: Decimal
    monthly: Decimal
    complete: bool  # False when at least one line has an unconfirmed price, so the totals are partial


class Proposal(BaseModel):
    summary: str
    scope: list[CitedText]
    line_items: list[PricedLine]
    totals: Totals
    timeline: CitedText | None
    assumptions: list[CitedText]
    exclusions: list[CitedText]
    open_questions: list[str]
    needs_review: bool
    notes: list[str]
