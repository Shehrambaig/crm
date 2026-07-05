"""Discover related Podio app IDs by reading the app-reference ('app' type) fields
on the Transactions app we can already authenticate to. This hands us candidate
app_ids (e.g. Seller Leads) without needing extra credentials yet.

Run:  .venv/bin/python -m scripts.discover_refs
"""
from __future__ import annotations

import asyncio
import sys

from app.config import get_settings
from app.podio.client import PodioClient, PodioError


async def main() -> int:
    s = get_settings()
    target = int(sys.argv[1]) if len(sys.argv) > 1 else s.podio_transactions_app_id
    client = PodioClient(s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base)
    async with client:
        try:
            await client.authenticate_app(
                s.podio_transactions_app_id, s.podio_transactions_app_token
            )
            app = await client.get(f"/app/{target}")
            print(f"References from app {target} '{(app.get('config') or {}).get('name','?')}':")
        except PodioError as e:
            print(f"✗ Podio error {e.status}: {e.body}")
            return 1

        seen: dict[int, str] = {}
        for f in app.get("fields") or []:
            if f.get("type") != "app":
                continue
            settings = (f.get("config") or {}).get("settings") or {}
            referenced = settings.get("referenced_apps") or settings.get("apps") or []
            for ref in referenced:
                # shape varies: {app: {app_id, config:{name}}} or {app_id, ...}
                inner = ref.get("app") if isinstance(ref.get("app"), dict) else ref
                app_id = inner.get("app_id") or ref.get("app_id")
                name = ((inner.get("config") or {}).get("name")) or inner.get("name") or "?"
                if app_id:
                    seen[int(app_id)] = name

        if not seen:
            print("No app-reference targets found (field config may be shaped differently).")
            return 0
        print(f"Discovered {len(seen)} referenced app(s):")
        for app_id, name in sorted(seen.items(), key=lambda kv: kv[1].lower()):
            print(f"    app_id={app_id:<12} name='{name}'")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
