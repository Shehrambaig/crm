#!/usr/bin/env python3
"""Add an email to the inbound simul-ring roster (crm.agent_phone_prefs).

Usage (from the repo root, where .env lives):
    python scripts/add_ring_user.py info@360homeoffers.com

Idempotent upsert against the app's own database (the `neon` env var, via
app.db.connect_one — NOT DATABASE_URL, which is the legacy/local var). People
added here ring on inbound calls even if they have no Podio Team Members item
(twilio_routes.hooks_inbound unions this table with crm.team_members).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402


async def main() -> None:
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        sys.exit("usage: add_ring_user.py <email>")
    email = sys.argv[1].strip().lower()
    conn = await db.connect_one()
    try:
        await conn.execute(
            """
            INSERT INTO crm.agent_phone_prefs(email, inbound_ring)
            VALUES ($1, true)
            ON CONFLICT (email) DO UPDATE SET inbound_ring = true, updated_at = now()
            """,
            email,
        )
        rows = await conn.fetch(
            "SELECT email FROM crm.agent_phone_prefs WHERE inbound_ring ORDER BY email"
        )
        print(f"{email} rings on inbound. prefs roster:", [r["email"] for r in rows])
    finally:
        await conn.close()


asyncio.run(main())
