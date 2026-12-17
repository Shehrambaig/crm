"""One-shot: give Shehram a full CRM identity so admin/Slack/number/pass-off testing works.

  1. employees.email -> shehram@360homeoffers.com on the existing "Shehram Baig" row
     (email was NULL, so login could never map to an admin-checkable identity).
  2. crm.team_members row (synthetic item_id 9999999900, department Development) so the
     pass-off department roster + chat/presence can see him. The Podio team sync is a
     pure upsert keyed on item_id — it never deletes, so this row survives syncs.

Idempotent; run from the repo root:  .venv/bin/python scripts/grant_user_access.py
(The CRM_ADMIN_EMAILS env change on the box is separate — deploy_box.sh enforces it.)
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncpg
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

EMPLOYEE_ID = "6ee5d8d1-0631-4cf4-bdbe-7bd0e3c666b2"  # employees row: Shehram Baig (team dev)
EMAIL = "shehram@360homeoffers.com"
TEAM_ITEM_ID = 9999999900  # synthetic, same >=9999999000 convention as the test leads


async def main() -> None:
    conn = await asyncpg.connect(os.environ["neon"])
    try:
        res = await conn.execute(
            "UPDATE employees SET email=$1 WHERE id=$2 AND (email IS NULL OR email='')",
            EMAIL, EMPLOYEE_ID,
        )
        print(f"employees email: {res} (0 updated = already set)")
        await conn.execute(
            """
            INSERT INTO crm.team_members (item_id, name, email, department, employment, fields_json, synced_at)
            VALUES ($1, 'Shehram Baig', $2, 'Development', 'Full-Time', '[]'::jsonb, now())
            ON CONFLICT (item_id) DO UPDATE
                SET email = EXCLUDED.email, department = EXCLUDED.department, synced_at = now()
            """,
            TEAM_ITEM_ID, EMAIL,
        )
        emp = await conn.fetchrow("SELECT name, email, team, role FROM employees WHERE id=$1", EMPLOYEE_ID)
        tm = await conn.fetchrow(
            "SELECT item_id, name, email, department FROM crm.team_members WHERE item_id=$1", TEAM_ITEM_ID
        )
        print("employees   :", dict(emp))
        print("team_members:", dict(tm))
        print("OK — log in as", EMAIL, "(admin flag needs CRM_ADMIN_EMAILS on the box + restart => deploy)")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
