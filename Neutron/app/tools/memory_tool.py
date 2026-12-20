"""Long-term memory tool — lets Neutron explicitly remember durable facts."""

from __future__ import annotations

from langchain_core.tools import tool

from app.rag.store import remember_fact
from app.tools.schemas import SaveMemoryArgs


@tool(args_schema=SaveMemoryArgs)
def save_memory(fact: str, category: str = "general") -> str:
    """Save a durable fact, preference, or decision about the user into long-term memory.

    Use this whenever the user shares something worth remembering in future sessions
    (preferences, personal details, project decisions). Store ONE atomic fact per call.
    Do NOT use it for small talk, one-off requests, or information already in the
    knowledge base.
    """
    return remember_fact(fact, category=category)
