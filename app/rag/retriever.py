"""RAG retriever exposed to the agent as a LangChain tool."""

from __future__ import annotations

import json

from langchain_core.tools import tool

from app.rag.store import search_knowledge
from app.tools.schemas import RagSearchArgs


@tool(args_schema=RagSearchArgs)
def rag_search(query: str, top_k: int | None = None) -> str:
    """Search the user's personal knowledge base (notes, documents, PDFs and remembered facts).

    Use this before answering any question about the user's projects, plans, preferences,
    people, or past notes, and to pull relevant context before drafting emails.
    Returns the most relevant passages with their source titles and similarity scores.
    """
    results = search_knowledge(query, top_k=top_k)
    if not results:
        return json.dumps(
            {"query": query, "results": [], "message": "Nothing relevant found in the knowledge base."}
        )
    return json.dumps({"query": query, "results": results}, default=str)
