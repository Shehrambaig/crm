"""List the Podio apps the 360proactive sync registers (podio_apps table on Neon)
so we know which app_id holds the ACTIVE working leads the agents dial.

Run:  .venv/bin/python -m scripts.podio_apps
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit, urlunsplit

import asyncpg

from app.config import get_settings


def _dsn(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit(("postgresql", p.netloc, p.path, "", ""))


async def main() -> int:
    s = get_settings()
    conn = await asyncpg.connect(_dsn(s.neon), ssl="require", statement_cache_size=0)
    cols = {r["column_name"] for r in await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name='podio_apps'"
    )}
    sel = [c for c in ("app_id", "app_slug", "app_name", "team", "last_synced_at") if c in cols]
    rows = await conn.fetch(f"SELECT {', '.join(sel)} FROM podio_apps ORDER BY app_id")
    counts = {r["app_id"]: r["n"] for r in await conn.fetch(
        "SELECT app_id, count(*) n FROM podio_items GROUP BY app_id"
    )}
    print(f"{'app_id':<12}{'slug':<22}{'name':<26}{'team':<8}synced_items")
    for r in rows:
        print(f"{r['app_id']:<12}{str(r.get('app_slug','')):<22}"
              f"{str(r.get('app_name',''))[:25]:<26}{str(r.get('team','')):<8}"
              f"{counts.get(r['app_id'], 0)}")
    await conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
