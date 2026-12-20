"""Tool registry + audited executor.

To add a new "arm" (Calendar, GitHub, filesystem, OS commands...):
  1. Define a Pydantic args schema in app/tools/schemas.py.
  2. Create app/tools/<name>_tool.py with a @tool(args_schema=...) function.
  3. Import it below and append it to ALL_TOOLS.
  4. If it performs an irreversible action, route it through the approval node in
     app/agent/graph.py (see how send_email is handled).
"""

from __future__ import annotations

import json
import time
from typing import Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ValidationError

from app.db.audit import log_tool_call
from app.rag.retriever import rag_search
from app.tools.contacts_tool import lookup_contact
from app.tools.email_tool import send_email
from app.tools.memory_tool import delete_memory, save_memory

ALL_TOOLS: list[BaseTool] = [lookup_contact, rag_search, save_memory, delete_memory, send_email]
TOOLS_BY_NAME: dict[str, BaseTool] = {t.name: t for t in ALL_TOOLS}


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _fail(
    name: str,
    tool_call_id: str,
    content: str,
    *,
    args: dict[str, Any],
    thread_id: str | None,
    started: float,
    error: str | None = None,
) -> ToolMessage:
    log_tool_call(
        tool_name=name,
        arguments=args,
        result=content,
        status="error",
        thread_id=thread_id,
        error=error or content,
        duration_ms=_elapsed_ms(started),
    )
    return ToolMessage(content=content, tool_call_id=tool_call_id, name=name, status="error")


def execute_tool_call(
    *,
    name: str,
    args: dict[str, Any],
    tool_call_id: str,
    thread_id: str | None = None,
) -> ToolMessage:
    """Validate args, run the tool, audit-log it, and return a ToolMessage (never raises)."""
    started = time.perf_counter()
    tool = TOOLS_BY_NAME.get(name)

    if tool is None:
        return _fail(
            name,
            tool_call_id,
            f"Unknown tool '{name}'. Available tools: {', '.join(TOOLS_BY_NAME)}.",
            args=args,
            thread_id=thread_id,
            started=started,
        )

    try:
        schema = tool.args_schema
        if isinstance(schema, type) and issubclass(schema, BaseModel):
            clean_args = schema.model_validate(args).model_dump(mode="json")
        else:
            clean_args = dict(args)
    except ValidationError as exc:
        return _fail(
            name,
            tool_call_id,
            f"Invalid arguments for tool '{name}'. Fix them and try again. "
            f"Validation errors: {exc.errors(include_url=False)}",
            args=args,
            thread_id=thread_id,
            started=started,
            error=str(exc),
        )

    try:
        output = tool.invoke(clean_args)
        if not isinstance(output, str):
            output = json.dumps(output, default=str)
        log_tool_call(
            tool_name=name,
            arguments=clean_args,
            result=output,
            status="success",
            thread_id=thread_id,
            duration_ms=_elapsed_ms(started),
        )
        return ToolMessage(content=output, tool_call_id=tool_call_id, name=name, status="success")
    except Exception as exc:
        return _fail(
            name,
            tool_call_id,
            f"Tool '{name}' failed: {exc}",
            args=clean_args,
            thread_id=thread_id,
            started=started,
            error=str(exc),
        )
