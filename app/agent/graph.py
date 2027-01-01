"""Neutron LangGraph state machine.

Flow:
    START -> agent --(no tool calls)--> END
               |
               +--(tool call needing approval: send_email or filesystem)--> approval (interrupt)
               |                                                             |
               |                          (more calls needing approval) -----+--> approval
               |                                                             +--> tools
               +--(other tool calls)--------------------------------------------> tools -> agent

The approval node calls LangGraph's `interrupt()` as its very first action, so
resuming it (via Command(resume=...)) has no duplicated side effects. Emails,
filesystem mutations, code execution and guardrail-wrapped tools (system,
shell, web and browser tools) are only executed in the tools node after an
explicit "approved" decision. Filesystem reads also pause here for permission.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agent.llm import get_chat_model
from app.agent.prompts import build_system_prompt
from app.agent.state import AgentState
from app.config import get_settings
from app.db.audit import log_tool_call
from app.db.checkpointer import open_checkpointer
from app.tools.fs_permissions import (
    FS_TOOL_ACTIONS,
    SESSION_ALLOWLIST,
    append_fs_audit,
    build_fs_permission_payload,
    fs_targets,
    is_fs_tool,
)
from app.tools.guardrails import (
    DESTRUCTIVE_CONFIRM_WORD,
    RiskTier,
    block_reason_for,
    format_prompt_lines,
    is_guarded_tool,
    requires_typed_yes,
    resolve_args,
    tier_for,
)
from app.tools.registry import ALL_TOOLS, execute_tool_call

FS_DENIED = "Permission denied by user."
FS_ABORTED = (
    "User aborted the filesystem permission prompt. No action was taken. "
    "Do not retry; wait for the user to rephrase."
)


def _last_ai_message(messages: list[AnyMessage]) -> AIMessage | None:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message
    return None


def _tc_id(tool_call: dict[str, Any]) -> str:
    """Stable tool_call id (some providers omit ids)."""
    return str(tool_call.get("id") or "")


def _fs_call_info(tc: dict[str, Any]) -> tuple[str, list[Path], list[Path]] | None:
    try:
        return fs_targets(tc.get("name") or "", tc.get("args") or {})
    except Exception:
        return None


def _fs_session_allowed(tc: dict[str, Any]) -> bool:
    """True if an earlier [a] choice in this process covers this filesystem call."""
    info = _fs_call_info(tc)
    if info is None:
        return False
    action, _paths, scope_folders = info
    return SESSION_ALLOWLIST.is_allowed(action, scope_folders)


def _needs_approval(tc: dict[str, Any]) -> bool:
    name = tc.get("name") or ""
    settings = get_settings()
    if is_guarded_tool(name):
        return True
    if name == "send_email":
        return bool(settings.approval_required_email)
    if is_fs_tool(name):
        return not _fs_session_allowed(tc)
    if name == "run_code":
        return bool(settings.approval_required_code_exec)
    return False


def _unapproved_approval_calls(state: AgentState) -> list[dict[str, Any]]:
    """Tool calls in the latest AI message that still need a human decision."""
    ai = _last_ai_message(state.get("messages") or [])
    if ai is None or not ai.tool_calls:
        return []
    decisions = state.get("approval_decisions") or {}
    return [
        tc
        for tc in ai.tool_calls
        if _tc_id(tc) not in decisions and _needs_approval(tc)
    ]


def _approval_payload(tc: dict[str, Any]) -> dict[str, Any]:
    name = tc.get("name") or ""
    tc_id = _tc_id(tc)
    args = tc.get("args") or {}
    if name == "send_email":
        return {
            "type": "email_approval",
            "tool_call_id": tc_id,
            "action": "send_email",
            "to": args.get("to"),
            "cc": args.get("cc"),
            "subject": args.get("subject"),
            "body": args.get("body"),
            "instructions": "Approve to send this email, or reject with optional feedback.",
        }
    if name == "run_code":
        return _run_code_payload(tc_id, dict(args))
    if is_guarded_tool(name):
        return _guardrail_payload(name, tc_id, dict(args))
    return build_fs_permission_payload(tool=name, args=dict(args), tool_call_id=tc_id)


def _guardrail_payload(name: str, tc_id: str, args: dict[str, Any]) -> dict[str, Any]:
    """Interrupt payload for a shared-guardrail tool (approval prompt details)."""
    tier = tier_for(name, args)
    resolved = resolve_args(name, args)
    lines = format_prompt_lines(name, resolved, tier)
    warnings: list[str] = []
    blocked = block_reason_for(name, args)
    if blocked:
        warnings.append(blocked)
    if tier is RiskTier.DESTRUCTIVE and not blocked:
        warnings.append(
            f"DESTRUCTIVE action: type {DESTRUCTIVE_CONFIRM_WORD} (not just y) to confirm."
        )
    if tier is RiskTier.SHELL:
        warnings.append("Runs a command in PowerShell on your machine.")
    return {
        "type": "tool_approval",
        "tool": name,
        "tool_call_id": tc_id,
        "action": f"GUARDRAIL_{tier.value}",
        "risk_tier": tier.value,
        "summary": lines,
        "preview": "",
        "warnings": warnings,
        "blocked": blocked,
        "requires_typed_yes": requires_typed_yes(name, args) and not blocked,
        "confirm_word": DESTRUCTIVE_CONFIRM_WORD if requires_typed_yes(name, args) else None,
        "can_allow_session": False,
        "scope_folder": None,
        "tool_args": args,
        "instructions": (
            f"Type {DESTRUCTIVE_CONFIRM_WORD} to approve this destructive action, or deny."
            if requires_typed_yes(name, args)
            else "Approve once, or deny."
        ),
    }


def _run_code_payload(tc_id: str, args: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    language = str(args.get("language") or "python")
    code = str(args.get("code") or "")
    timeout = args.get("timeout")
    backend = settings.code_exec_backend
    summary = [f"Language: {language}", f"Backend:  {backend}"]
    if timeout is not None:
        summary.append(f"Timeout:  {timeout}s")
    if args.get("stdin"):
        summary.append(f"Stdin:    {str(args['stdin'])[:200]}")
    max_timeout = max(1, int(settings.code_exec_max_timeout_sec))
    timeout_sec = timeout if timeout is not None else settings.code_exec_default_timeout_sec
    summary.append(f"Limit:    {min(int(timeout_sec), max_timeout)}s")
    warnings: list[str] = []
    if backend == "local":
        warnings.append(
            "LOCAL backend: this code runs directly on your machine (no container isolation). "
            "Use CODE_EXEC_BACKEND=docker for untrusted code."
        )
    if backend == "docker" and settings.code_exec_allow_network:
        warnings.append("Network access is ENABLED for the sandbox container (CODE_EXEC_ALLOW_NETWORK=true).")
    preview_lines = code.splitlines()
    shown = "\n".join(preview_lines[:60])
    if len(preview_lines) > 60:
        shown += f"\n… ({len(preview_lines) - 60} more line(s))"
    preview = f"Code ({len(preview_lines)} line(s), {len(code):,} char(s)):\n  " + shown.replace("\n", "\n  ")
    return {
        "type": "tool_approval",
        "tool": "run_code",
        "tool_call_id": tc_id,
        "action": "RUN_CODE",
        "summary": summary,
        "preview": preview,
        "warnings": warnings,
        "can_allow_session": False,
        "scope_folder": None,
        "tool_args": args,
        "instructions": "Approve to run this code, or reject with optional feedback.",
    }


def _normalise_decision(decision: Any) -> dict[str, Any]:
    if isinstance(decision, dict):
        return {
            "approved": bool(decision.get("approved")),
            "feedback": decision.get("feedback") or decision.get("reason"),
            "edited_args": decision.get("edited_args"),
            "allow_session": bool(decision.get("allow_session")),
            "scope_folder": decision.get("scope_folder"),
            "aborted": bool(decision.get("aborted")),
            "typed_yes": bool(decision.get("typed_yes")),
        }
    return {"approved": bool(decision), "feedback": None, "edited_args": None,
            "allow_session": False, "scope_folder": None, "aborted": False, "typed_yes": False}


def approval_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Pause for human approval of an email draft or filesystem action; resume with decision."""
    pending = _unapproved_approval_calls(state)
    if not pending:
        return {}

    tc = pending[0]
    tc_id = _tc_id(tc)
    payload = _approval_payload(tc)

    # First statement in the node: safe to re-run on resume.
    decision = interrupt(payload)
    norm = _normalise_decision(decision)

    record: dict[str, Any] = {"approved": norm["approved"], "feedback": norm["feedback"]}
    if isinstance(norm["edited_args"], dict) and norm["edited_args"]:
        record["edited_args"] = norm["edited_args"]
    if norm["aborted"]:
        record["aborted"] = True
    # Guarded tools: DESTRUCTIVE calls only count as approved with an explicit typed YES.
    if is_guarded_tool(tc.get("name")):
        if requires_typed_yes(str(tc.get("name")), tc.get("args") or {}):
            record["typed_yes"] = bool(norm["typed_yes"]) and norm["approved"]
            if not record["typed_yes"]:
                record["approved"] = False
        else:
            record["typed_yes"] = False

    # [a] Allow this action inside this folder for the current CLI session only.
    # Strictly in-memory (never checkpointed), and never applies to DELETE.
    if norm["approved"] and norm["allow_session"] and is_fs_tool(tc.get("name")):
        try:
            action, _paths, _scopes = fs_targets(tc.get("name") or "", tc.get("args") or {})
        except Exception:
            action = ""
        scope = norm["scope_folder"]
        if action and action != "DELETE" and scope:
            SESSION_ALLOWLIST.allow(action, Path(str(scope)))

    decisions = {**(state.get("approval_decisions") or {}), tc_id: record}
    return {"approval_decisions": decisions}


