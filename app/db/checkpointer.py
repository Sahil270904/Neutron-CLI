"""LangGraph Postgres checkpointer (persistent thread memory).

Uses langgraph-checkpoint-postgres (psycopg3) against the same database as
the rest of Neutron. Connections come from a psycopg pool with checkout
health checks, so idle connections dropped by the server (e.g. Neon
scale-to-zero) are transparently replaced instead of failing a turn.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings


@contextmanager
def open_checkpointer() -> Iterator[PostgresSaver]:
    """Open a pooled PostgresSaver, run migrations, yield it."""
    pool = ConnectionPool(
        conninfo=get_settings().psycopg_dsn,
        min_size=1,
        max_size=4,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        check=ConnectionPool.check_connection,
        max_idle=240.0,
    )
    pool.open(wait=True)
    try:
        saver = PostgresSaver(pool)
        saver.setup()
        yield saver
    finally:
        pool.close()
