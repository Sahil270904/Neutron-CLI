"""Audit logging into the action_logs table.

Every tool invocation (including rejected approvals) is recorded here.
Failures to write an audit row are logged but never crash a tool call.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.db.models import ActionLog
from app.db.session import session_scope

logger = logging.getLogger(__name__)

_MAX_TEXT = 8000


def _truncate(value: str | None) -> str | None:
    if value is None:
        return None
    return value if len(value) <= _MAX_TEXT else value[:_MAX_TEXT] + "...[truncated]"


def _json_safe(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        value = {"value": value}
    try:
        return json.loads(json.dumps(value, default=str))
    except Exception:
        return {"raw": str(value)}


def log_tool_call(
    *,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    result: str | None = None,
    status: str = "success",
    thread_id: str | None = None,
    error: str | None = None,
    duration_ms: int | None = None,
) -> None:
    """Insert one audit row. Never raises."""
    try:
        with session_scope() as session:
            session.add(
                ActionLog(
                    thread_id=thread_id,
                    tool_name=tool_name,
                    arguments=_json_safe(arguments or {}),
                    result=_truncate(result),
                    status=status,
                    error=_truncate(error),
                    duration_ms=duration_ms,
                )
            )
    except Exception:  # pragma: no cover - audit must never break the agent
        logger.exception("Failed to write action log for tool '%s'", tool_name)
