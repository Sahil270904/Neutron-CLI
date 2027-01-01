"""Long-term memory tools — search, remember, update, and forget facts."""

from __future__ import annotations

from langchain_core.tools import tool

from app.rag.store import forget_fact, remember_fact, search_memory as search_memories, update_fact
from app.tools.schemas import (
    DeleteMemoryArgs,
    SaveMemoryArgs,
    SearchMemoryArgs,
    UpdateMemoryArgs,
)


@tool(args_schema=SearchMemoryArgs)
def search_memory(query: str, top_k: int = 5) -> str:
    """Search saved memories (facts/preferences the user asked you to remember) only.

    ALWAYS call this first when the user asks you to remember, update, correct, or
    change a preference/fact, and before calling delete_memory. Returns matching
    memories with their `id`, `fact`, `category`, and similarity `score`.
    - If a related or conflicting memory exists, call update_memory(memory_id, new_content)
      to overwrite it instead of creating a duplicate.
    - If nothing relevant exists, call save_memory.
    - To forget something, pass the matching `id` to delete_memory.
    Uploaded documents are not returned by this tool (use rag_search for those).
    """
    return search_memories(query, top_k=top_k)


@tool(args_schema=SaveMemoryArgs)
def save_memory(fact: str, category: str = "general") -> str:
    """Save a new durable fact, preference, or decision about the user into long-term memory.

    ONLY use this after search_memory confirms no related or conflicting memory exists.
    If a related memory exists, use update_memory instead. Store ONE atomic fact per call.
    Do NOT use it for small talk, one-off requests, or information already in the
    knowledge base.
    """
    return remember_fact(fact, category=category)


@tool(args_schema=UpdateMemoryArgs)
def update_memory(memory_id: int, new_content: str, category: str | None = None) -> str:
    """Overwrite an existing saved memory (by id) when the user updates, corrects, or
    changes a remembered fact/preference.

    Call search_memory first to find the right memory_id. Never create a duplicate with
    save_memory when a related or conflicting memory already exists. Returns the previous
    and new fact so you can confirm the exact change to the user (e.g. "Updated your
    drink preference from tea to coffee."). Uploaded documents are never modified.
    """
    return update_fact(memory_id, new_content, category=category)


@tool(args_schema=DeleteMemoryArgs)
def delete_memory(fact: str | None = None, memory_id: int | None = None) -> str:
    """Delete a previously saved memory/fact about the user.

    Call search_memory first, then pass the matching `memory_id` (preferred) or a
    distinctive key phrase / exact fact text in `fact` (e.g. "delete my tea preference").
    Only saved memories can be deleted — uploaded documents in the knowledge base are
    never touched. If several memories match, nothing is deleted and candidates are
    returned so you can confirm with the user or retry with the exact fact text.
    """
    return forget_fact(fact or "", memory_id=memory_id)
