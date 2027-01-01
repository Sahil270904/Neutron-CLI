"""Shared turn runner used by both the CLI and the FastAPI layer.

Yields structured events while streaming a graph turn:
  {"type": "node", "node": "agent"|"tools"|"approval", "data": {...}}
  {"type": "interrupt", "payload": {...}}     # waiting for human approval
  {"type": "final", "reply": "..."}           # turn complete
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage

from app.config import get_settings


def make_config(thread_id: str) -> dict[str, Any]:
    settings = get_settings()
    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": settings.agent_max_iterations * 2 + 6,
    }


def extract_text(content: Any) -> str:
    """Normalize message content (str or list of content blocks) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") in ("text", None) and "text" in block:
                    parts.append(str(block.get("text", "")))
        return "\n".join(p for p in parts if p).strip()
    return str(content or "")


def _interrupt_payload_from_update(update: Any) -> Any:
    items = update if isinstance(update, (list, tuple)) else [update]
    for item in items:
        if hasattr(item, "value"):
            return item.value
    return items[0] if items else None


def pending_interrupt(snapshot: Any) -> Any:
    """Return the pending interrupt payload from a graph snapshot, if any."""
    if snapshot is None:
        return None
    tasks = getattr(snapshot, "tasks", None) or ()
    for task in tasks:
        interrupts = getattr(task, "interrupts", None) or ()
        for intr in interrupts:
            return getattr(intr, "value", intr)
    return None


def _summarize_node(node: str, update: Any) -> dict[str, Any]:
    if not isinstance(update, dict):
        return {}
    if node == "agent":
        message = None
        for m in update.get("messages", []):
            if isinstance(m, AIMessage):
                message = m
        if message is None:
            return {}
        return {
            "tool_calls": [
                {"name": tc.get("name"), "args": tc.get("args") or {}}
                for tc in (message.tool_calls or [])
            ],
            "content": extract_text(message.content),
        }
    if node == "tools":
        return {
            "results": [
                {
                    "tool_call_id": getattr(m, "tool_call_id", None),
                    "name": getattr(m, "name", None),
                    "content": extract_text(m.content),
                    "status": getattr(m, "status", "success"),
                }
                for m in update.get("messages", [])
                if isinstance(m, ToolMessage)
            ]
        }
    if node == "approval":
        return {"approval_decisions": update.get("approval_decisions", {})}
    return {}


def _final_reply(messages: list[AnyMessage]) -> str:
    for m in reversed(messages):
        if isinstance(m, AIMessage) and not m.tool_calls:
            text = extract_text(m.content)
            if text:
                return text
    for m in reversed(messages):
        if isinstance(m, AIMessage):
            text = extract_text(m.content)
            if text:
                return text
    return ""


def _chunk_text(message: Any) -> str:
    """Plain text from a streamed LLM chunk (empty for tool-call-only chunks)."""
    if message is None:
        return ""
    # Only assistant token chunks carry the answer. Tool outputs / human echoes
    # are skipped so the UI never shows duplicate or internal text.
    if getattr(message, "type", "") not in ("AIMessageChunk", "AIMessage"):
        return ""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        # Keep whitespace verbatim: streamed deltas like " there" must not be
        # stripped or words run together in the UI.
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in ("text", None):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def iter_turn(
    graph: Any,
    thread_id: str,
    graph_input: Any,
    *,
    stream_tokens: bool = False,
) -> Iterator[dict[str, Any]]:
    """Run one graph turn (new message or Command(resume=...)), yielding events.

    With ``stream_tokens=True`` the agent's text is also yielded incrementally as
    ``{"type": "token", "text": "..."}`` events while it is being generated.
    """
    config = make_config(thread_id)
    saw_interrupt = False
    modes: Any = ["updates", "messages"] if stream_tokens else "updates"

    for chunk in graph.stream(graph_input, config=config, stream_mode=modes):
        if stream_tokens and isinstance(chunk, tuple) and len(chunk) == 2 and isinstance(chunk[0], str):
            stream_mode_name, payload = chunk
            if stream_mode_name == "messages":
                try:
                    message, metadata = payload
                except Exception:
                    continue
                if (metadata or {}).get("langgraph_node") != "agent":
                    continue
                text = _chunk_text(message)
                if text:
                    yield {"type": "token", "text": text}
                continue
            if stream_mode_name != "updates":
                continue
            chunk = payload
        if not isinstance(chunk, dict):
            continue
        for node, update in chunk.items():
            if node == "__interrupt__":
                saw_interrupt = True
                yield {"type": "interrupt", "payload": _interrupt_payload_from_update(update)}
            elif node in ("agent", "tools", "approval"):
                yield {"type": "node", "node": node, "data": _summarize_node(node, update)}

    if saw_interrupt:
        return

    snapshot = graph.get_state(config)
    pending = pending_interrupt(snapshot)
    if pending is not None:
        yield {"type": "interrupt", "payload": pending}
        return

    messages = (snapshot.values or {}).get("messages", []) if snapshot else []
    yield {"type": "final", "reply": _final_reply(messages)}
