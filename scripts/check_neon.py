"""Verify connectivity to the Neon read-model DB.

Tries both env vars present in .env (DATABASE_URL and neon), prints REDACTED
connection info (scheme/host/db only, never credentials), and connects with
asyncpg forcing TLS + statement_cache_size=0 (required behind Neon's PgBouncer
-pooler in transaction mode). asyncpg doesn't accept libpq-only query params
(sslmode/channel_binding), so we pass ssl explicitly and drop the query string,
using urllib's parser (handles %-encoded passwords correctly).

Run:  .venv/bin/python -m scripts.check_neon
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit, urlunsplit

import asyncpg

from app.config import get_settings


def _redact(url: str) -> str:
    p = urlsplit(url)
    host = p.hostname or "(none)"
    return f"{p.scheme}://***@{host}:{p.port or '-'}{p.path}"


def _dsn(url: str) -> str:
    p = urlsplit(url)
    scheme = "postgresql" if p.scheme.startswith("postgres") else p.scheme
    # keep userinfo+host+path, drop the query (sslmode/channel_binding)
    return urlunsplit((scheme, p.netloc, p.path, "", ""))


async def _try(label: str, url: str) -> bool:
    print(f"  {label}: {_redact(url)}")
    try:
        conn = await asyncpg.connect(_dsn(url), ssl="require", statement_cache_size=0)
        db = await conn.fetchval("SELECT current_database()")
        ver = (await conn.fetchval("SELECT version()")).split(",")[0]
        await conn.close()
        print(f"    ✓ connected  db='{db}'  {ver}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"    ✗ {type(e).__name__}: {str(e)[:120]}")
        return False


async def main() -> int:
    s = get_settings()
    candidates = [("DATABASE_URL", s.database_url), ("neon", s.neon)]
    candidates = [(k, v) for k, v in candidates if v]
    if not candidates:
        print("✗ no DATABASE_URL / neon in .env")
        return 2
    for k, v in candidates:
        if await _try(k, v):
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
