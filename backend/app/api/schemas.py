"""The shapes of what the API accepts. Anything outside these shapes is refused with 422 before our code runs.
Note what is NOT here: no user_id and no organization_id in any body. Who you are comes from the token, and which organization
is in the URL (which the database then checks against your memberships)."""
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)   # an unknown field (such as "user_id") is an error


class OrganizationCreate(Strict):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=3, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]{2,39}$")


class ClientCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    industry: str | None = Field(default=None, max_length=100)
    website: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("website")
    @classmethod
    def _http_only(cls, v):
        if v is not None and not re.match(r"^https?://", v, re.I):
            raise ValueError("The website must start with http:// or https://")
        return v


class GenerateRequest(Strict):
    client_id: UUID
    brief: str = Field(min_length=1, max_length=4000)
    title: str | None = Field(default=None, min_length=1, max_length=200)


class StatusChange(Strict):
    status: Literal["draft", "review", "approved", "rejected", "sent", "accepted", "archived"]
    comment: str | None = Field(default=None, max_length=1000)


class RegenerateRequest(Strict):
    base_version_no: int = Field(ge=1)
    feedback: str = Field(min_length=1, max_length=1000)
