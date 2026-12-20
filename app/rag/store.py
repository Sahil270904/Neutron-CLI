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


def remember_fact(fact: str, category: str = "general") -> str:
    """Store a durable fact/preference in long-term memory (deduped). Returns JSON."""
    fact = fact.strip()
    if len(fact) < 3:
        return json.dumps({"saved": False, "message": "Fact is too short to store."})
    category = category or "general"
    doc_hash = hashlib.sha256(f"memory::{fact.lower()}".encode("utf-8")).hexdigest()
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


def forget_fact(query: str) -> str:
    """Delete a remembered fact (source='memory') matching the query text. Returns JSON.

    Uploaded documents (source != 'memory') are never touched. Matching order:
      1. exact text match
      2. every significant query word must match a word in the fact (prefix-aware)
    If several memories match, nothing is deleted and the candidates are returned.
    """
    query = query.strip()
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
                    "saved_facts": [{"id": m.id, "fact": m.content, "category": m.title} for m in memories],
                }
            )

        if len(candidates) > 1:
            return json.dumps(
                {
                    "deleted": [],
                    "ambiguous": True,
                    "candidates": [
                        {"id": m.id, "fact": m.content, "category": m.title} for m in candidates
                    ],
                    "message": (
                        "Multiple saved memories matched; nothing was deleted. If one is clearly "
                        "the outdated or duplicate fact, call delete_memory again with that exact "
                        "fact text; otherwise ask the user which one to delete."
                    ),
                }
            )

        target = candidates[0]
        deleted = {"id": target.id, "fact": target.content, "category": target.title}
        session.delete(target)

    return json.dumps(
        {"deleted": [deleted], "count": 1, "message": f"Deleted memory: {deleted['fact']}"}
    )
