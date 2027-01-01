"""Request / response models for the Neutron API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    thread_id: str = Field(default="api-default", min_length=1, max_length=100)


class ApproveRequest(BaseModel):
    thread_id: str = Field(..., min_length=1, max_length=100)
    approved: bool
    feedback: str | None = None
    edited_args: dict[str, Any] | None = None
    allow_session: bool = False
    scope_folder: str | None = None
    aborted: bool = False
    typed_yes: bool = False


class ChatResponse(BaseModel):
    thread_id: str
    status: Literal["completed", "interrupted"]
    reply: str | None = None
    pending_action: dict[str, Any] | None = None


class IngestFileResult(BaseModel):
    file: str
    status: str
    chunks: int = 0
    message: str = ""


class IngestResponse(BaseModel):
    results: list[IngestFileResult]
    total_chunks: int
