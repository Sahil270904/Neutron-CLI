"""Create the pgvector extension and all application tables.

Run with:  python -m app.db.init_db
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from app.db import models  # noqa: F401  (register models on Base.metadata)
from app.db.models import Base
from app.db.session import engine

logger = logging.getLogger(__name__)


def init_database() -> None:
    """Enable pgvector, then create tables if they do not exist."""
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    logger.info("Database schema is ready.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    init_database()
    print("Database initialized (extension + tables).")
