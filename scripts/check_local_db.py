"""Introspect the local 'proactive360' Postgres (DATABASE_URL) — table NAMES and
row counts only, no row data — to see whether prior CRM work/data already exists
that the read-model should account for.

Run:  .venv/bin/python -m scripts.check_local_db
"""
from __future__ import annotations

import asyncio
import sys
from urllib.parse import urlsplit, urlunsplit

import asyncpg

from app.config import get_settings


def _dsn(url: str) -> str:
    p = urlsplit(url)
    scheme = "postgresql" if p.scheme.startswith("postgres") else p.scheme
    return urlunsplit((scheme, p.netloc, p.path, "", ""))


async def main() -> int:
    s = get_settings()
    target = sys.argv[1] if len(sys.argv) > 1 else "local"
    url = s.neon if target == "neon" else s.database_url
    needs_ssl = target == "neon"
    if not url:
        print(f"✗ {target} URL not set")
        return 2
    try:
        kw = {"ssl": "require", "statement_cache_size": 0} if needs_ssl else {}
        conn = await asyncpg.connect(_dsn(url), **kw)
    except Exception as e:  # noqa: BLE001
        print(f"✗ could not connect to {target} DB: {type(e).__name__}: {str(e)[:120]}")
        return 1
    rows = await conn.fetch(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
        ORDER BY table_name
        """
    )
    print(f"local DB '{(await conn.fetchval('SELECT current_database()'))}' — {len(rows)} public tables:")
    for r in rows:
        t = r["table_name"]
        try:
            n = await conn.fetchval(f'SELECT count(*) FROM "{t}"')
        except Exception:  # noqa: BLE001
            n = "?"
        print(f"    {t:<40} rows={n}")
    await conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
