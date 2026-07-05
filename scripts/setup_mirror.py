"""Create + populate the CRM-owned materialized mirrors of public.* on Neon
(crm.communications_mv, crm.inbound_mv, crm.kpis_mv, crm.kpi_goals_mv) and their
indexes. Additive + idempotent — only SELECTs from public.*, only writes crm.*; it
never touches the 360proactive sync's tables.

The app also does this on startup (lifespan), so a restart is enough in normal
operation — this script is for setting it up / re-warming it by hand.

Run:  .venv/bin/python -m scripts.setup_mirror
"""
from __future__ import annotations

import asyncio

from app import mirror
from app.db import connect_one


async def main() -> int:
    conn = await connect_one()
    try:
        await mirror.ensure_mirror(conn)
        print("✓ crm.*_mv matviews + indexes ready")
        errs = await mirror.refresh_mirror(conn)
        for name in mirror.VIEWS:
            n = await conn.fetchval(f"SELECT count(*) FROM {name}")
            print(f"    {name:28s} rows={n}")
        if errs:
            print("⚠ refresh errors:")
            for e in errs:
                print(f"    {e}")
            return 1
        print("✓ all mirrors refreshed")
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
