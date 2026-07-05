"""Live smoke test: prove the Podio client authenticates and reads against the
real account, using the one app we already hold app-auth creds for (Transactions).

Run:  .venv/bin/python -m scripts.smoke_podio
Prints only non-secret data (app name, field schema, rate-limit headers).
"""
from __future__ import annotations

import asyncio
import sys

from app.config import get_settings
from app.podio.client import PodioClient, PodioError


async def main() -> int:
    s = get_settings()
    if not (s.podio_transactions_app_id and s.podio_transactions_app_token):
        print("✗ App_ID / Token_for_Transactions not set in .env")
        return 2

    client = PodioClient(s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base)
    async with client:
        try:
            await client.authenticate_app(
                s.podio_transactions_app_id, s.podio_transactions_app_token
            )
            print("✓ authenticated (app flow) against the Transactions app")

            app = await client.get(f"/app/{s.podio_transactions_app_id}")
            name = (app.get("config") or {}).get("name", "?")
            fields = app.get("fields") or []
            print(f"✓ GET /app/{s.podio_transactions_app_id} -> '{name}' with {len(fields)} fields")
            for f in fields[:40]:
                cfg = f.get("config") or {}
                print(f"    - {cfg.get('label','?'):<32} type={f.get('type'):<12} external_id={f.get('external_id')}")

            # A cheap item count via filter (this hits the 250/hr 'rate-limited' bucket).
            res = await client.post(
                f"/item/app/{s.podio_transactions_app_id}/filter/",
                json={"limit": 1, "offset": 0},
            )
            print(f"✓ filter items -> total={res.get('total')} filtered={res.get('filtered')}")

            print(
                f"✓ rate headers: limit={client.rate.limit} remaining={client.rate.remaining}"
            )
            return 0
        except PodioError as e:
            print(f"✗ Podio error {e.status}: {e.body}")
            return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