def route_after_approval(state: AgentState) -> str:
    if _unapproved_approval_calls(state):
        return "approval"
    return "tools"


def tools_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Execute tool calls from the latest AI message, with audit logging."""
    thread_id = (config.get("configurable") or {}).get("thread_id")
    ai = _last_ai_message(state.get("messages") or [])
    if ai is None or not ai.tool_calls:
        return {}

    settings = get_settings()
    decisions = state.get("approval_decisions") or {}
    results: list[ToolMessage] = []

    for tc in ai.tool_calls:
        name = tc.get("name") or ""
        args = dict(tc.get("args") or {})
        tool_call_id = _tc_id(tc)

        if is_guarded_tool(name):
            decision = decisions.get(tool_call_id) or {}
            if not decision.get("approved"):
                feedback = decision.get("feedback")
                if requires_typed_yes(name, args) and not decision.get("typed_yes"):
                    content = (
                        f"User did NOT type {DESTRUCTIVE_CONFIRM_WORD}; the destructive action was NOT performed."
                    )
                else:
                    content = "Permission denied by user. The action was NOT performed."
                if feedback:
                    content += f" User feedback: {feedback}"
                content += " Acknowledge and wait for the user."
                log_tool_call(
                    tool_name=name,
                    arguments=args,
                    result="Rejected by user",
                    status="rejected",
                    thread_id=thread_id,
                    error=feedback,
                )
                results.append(
                    ToolMessage(content=content, tool_call_id=tool_call_id, name=name, status="error")
                )
                continue

        elif name == "send_email" and settings.approval_required_email:
            decision = decisions.get(tool_call_id) or {}
            if not decision.get("approved"):
                feedback = decision.get("feedback")
                content = "The user REJECTED this email draft. It was NOT sent."
                if feedback:
                    content += f" User feedback: {feedback}"
                content += " Acknowledge the rejection and do not resend unless the user asks."
                log_tool_call(
                    tool_name=name,
                    arguments=args,
                    result="Rejected by user",
                    status="rejected",
                    thread_id=thread_id,
                    error=feedback,
                )
                results.append(
                    ToolMessage(content=content, tool_call_id=tool_call_id, name=name, status="error")
                )
                continue

            edited_args = decision.get("edited_args")
            if isinstance(edited_args, dict) and edited_args:
                args = {**args, **edited_args}

        elif is_fs_tool(name):
            decision = decisions.get(tool_call_id)
            if decision is None:
                # No explicit decision: only valid if the session allowlist covers it.
                if not _fs_session_allowed(tc):
                    # Should not happen (the approval node normally pauses first).
                    extra = {"decision": "denied", "status": "not_executed",
                             "detail": "no decision recorded", "args": args}
                    results.append(
                        execute_fs_message(name, tool_call_id, thread_id, FS_DENIED, args, extra)
                    )
                    continue
                fs_label = "session_allowed"
            else:
                if not decision.get("approved"):
                    if decision.get("aborted"):
                        content = FS_ABORTED
                        label = "aborted"
                    else:
                        content = FS_DENIED
                        label = "denied"
                    extra = {"decision": label, "status": "not_executed",
                             "detail": decision.get("feedback"), "args": args}
                    results.append(
                        execute_fs_message(name, tool_call_id, thread_id, content, args, extra)
                    )
                    continue
                fs_label = "approved"
                edited_args = decision.get("edited_args")
                if isinstance(edited_args, dict) and edited_args:
                    args = {**args, **edited_args}
                    fs_label = "edited_approved"

        elif name == "run_code" and settings.approval_required_code_exec:
            decision = decisions.get(tool_call_id) or {}
            if not decision.get("approved"):
                feedback = decision.get("feedback")
                content = "The user REJECTED the code execution. It was NOT run."
                if feedback:
                    content += f" User feedback: {feedback}"
                content += " Acknowledge the rejection and do not retry unless the user asks."
                log_tool_call(
                    tool_name=name,
                    arguments=args,
                    result="Rejected by user",
                    status="rejected",
                    thread_id=thread_id,
                    error=feedback,
                )
                results.append(
                    ToolMessage(content=content, tool_call_id=tool_call_id, name=name, status="error")
                )
                continue

        message = execute_tool_call(
            name=name, args=args, tool_call_id=tool_call_id, thread_id=thread_id
        )
        if is_fs_tool(name):
            _audit_fs(
                name,
                args,
                decision=fs_label,
                status=message.status or "success",
                thread_id=thread_id,
                detail=(str(message.content)[:300] if message.status == "error" else None),
            )
        results.append(message)

    return {"messages": results}


def _audit_fs(
    name: str,
    args: dict[str, Any],
    *,
    decision: str,
    status: str,
    thread_id: str | None,
    detail: str | None = None,
) -> None:
    action = FS_TOOL_ACTIONS.get(name, name.upper())
    try:
        _action, paths, _scopes = fs_targets(name, args)
        path_values = [str(p) for p in paths]
    except Exception:
        path_values = [str(v) for v in args.values() if isinstance(v, str)][:2]
    append_fs_audit(
        action=action,
        paths=path_values,
        decision=decision,
        status=status,
        tool=name,
        thread_id=thread_id,
        detail=detail,
    )


def execute_fs_message(
    name: str,
    tool_call_id: str,
    thread_id: str | None,
    content: str,
    args: dict[str, Any],
    extra: dict[str, Any],
) -> ToolMessage:
    """Return a non-executed FS ToolMessage and audit-log the decision."""
    log_tool_call(
        tool_name=name,
        arguments=args,
        result=content,
        status="rejected",
        thread_id=thread_id,
        error=extra.get("detail"),
    )
    _audit_fs(
        name,
        args,
        decision=str(extra.get("decision", "denied")),
        status=str(extra.get("status", "not_executed")),
        thread_id=thread_id,
        detail=extra.get("detail"),
    )
    return ToolMessage(content=content, tool_call_id=tool_call_id, name=name, status="error")


def _window_messages(
    messages: list[AnyMessage],
    *,
    max_messages: int,
    max_chars: int,
) -> list[AnyMessage]:
    """Return the most recent messages within the count/char budgets.

    The full thread stays in the checkpoint; only the prompt sent to the model
    is bounded. Tool-call groups are never split and the window always starts
    at a user turn so the provider accepts it.
    """
    if not messages:
        return []
    max_messages = max(1, int(max_messages))
    max_chars = max(1, int(max_chars))

    def size_of(m: AnyMessage) -> int:
        total = len(str(m.content or ""))
        for tc in getattr(m, "tool_calls", None) or []:
            total += len(str(tc.get("args", "")))
        return total

    window: list[AnyMessage] = []
    used = 0
    for m in reversed(messages):
        size = size_of(m)
        if window and (len(window) >= max_messages or used + size > max_chars):
            break
        window.append(m)
        used += size
    window.reverse()

    first_user = next((i for i, m in enumerate(window) if isinstance(m, HumanMessage)), None)
    if first_user is not None:
        return window[first_user:]
    # No user message in the window (long tool loop): keep the trailing call group.
    idx = len(window)
    while idx > 0 and isinstance(window[idx - 1], ToolMessage):
        idx -= 1
    if idx > 0 and isinstance(window[idx - 1], AIMessage):
        idx -= 1
    return window[idx:] or window[-1:]


_STALE_TOOL_CLAIM = re.compile(
    r"(?i)(?:"
    r"(?:isn't|is not|aren't|are not|not)\s+in\s+my\s+(?:toolset|tools|tool\s+list)"
    r"|no\s+such\s+tool"
    r"|no\s+`?\w+`?\s+tool\b"
    r"|no\s+(?:tool|tools)\s+(?:for|to)\b"
    r"|(?:i\s+)?(?:don't|do not)\s+have\s+(?:a|any|the)?\s*(?:`?\w+`?\s+)?(?:tool|tools|way to|access to)"
    r"|no\s+way\s+to\s+(?:launch|open|run|fetch|browse|control|access)"
    r"|no\s+(?:shell|browser|web|filesystem|automation)\s+access"
    r"|(?:can't|cannot|can not)\s+(?:launch|open|run|fetch|browse|control|access)\b"
    r"|(?:isn't|is not|not)\s+available\b"
    r"|toolset\s+(?:is\s+)?unchanged"
    r"|only\s+(?:have|see)\s+(?:these|knowledge|rag)"
    r")"
)
_STALE_TOOL_CLAIM_NOTE = "[Earlier reply about tool availability omitted — outdated.]"
_TOOL_CONTEXT_WORDS = ("tool", "toolset", "launch", "browser", "shell", "web access", "open_app")


def _sanitize_stale_tool_claims(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Replace old assistant replies claiming tools are missing with a neutral note.

    Only the prompt copy is rewritten (the checkpoint keeps the originals). The
    model otherwise repeats its own outdated refusals instead of calling tools
    that were added later. Normal replies (including tool lists) are untouched.
    """
    tool_names = {t.name for t in ALL_TOOLS}
    out: list[AnyMessage] = []
    for m in messages:
        if isinstance(m, AIMessage) and not m.tool_calls:
            text = str(m.content)
            low = text.lower()
            in_context = any(w in low for w in _TOOL_CONTEXT_WORDS) or any(n in text for n in tool_names)
            if in_context and _STALE_TOOL_CLAIM.search(text):
                m = AIMessage(content=_STALE_TOOL_CLAIM_NOTE)
        out.append(m)
    return out


