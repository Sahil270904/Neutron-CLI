"""Neutron LangGraph state machine.

Flow:
    START -> agent --(no tool calls)--> END
               |
               +--(send_email call, approval required)--> approval (interrupt)
               |                                             |
               |                        (more email calls) ---+--> approval
               |                                             +--> tools
               +--(other tool calls)----------------------------> tools -> agent

The approval node calls LangGraph's `interrupt()` as its very first action, so
resuming it (via Command(resume=...)) has no duplicated side effects. The email
is only executed in the tools node after an explicit "approved" decision.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agent.llm import get_chat_model
from app.agent.prompts import build_system_prompt
from app.agent.state import AgentState
from app.config import get_settings
from app.db.audit import log_tool_call
from app.db.checkpointer import open_checkpointer
from app.tools.registry import ALL_TOOLS, execute_tool_call


def _last_ai_message(messages: list[AnyMessage]) -> AIMessage | None:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message
    return None


def _tc_id(tool_call: dict[str, Any]) -> str:
    """Stable tool_call id (some providers omit ids)."""
    return str(tool_call.get("id") or "")


def _unapproved_email_calls(state: AgentState) -> list[dict[str, Any]]:
    """send_email tool calls in the latest AI message that lack an approval decision."""
    ai = _last_ai_message(state.get("messages") or [])
    if ai is None or not ai.tool_calls:
        return []
    decisions = state.get("approval_decisions") or {}
    return [
        tc
        for tc in ai.tool_calls
        if tc.get("name") == "send_email" and _tc_id(tc) not in decisions
    ]


def approval_node(state: AgentState) -> dict[str, Any]:
    """Pause for human approval of a send_email draft; resume with the decision."""
    pending = _unapproved_email_calls(state)
    if not pending:
        return {}

    tc = pending[0]
    tc_id = _tc_id(tc)
    args = tc.get("args") or {}
    payload = {
        "type": "email_approval",
        "tool_call_id": tc_id,
        "action": "send_email",
        "to": args.get("to"),
        "cc": args.get("cc"),
        "subject": args.get("subject"),
        "body": args.get("body"),
        "instructions": "Approve to send this email, or reject with optional feedback.",
    }

    # First statement in the node: safe to re-run on resume.
    decision = interrupt(payload)

    if isinstance(decision, dict):
        approved = bool(decision.get("approved"))
        feedback = decision.get("feedback") or decision.get("reason")
        edited_args = decision.get("edited_args")
    else:
        approved = bool(decision)
        feedback = None
        edited_args = None

    record: dict[str, Any] = {"approved": approved, "feedback": feedback}
    if isinstance(edited_args, dict) and edited_args:
        record["edited_args"] = edited_args

    decisions = {**(state.get("approval_decisions") or {}), tc_id: record}
    return {"approval_decisions": decisions}


def route_after_approval(state: AgentState) -> str:
    if _unapproved_email_calls(state):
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

        if name == "send_email" and settings.approval_required_email:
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

        results.append(
            execute_tool_call(
                name=name, args=args, tool_call_id=tool_call_id, thread_id=thread_id
            )
        )

    return {"messages": results}


def build_graph(checkpointer: Any) -> Any:
    """Compile the Neutron StateGraph with the given checkpointer."""
    llm_with_tools = get_chat_model().bind_tools(ALL_TOOLS)

    def agent_node(state: AgentState) -> dict[str, Any]:
        messages = [SystemMessage(content=build_system_prompt()), *state["messages"]]
        response = llm_with_tools.invoke(messages)
        return {"messages": [response]}

    def route_after_agent(state: AgentState) -> str:
        ai = _last_ai_message(state.get("messages") or [])
        if ai is None or not ai.tool_calls:
            return END
        if get_settings().approval_required_email and _unapproved_email_calls(state):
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
