"""pgvector storage helpers: embedding, similarity search, long-term memory."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select

from app.agent.llm import get_embeddings
from app.config import get_settings
from app.db.models import RagDocument
from app.db.session import session_scope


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
