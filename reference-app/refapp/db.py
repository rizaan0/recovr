"""Short Postgres calls used by beta and gamma.

The connection is closed before the function returns so a later in-process
delay cannot pin a shared database session.
"""

from __future__ import annotations

import os

import psycopg
from opentelemetry import trace

DATABASE_URL = os.environ.get("DATABASE_URL", "")


def query_fault_delay_ms() -> int:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    tracer = trace.get_tracer("refapp")
    with tracer.start_as_current_span(
        "postgresql.query",
        kind=trace.SpanKind.CLIENT,
    ) as span:
        span.set_attribute("db.system", "postgresql")
        span.set_attribute("peer.service", "refdb")
        with psycopg.connect(
            DATABASE_URL,
            connect_timeout=2,
            options="-c statement_timeout=5000",
        ) as conn:
            row = conn.execute("SELECT query_delay_ms FROM ref_fault WHERE id = 1").fetchone()
            delay_ms = int(row[0]) if row else 0
            span.set_attribute("ref.db_delay_ms", delay_ms)
            if delay_ms > 0:
                conn.execute("SELECT pg_sleep(%s)", (delay_ms / 1000.0,))
        return delay_ms
