"""Create the CRM-owned `crm` schema + tables on Neon, then seed crm.items from
whatever 360proactive already synced into public.podio_items (instant history).
Additive + idempotent — does not touch existing tables.

Run:  .venv/bin/python -m scripts.setup_crm_schema
"""
from __future__ import annotations

import asyncio

from app.config import get_settings
from app.crm_store import ensure_schema, materialize, seed_from_podio_items
from app.db import connect_one


async def main() -> int:
    conn = await connect_one()
    try:
        await ensure_schema(conn)
        print("✓ crm schema + crm.items + crm.webhook_events ready")
        seeded = await seed_from_podio_items(conn)
        # one-time: compute slim/follow_up for Seller Leads rows that predate the columns
        mres = await materialize(conn, get_settings().app_seller_leads)
        print(f"✓ materialized slim/follow_up for Seller Leads ({mres})")
        total = await conn.fetchval("SELECT count(*) FROM crm.items")
        per_app = await conn.fetch(
            "SELECT app_id, count(*) n FROM crm.items GROUP BY app_id ORDER BY n DESC LIMIT 12"
        )
        print(f"✓ seeded {seeded} new rows from public.podio_items; crm.items total={total}")
        for r in per_app:
            print(f"    app_id={r['app_id']:<12} rows={r['n']}")
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
