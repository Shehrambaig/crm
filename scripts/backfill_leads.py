"""Backfill (option B): pull a Podio app's items straight into the CRM-owned
crm.items table, paginating the Filter endpoint (max 500/page, the 250/hr 'slow'
bucket). Default app = Seller Leads. Uses the Transactions app-auth token, which
reads other apps cross-app.

Run:  .venv/bin/python -m scripts.backfill_leads [app_id] [max_pages]
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone

from app.config import get_settings
from app.crm_store import upsert_items
from app.db import connect_one
from app.podio.client import PodioClient, PodioError

PAGE = 200  # Seller Leads has 507 fields/item; 500/page exceeds Podio's 30s response


def _dt(s: str | None):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _normalize(item: dict, app_id: int) -> dict:
    rev = item.get("current_revision")
    if isinstance(rev, dict):  # filter returns an object, not a scalar
        rev = rev.get("revision")
    return {
        "podio_item_id": item["item_id"],
        "app_id": app_id,
        "app_item_id": item.get("app_item_id"),
        "title": item.get("title"),
        "status": item.get("status"),
        "fields_json": item.get("fields") or [],
        "link": item.get("link"),
        "podio_created": _dt(item.get("created_on")),
        "podio_updated": _dt(item.get("last_event_on")),
        "revision": rev,
    }


async def main() -> int:
    s = get_settings()
    app_id = int(sys.argv[1]) if len(sys.argv) > 1 else s.app_seller_leads
    max_pages = int(sys.argv[2]) if len(sys.argv) > 2 else 40
    start_offset = int(sys.argv[3]) if len(sys.argv) > 3 else 0  # resume point

    client = PodioClient(
        s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base, timeout=120.0
    )
    conn = await connect_one()
    total_upserted = 0
    try:
        await client.authenticate_app(
            s.podio_transactions_app_id, s.podio_transactions_app_token
        )
        offset = start_offset
        for page in range(max_pages):
            try:
                res = await client.post(
                    f"/item/app/{app_id}/filter/",
                    json={"limit": PAGE, "offset": offset,
                          "sort_by": "last_edit_on", "sort_desc": True},
                )
            except PodioError as e:
                print(f"✗ filter failed at offset {offset}: {e.status} {str(e.body)[:100]}")
                break
            items = res.get("items") or []
            total = res.get("total")
            if not items:
                break
            batch = [_normalize(it, app_id) for it in items]
            n = await upsert_items(conn, batch)
            total_upserted += n
            offset += len(items)
            print(f"  page {page+1}: +{n}  (offset {offset}/{total})  "
                  f"rate_remaining={client.rate.remaining}")
            if total is not None and offset >= total:
                break
            await asyncio.sleep(0.3)  # be gentle on the 250/hr bucket

        in_db = await conn.fetchval(
            "SELECT count(*) FROM crm.items WHERE app_id=$1", app_id
        )
        print(f"✓ done: upserted {total_upserted}; crm.items now has {in_db} rows for app {app_id}")
        return 0
    finally:
        await client.aclose()
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
