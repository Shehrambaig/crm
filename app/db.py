"""Async connection pool to the Neon read-model (the `neon` env var = production).

The existing 360proactive sync owns WRITING to these tables; the CRM only reads
them (and will write back to Podio via the API, not by mutating the sync's tables).
We use asyncpg directly for fast reads; statement_cache_size=0 + ssl are required
behind Neon's PgBouncer -pooler.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit, urlunsplit

import asyncpg

from app.config import get_settings

_pool: asyncpg.Pool | None = None


def _dsn(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit(("postgresql", p.netloc, p.path, "", ""))  # drop libpq-only query


async def _init_conn(conn: asyncpg.Connection) -> None:
    # decode jsonb/json straight into Python objects (so fields_json is a list/dict)
    for typ in ("jsonb", "json"):
        await conn.set_type_codec(
            typ, encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )


async def init_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        s = get_settings()
        if not s.neon:
            raise RuntimeError("`neon` (Neon DATABASE URL) not set in .env")
        _pool = await asyncpg.create_pool(
            _dsn(s.neon),
            ssl="require",
            statement_cache_size=0,
            min_size=1,
            max_size=8,
            # A query on a NAT-dropped socket (laptop sleep, Neon idle-kill) otherwise
            # hangs forever, pinning its pool slot until all 8 wedge and every
            # endpoint stalls. Timeout → error → asyncpg discards the zombie conn.
            command_timeout=60,
            max_inactive_connection_lifetime=180,
            init=_init_conn,
        )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("pool not initialised; call init_pool() on startup")
    return _pool


async def connect_one() -> asyncpg.Connection:
    """A single Neon connection with the jsonb codec set (for scripts)."""
    s = get_settings()
    conn = await asyncpg.connect(_dsn(s.neon), ssl="require", statement_cache_size=0)
    await _init_conn(conn)
    return conn
