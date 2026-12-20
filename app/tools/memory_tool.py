"""Long-term memory tools — lets Neutron explicitly remember and forget facts."""

from __future__ import annotations

from langchain_core.tools import tool

from app.rag.store import forget_fact, remember_fact
from app.tools.schemas import DeleteMemoryArgs, SaveMemoryArgs


@tool(args_schema=SaveMemoryArgs)
def save_memory(fact: str, category: str = "general") -> str:
    """Save a durable fact, preference, or decision about the user into long-term memory.

    Use this whenever the user shares something worth remembering in future sessions
    (preferences, personal details, project decisions). Store ONE atomic fact per call.
    Do NOT use it for small talk, one-off requests, or information already in the
    knowledge base.
    """
    return remember_fact(fact, category=category)


@tool(args_schema=DeleteMemoryArgs)
def delete_memory(fact: str) -> str:
    """Delete a previously saved memory/fact about the user (created by save_memory).

    Use this when the user asks to forget, remove, or delete something they asked you
    to remember (e.g. "delete my tea preference"). Pass a distinctive key phrase from
    the fact or its exact text. Only saved memories can be deleted — uploaded documents
    in the knowledge base are never touched. If several memories match, nothing is
    deleted and candidates are returned so you can confirm with the user or retry with
    the exact fact text.
    """
    return forget_fact(fact)
