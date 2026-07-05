"""Probe whether the Transactions app-auth token can read other apps cross-app.
App authentication is documented as single-app-scoped, but reference resolution
sometimes permits GET /app/{id}. This tells us if we can map schemas now or need
a user/app token per app.

Run:  .venv/bin/python -m scripts.probe_apps
"""
from __future__ import annotations

import asyncio

from app.config import get_settings
from app.podio.client import PodioClient, PodioError

CANDIDATES = {
    26741112: "Seller Leads (a)",
    26741030: "Seller Leads (b)",
    30015089: "Seller Leads (c)",
    28143479: "Buyers",
    27791369: "Dispositions",
    26744444: "Task Lists",
}


async def main() -> int:
    s = get_settings()
    client = PodioClient(s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base)
    async with client:
        await client.authenticate_app(
            s.podio_transactions_app_id, s.podio_transactions_app_token
        )
        for app_id, label in CANDIDATES.items():
            try:
                app = await client.get(f"/app/{app_id}")
                name = (app.get("config") or {}).get("name", "?")
                nfields = len(app.get("fields") or [])
                try:
                    cnt = await client.post(
                        f"/item/app/{app_id}/filter/", json={"limit": 1}
                    )
                    total = cnt.get("total")
                except PodioError as e:
                    total = f"filter✗({e.status})"
                print(f"✓ {label:<18} app_id={app_id} name='{name}' fields={nfields} items={total}")
            except PodioError as e:
                print(f"✗ {label:<18} app_id={app_id} -> {e.status} {str(e.body)[:80]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
