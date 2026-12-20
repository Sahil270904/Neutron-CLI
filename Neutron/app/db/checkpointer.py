"""LangGraph Postgres checkpointer (persistent thread memory).

Uses langgraph-checkpoint-postgres (psycopg3) against the same database as
the rest of Neutron. `setup()` is idempotent and creates the checkpoint
tables on first run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver

from app.config import get_settings


@contextmanager
def open_checkpointer() -> Iterator[PostgresSaver]:
    """Open a PostgresSaver bound to a single connection, run migrations, yield it."""
    settings = get_settings()
    with PostgresSaver.from_conn_string(settings.psycopg_dsn) as saver:
        saver.setup()
        yield saver
