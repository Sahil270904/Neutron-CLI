"""Document loaders for .txt / .md / .markdown / .pdf files."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUPPORTED_EXTENSIONS = {".txt", ".md", ".markdown", ".pdf"}


@dataclass
class LoadedDocument:
    source: str
    title: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


def _load_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages: list[str] = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:  # a single bad page should not kill the document
            text = ""
        if text.strip():
            pages.append(text.strip())
    return "\n\n".join(pages)


def load_document(path: Path) -> LoadedDocument:
    """Load one document into plain text. Raises ValueError on unsupported/empty input."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"Unsupported file type '{ext}'. Supported: {supported}")

    title = path.stem

    if ext == ".pdf":
        text = _load_pdf(path).strip()
        if not text:
            raise ValueError("PDF contains no extractable text (scanned image?).")
    else:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            raise ValueError("File is empty.")
        if ext in (".md", ".markdown"):
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    heading = stripped.lstrip("#").strip()
                    if heading:
                        title = heading
                    break

    return LoadedDocument(
        source=str(path),
        title=title,
        text=text,
        metadata={"filename": path.name, "extension": ext},
    )