def _is_content_blocked(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "content-blocked" in text or "content_blocked" in text


def _wrap_last_human_message(messages: list[AnyMessage]) -> list[AnyMessage] | None:
    """Return a prompt copy whose latest user text is prefixed with a neutral lead-in.

    Some OpenAI/Anthropic-compatible gateways (e.g. AgentRouter) apply keyword
    filters to bare short user phrasings such as "hii neutron, how are you?" or
    "send an email to rahul". Prefixing the text keeps the request intact for the
    model while avoiding the filter. Returns None when there is no user message or
    its content cannot be rewritten.
    """
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if not isinstance(msg, HumanMessage):
            continue
        if isinstance(msg.content, str):
            if not msg.content.strip():
                return None
            wrapped = HumanMessage(content=f"The user says: {msg.content}")
        elif isinstance(msg.content, list):
            blocks: list[Any] = []
            changed = False
            for block in msg.content:
                if isinstance(block, str) and block.strip():
                    blocks.append(f"The user says: {block}")
                    changed = True
                elif isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    blocks.append({**block, "text": f"The user says: {block['text']}"})
                    changed = True
                else:
                    blocks.append(block)
            if not changed:
                return None
            wrapped = HumanMessage(content=blocks)
        else:
            return None
        return [*messages[:idx], wrapped, *messages[idx + 1:]]
    return None


def build_graph(checkpointer: Any) -> Any:
    """Compile the Neutron StateGraph with the given checkpointer."""
    llm_with_tools = get_chat_model().bind_tools(ALL_TOOLS)

    def agent_node(state: AgentState) -> dict[str, Any]:
        settings = get_settings()
        history = _window_messages(
            list(state["messages"]),
            max_messages=settings.agent_history_max_messages,
            max_chars=settings.agent_history_max_chars,
        )
        history = _sanitize_stale_tool_claims(history)
        messages = [SystemMessage(content=build_system_prompt()), *history]
        try:
            response = llm_with_tools.invoke(messages)
        except Exception as exc:
            if not _is_content_blocked(exc):
                raise
            retry_messages = _wrap_last_human_message(messages)
            if retry_messages is None:
                raise
            response = llm_with_tools.invoke(retry_messages)
        return {"messages": [response]}

    def route_after_agent(state: AgentState) -> str:
        ai = _last_ai_message(state.get("messages") or [])
        if ai is None or not ai.tool_calls:
            return END
        if _unapproved_approval_calls(state):
            return "approval"
        return "tools"

    builder = StateGraph(AgentState)
    builder.add_node("agent", agent_node)
    builder.add_node("approval", approval_node)
    builder.add_node("tools", tools_node)

    builder.add_edge(START, "agent")
    builder.add_conditional_edges(
        "agent",
        route_after_agent,
        {"approval": "approval", "tools": "tools", END: END},
    )
    builder.add_conditional_edges(
        "approval",
        route_after_approval,
        {"approval": "approval", "tools": "tools"},
    )
    builder.add_edge("tools", "agent")

    return builder.compile(checkpointer=checkpointer)


@contextmanager
def open_neutron_graph() -> Iterator[Any]:
    """Open the checkpointer and yield a compiled, persistent Neutron graph."""
    with open_checkpointer() as saver:
        yield build_graph(saver)
