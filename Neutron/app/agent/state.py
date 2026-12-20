"""LangGraph state definition for the Neutron agent."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    # Full conversation history (persisted by the Postgres checkpointer)
    messages: Annotated[list[AnyMessage], add_messages]
    # Approval decisions keyed by tool_call_id: {"approved": bool, "feedback": str|None,
    # "edited_args": dict|None}. Merged manually by the approval node.
    approval_decisions: dict[str, dict[str, Any]]
