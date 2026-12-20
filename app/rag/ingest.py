"""Ingestion: split documents, embed chunks, upsert into pgvector."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import delete, func, select

from app.db.models import RagDocument
from app.db.session import session_scope
from app.rag.loaders import SUPPORTED_EXTENSIONS, load_document
from app.rag.store import embed_texts

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150

_SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE,
    chunk_overlap=CHUNK_OVERLAP,
    length_function=len,
    separators=["\n\n", "\n", ". ", " ", ""],
)


@dataclass
class IngestResult:
    source: str
    status: str  # ingested | skipped | error
    chunks: int = 0
    message: str = ""


def _doc_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ingest_text(
    text: str,
    *,
    source: str,
    title: str,
    metadata: dict[str, Any] | None = None,
    force: bool = False,
) -> IngestResult:
    """Chunk, embed and store one document. Deduped by sha256 of full text."""
    text = text.strip()
    if not text:
        return IngestResult(source, "error", 0, "Empty document.")

    doc_hash = _doc_hash(text)

    with session_scope() as session:
        existing = session.scalar(
            select(func.count())
            .select_from(RagDocument)
            .where(RagDocument.doc_hash == doc_hash)
        )
        if existing and not force:
            return IngestResult(
                source,
                "skipped",
                0,
                f"Already ingested ({existing} chunks). Use --force to re-ingest.",
            )
        if existing and force:
            session.execute(delete(RagDocument).where(RagDocument.doc_hash == doc_hash))

    chunks = [c for c in _SPLITTER.split_text(text) if c.strip()]
    if not chunks:
        return IngestResult(source, "error", 0, "Document produced no chunks.")

    try:
        vectors = embed_texts(chunks)
    except Exception as exc:
        return IngestResult(source, "error", 0, f"Embedding failed: {exc}")

    base_meta: dict[str, Any] = {"kind": "document", **(metadata or {})}
    rows = [
        RagDocument(
            source=source,
            title=title,
            content=chunk,
            doc_hash=doc_hash,
            chunk_index=idx,
            doc_metadata={**base_meta, "chunk_index": idx, "chunk_count": len(chunks)},
            embedding=vector,
        )
        for idx, (chunk, vector) in enumerate(zip(chunks, vectors))
    ]

    with session_scope() as session:
        session.add_all(rows)

    return IngestResult(source, "ingested", len(rows), f"{len(rows)} chunks stored.")


def ingest_file(path: Path, force: bool = False) -> IngestResult:
    path = Path(path)
    try:
        doc = load_document(path)
    except Exception as exc:
        return IngestResult(str(path), "error", 0, str(exc))
    return ingest_text(
        doc.text,
        source=doc.source,
        title=doc.title,
        metadata=doc.metadata,
        force=force,
    )


def ingest_path(path: Path, force: bool = False) -> list[IngestResult]:
    """Ingest a single file or every supported file under a directory."""
    path = Path(path)
    if not path.exists():
        return [IngestResult(str(path), "error", 0, "Path does not exist.")]
    if path.is_dir():
        results: list[IngestResult] = []
        for candidate in sorted(path.rglob("*")):
            if candidate.is_file() and candidate.suffix.lower() in SUPPORTED_EXTENSIONS:
                results.append(ingest_file(candidate, force=force))
        if not results:
            return [IngestResult(str(path), "skipped", 0, "No supported files found in directory.")]
        return results
    return [ingest_file(path, force=force)]
