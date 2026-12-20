"""Ingest documents (.txt, .md, .pdf) into Neutron's pgvector knowledge base.

Usage:
    python scripts/ingest.py data/inbox
    python scripts/ingest.py notes.md report.pdf --force
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.init_db import init_database  # noqa: E402
from app.rag.ingest import ingest_path  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest documents into Neutron's RAG knowledge base")
    parser.add_argument("paths", nargs="+", help="Files and/or directories to ingest")
    parser.add_argument("--force", action="store_true", help="Re-ingest files already in the KB")
    args = parser.parse_args()

    init_database()

    exit_code = 0
    for raw_path in args.paths:
        for result in ingest_path(Path(raw_path), force=args.force):
            print(f"[{result.status}] {result.source} — {result.chunks} chunks — {result.message}")
            if result.status == "error":
                exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
