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

from app.config import get_settings
from app.db.audit import log_tool_call
from app.rag.retriever import rag_search
from app.tools.browser_control import BROWSER_TOOLS
from app.tools.browser_control.session import set_current_thread_id
from app.tools.code_execution import run_code
from app.tools.contacts_tool import lookup_contact
from app.tools.conversation_tool import read_conversation, search_conversations
from app.tools.email_tool import send_email
from app.tools.fs_tool import (
    create_folder,
    delete_path,
    list_dir,
    move_or_rename,
    read_text_file,
    write_text_file,
)
from app.tools.guardrails import is_guarded_tool, preapproved
from app.tools.memory_tool import delete_memory, save_memory, search_memory, update_memory
from app.tools.system_tool import (
    clipboard_read,
    clipboard_write,
    get_system_info,
    open_app,
    open_url,
    run_command,
)
from app.tools.web_browsing import web_fetch

_BASE_TOOLS: list[BaseTool] = [
    lookup_contact,
    rag_search,
    search_conversations,
    read_conversation,
    search_memory,
    save_memory,
    update_memory,
    delete_memory,
    send_email,
    list_dir,
    read_text_file,
    create_folder,
    write_text_file,
    move_or_rename,
    delete_path,
]

# Tools gated by ENABLE_* feature flags (read at import; .env changes need a restart).
_FEATURE_TOOLS: list[tuple[str, BaseTool]] = [
    ("enable_web_browsing", web_fetch),
    *[("enable_browser_control", t) for t in BROWSER_TOOLS],
    ("enable_code_execution", run_code),
    *[
        ("enable_system_tools", t)
        for t in (get_system_info, clipboard_read, clipboard_write, open_app, open_url)
    ],
    ("enable_shell_tools", run_command),
]


def _enabled_tools() -> list[BaseTool]:
    settings = get_settings()
    tools = list(_BASE_TOOLS)
    for flag, tool in _FEATURE_TOOLS:
        if getattr(settings, flag, False):
            tools.append(tool)
    return tools


ALL_TOOLS: list[BaseTool] = _enabled_tools()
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
        set_current_thread_id(thread_id)
        # Guarded tools already collected the user's decision in the approval node;
        # the preapproved() contextvar makes the wrapper skip the CLI prompt so the
        # user is not asked twice.
        if is_guarded_tool(name):
            with preapproved():
                output = tool.invoke(clean_args)
        else:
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
    finally:
        set_current_thread_id(None)
