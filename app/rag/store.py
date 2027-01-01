"""pgvector storage helpers: embedding, similarity search, long-term memory."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import select

from app.agent.llm import get_embeddings
from app.config import get_settings
from app.db.models import RagDocument
from app.db.session import session_scope

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "the", "a", "an", "my", "me", "i", "user", "users", "is", "are", "was", "were", "be",
    "to", "of", "and", "or", "that", "this", "it", "about", "for", "on", "in", "with", "as",
    "his", "her", "their", "he", "she", "they", "you", "your", "am", "do", "does", "did",
    "can", "could", "would", "should", "will", "just", "now", "from", "by", "at",
    "delete", "remove", "forget", "erase", "drop", "saved", "save", "memory", "memories",
    "fact", "facts", "remember", "remembered", "please",
}


def _tokens(text: str) -> list[str]:
    return [t for t in _WORD_RE.findall(text.lower()) if len(t) >= 2 and t not in _STOPWORDS]


def _token_matches(query_token: str, memory_token: str) -> bool:
    if query_token == memory_token:
        return True
    # Prefix match so 'preference' matches 'prefers' / 'preferred'
    return len(query_token) >= 4 and len(memory_token) >= 4 and query_token[:4] == memory_token[:4]


def _memory_hash(fact: str) -> str:
    return hashlib.sha256(f"memory::{fact.lower()}".encode("utf-8")).hexdigest()


def _memory_brief(memory: RagDocument, score: float | None = None) -> dict[str, Any]:
    brief: dict[str, Any] = {"id": memory.id, "fact": memory.content, "category": memory.title}
    if score is not None:
        brief["score"] = score
    return brief


def _check_dim(vector: list[float]) -> list[float]:
    expected = get_settings().embedding_dim
    if len(vector) != expected:
        raise RuntimeError(
            f"Embedding dimension mismatch: model returned {len(vector)} values but "
            f"EMBEDDING_DIM={expected} (rag_documents column is vector({expected})). "
            "Align EMBEDDING_DIM/EMBEDDING_MODEL with your provider, or drop and re-create "
            "rag_documents if you switched embedding models."
        )
    return [float(x) for x in vector]


def embed_query(text: str) -> list[float]:
    return _check_dim(get_embeddings().embed_query(text))


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    return [_check_dim(v) for v in get_embeddings().embed_documents(texts)]


def search_knowledge(query: str, top_k: int | None = None) -> list[dict[str, Any]]:
    """Cosine-similarity search over the unified knowledge base (docs + memories)."""
    k = top_k or get_settings().rag_top_k
    distance = RagDocument.embedding.cosine_distance(embed_query(query))
    stmt = select(RagDocument, distance.label("distance")).order_by(distance).limit(k)
    with session_scope() as session:
        rows = session.execute(stmt).all()
    return [
        {
            "content": doc.content,
            "source": doc.source,
            "title": doc.title,
            "kind": (doc.doc_metadata or {}).get("kind", "document"),
            "score": round(1.0 - float(dist), 4),
        }
        for doc, dist in rows
    ]


def search_memory(query: str, top_k: int = 5) -> str:
    """Semantic search over saved memories only (source='memory'). Returns JSON.

    Each match includes its `id` so the agent can call update_memory or delete_memory
    on the exact row instead of creating duplicates.
    """
    query = query.strip()
    if not query:
        return json.dumps({"memories": [], "message": "Empty query; nothing searched."})

    distance = RagDocument.embedding.cosine_distance(embed_query(query))
    stmt = (
        select(RagDocument, distance.label("distance"))
        .where(RagDocument.source == "memory")
        .order_by(distance)
        .limit(top_k)
    )
    with session_scope() as session:
        rows = session.execute(stmt).all()

    if not rows:
        return json.dumps(
            {
                "query": query,
                "memories": [],
                "message": "No saved memories exist yet. Call save_memory to store this fact.",
            }
        )

    memories = [_memory_brief(doc, round(1.0 - float(dist), 4)) for doc, dist in rows]
    return json.dumps(
        {
            "query": query,
            "memories": memories,
            "message": (
                "Review these saved memories for anything related to or conflicting with the "
                "user's request. To change one, call update_memory(memory_id, new_content) "
                "with its id; only call save_memory if none is relevant."
            ),
        }
    )


def remember_fact(fact: str, category: str = "general") -> str:
    """Store a durable fact/preference in long-term memory (deduped). Returns JSON."""
    fact = fact.strip()
    if len(fact) < 3:
        return json.dumps({"saved": False, "message": "Fact is too short to store."})
    category = category or "general"
    doc_hash = _memory_hash(fact)
    with session_scope() as session:
        exists = session.scalar(
            select(RagDocument.id).where(RagDocument.doc_hash == doc_hash).limit(1)
        )
        if exists is not None:
            return json.dumps({"saved": False, "message": "Already remembered; no duplicate stored."})
        session.add(
            RagDocument(
                source="memory",
                title=category,
                content=fact,
                doc_hash=doc_hash,
                chunk_index=0,
                doc_metadata={"kind": "memory", "category": category},
                embedding=embed_query(fact),
            )
        )
    return json.dumps({"saved": True, "category": category, "fact": fact})


def update_fact(memory_id: int, new_content: str, category: str | None = None) -> str:
    """Overwrite an existing saved memory (by id) with new content. Returns JSON.

    Re-embeds and re-hashes the fact so search/dedupe stay consistent. The previous
    text is returned so the agent can confirm the exact change to the user.
    Uploaded documents (source != 'memory') can never be updated this way.
    """
    new_content = new_content.strip()
    if len(new_content) < 3:
        return json.dumps({"updated": False, "message": "New content is too short to store."})

    new_hash = _memory_hash(new_content)
    new_category = (category or "").strip() or None

    with session_scope() as session:
        target = session.scalar(select(RagDocument).where(RagDocument.id == memory_id))
        if target is None or target.source != "memory":
            return json.dumps(
                {
                    "updated": False,
                    "message": (
                        f"No saved memory with id {memory_id}. Call search_memory first to "
                        "find the correct memory_id."
                    ),
                }
            )

        duplicate_id = session.scalar(
            select(RagDocument.id)
            .where(
                RagDocument.doc_hash == new_hash,
                RagDocument.source == "memory",
                RagDocument.id != target.id,
            )
            .limit(1)
        )
        if duplicate_id is not None:
            return json.dumps(
                {
                    "updated": False,
                    "duplicate_of": duplicate_id,
                    "message": (
                        f"Memory {duplicate_id} already contains this exact fact; nothing was "
                        "changed. Delete the duplicate if it should be removed."
                    ),
                }
            )

        previous_fact = target.content
        final_category = new_category or target.title or "general"

        target.content = new_content
        target.title = final_category
        target.doc_hash = new_hash
        target.doc_metadata = {"kind": "memory", "category": final_category}
        target.embedding = embed_query(new_content)
        updated_id = target.id

    return json.dumps(
        {
            "updated": True,
            "id": updated_id,
            "previous_fact": previous_fact,
            "fact": new_content,
            "category": final_category,
            "message": f"Updated memory {updated_id} from '{previous_fact}' to '{new_content}'.",
        }
    )


def forget_fact(query: str = "", memory_id: int | None = None) -> str:
    """Delete a remembered fact (source='memory') by id or matching text. Returns JSON.

    Uploaded documents (source != 'memory') are never touched. When `memory_id` is given,
    that exact remembered fact is deleted. Otherwise text matching is used:
      1. exact text match
      2. every significant query word must match a word in the fact (prefix-aware)
    If several memories match, nothing is deleted and the candidates are returned.
    """
    query = (query or "").strip()

    if memory_id is not None:
        with session_scope() as session:
            target = session.scalar(select(RagDocument).where(RagDocument.id == memory_id))
            if target is None or target.source != "memory":
                return json.dumps(
                    {
                        "deleted": [],
                        "message": (
                            f"No saved memory with id {memory_id}. Call search_memory first to "
                            "find the correct memory_id."
                        ),
                    }
                )
            deleted = _memory_brief(target)
            session.delete(target)
        return json.dumps(
            {"deleted": [deleted], "count": 1, "message": f"Deleted memory: {deleted['fact']}"}
        )

    if not query:
        return json.dumps({"deleted": [], "message": "Empty query; nothing was deleted."})

    q_tokens = _tokens(query)
    with session_scope() as session:
        memories = session.scalars(select(RagDocument).where(RagDocument.source == "memory")).all()

        exact = [m for m in memories if m.content.strip().lower() == query.lower()]
        if exact:
            candidates = exact
        elif q_tokens:
            candidates = [
                m
                for m in memories
                if all(
                    any(_token_matches(qt, mt) for mt in _tokens(f"{m.title} {m.content}"))
                    for qt in q_tokens
                )
            ]
        else:
            candidates = []

        if not candidates:
            return json.dumps(
                {
                    "deleted": [],
                    "message": f"No saved memory matched '{query}'. Nothing was deleted.",
                    "saved_facts": [_memory_brief(m) for m in memories],
                }
            )

        if len(candidates) > 1:
            return json.dumps(
                {
                    "deleted": [],
                    "ambiguous": True,
                    "candidates": [_memory_brief(m) for m in candidates],
                    "message": (
                        "Multiple saved memories matched; nothing was deleted. If one is clearly "
                        "the outdated or duplicate fact, call delete_memory again with that exact "
                        "fact text; otherwise ask the user which one to delete."
                    ),
                }
            )

        target = candidates[0]
        deleted = _memory_brief(target)
        session.delete(target)

    return json.dumps(
        {"deleted": [deleted], "count": 1, "message": f"Deleted memory: {deleted['fact']}"}
    )
