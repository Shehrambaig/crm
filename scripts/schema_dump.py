"""Dump the live field schemas of the M1 source apps to schemas/*.json and print a
compact, M1-relevant summary (fields whose label/external_id look useful for the
agenda / dialer / disposition loop). Lets us design a curated read-model instead of
mirroring all 500+ fields.

Run:  .venv/bin/python -m scripts.schema_dump
"""
from __future__ import annotations

import asyncio
import json
import os

from app.config import get_settings
from app.podio.client import PodioClient, PodioError

TARGETS = {
    "seller_leads": ("app_seller_leads",),
    "communications": ("app_communications",),
    "buyers": ("app_buyers",),
    "dispositions": ("app_dispositions",),
}

# Keywords that flag fields likely needed by the M1 agent loop.
KEYWORDS = (
    "phone", "mobile", "cell", "call", "sms", "status", "stage", "pipeline",
    "owner", "seller", "agent", "assigned", "rep", "acq", "follow", "next",
    "disposition", "dispo", "name", "address", "city", "state", "zip", "email",
    "priority", "score", "date", "appointment", "appt", "checklist", "lead",
    "campaign", "source", "outcome", "result", "note",
)


def relevant(field: dict) -> bool:
    cfg = field.get("config") or {}
    hay = f"{cfg.get('label','')} {field.get('external_id','')}".lower()
    return any(k in hay for k in KEYWORDS)


async def main() -> int:
    s = get_settings()
    os.makedirs("schemas", exist_ok=True)
    client = PodioClient(s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base)
    async with client:
        await client.authenticate_app(
            s.podio_transactions_app_id, s.podio_transactions_app_token
        )
        for name, (attr,) in TARGETS.items():
            app_id = getattr(s, attr)
            try:
                app = await client.get(f"/app/{app_id}")
            except PodioError as e:
                print(f"✗ {name} (app {app_id}): {e.status} {str(e.body)[:80]}")
                continue
            fields = app.get("fields") or []
            with open(f"schemas/{name}.json", "w") as fh:
                json.dump(app, fh, indent=2)
            rel = [f for f in fields if relevant(f) and f.get("type") != "calculation"]
            print(f"\n=== {name}  app_id={app_id}  '{(app.get('config') or {}).get('name')}'  "
                  f"({len(fields)} fields, {len(rel)} M1-relevant) ===")
            for f in rel[:55]:
                cfg = f.get("config") or {}
                print(f"  {cfg.get('label','?')[:38]:<38} {f.get('type'):<11} {f.get('external_id')}")
    print("\nFull schemas written to schemas/*.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
