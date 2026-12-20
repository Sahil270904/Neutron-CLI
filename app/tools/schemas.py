"""Strict Pydantic schemas for all tool arguments.

Malformed or hallucinated arguments are rejected here (or by the tool
executor) and turned into an error ToolMessage instead of crashing.
"""

from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field, field_validator


class LookupContactArgs(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Full or partial name of the person to look up (e.g. 'Rahul').",
    )
    relationship: str | None = Field(
        default=None,
        max_length=100,
        description="Optional relationship filter, e.g. 'friend', 'colleague', 'family'.",
    )


class RagSearchArgs(BaseModel):
    query: str = Field(
        ...,
        min_length=2,
        max_length=1000,
        description="What to search for in the user's personal knowledge base.",
    )
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="Number of passages to return (defaults to the configured RAG_TOP_K).",
    )


class SaveMemoryArgs(BaseModel):
    fact: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description=(
            "A single durable fact or preference about the user to remember across "
            "sessions (e.g. 'The user prefers concise emails with no emojis')."
        ),
    )
    category: str = Field(
        default="general",
        max_length=50,
        description="Short category label: preference, personal, project, contact, general.",
    )


class DeleteMemoryArgs(BaseModel):
    fact: str = Field(
        ...,
        min_length=2,
        max_length=500,
        description=(
            "A distinctive key phrase from the saved fact (e.g. 'tea preference') or the "
            "exact fact text, identifying which remembered fact to delete."
        ),
    )


class SendEmailArgs(BaseModel):
    to: EmailStr = Field(
        ...,
        description=(
            "Recipient email address. Must come from lookup_contact or be explicitly "
            "provided by the user — never invented."
        ),
    )
    subject: str = Field(..., min_length=1, max_length=300, description="Email subject line.")
    body: str = Field(..., min_length=1, max_length=20000, description="Plain-text email body.")
    cc: EmailStr | None = Field(
        default=None,
        description="Optional CC email address. Omit if not needed.",
    )

    @field_validator("cc", mode="before")
    @classmethod
    def _blank_cc_to_none(cls, value: object) -> object:
        # Models often send "" for optional fields; treat it as "no CC".
        return value or None
