"""A shared, lazily-authenticated Podio client for the running API + the helper to
normalize a full GET /item/{id} response into a crm.items row.

Currently authenticates with the Transactions app token (which reads other apps
cross-app). Swap to the dedicated integration user token (PODIO_USERNAME/PASSWORD)
once present, so write-back and hook creation work too.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.config import get_settings
from app.podio.client import PodioClient

_client: PodioClient | None = None
_lock = asyncio.Lock()


async def get_podio() -> PodioClient:
    global _client
    async with _lock:
        if _client is None:
            s = get_settings()
            c = PodioClient(
                s.podio_client_id, s.podio_client_secret,
                api_base=s.podio_api_base, timeout=60.0,
            )
            # Prefer the integration user (cross-app read+write) when available.
            if s.podio_username and s.podio_password:
                await c.authenticate_password(s.podio_username, s.podio_password)
            else:
                await c.authenticate_app(
                    s.podio_transactions_app_id, s.podio_transactions_app_token
                )
            _client = c
    return _client


async def close_podio() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def fetch_item(item_id: int) -> dict:
    c = await get_podio()
    return await c.get(f"/item/{item_id}")


async def add_comment(item_id: int, text: str) -> dict:
    """Post a comment on a Podio item (robust write-back — no field mapping needed).
    Requires write access (the integration user token); app-auth to one app can't."""
    c = await get_podio()
    return await c.post(f"/comment/item/{item_id}", json={"value": text})


async def set_field(item_id: int, external_id: str, value) -> dict:
    """Update one field's value by external_id (e.g. set the follow-up date)."""
    c = await get_podio()
    return await c.request("PUT", f"/item/{item_id}/value/{external_id}", json=value)


def _dt(s: str | None):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def normalize_full(item: dict) -> dict:
    """Full GET /item/{id} payload -> crm.items row dict."""
    rev = item.get("revision")
    if isinstance(rev, dict):
        rev = rev.get("revision")
    app = item.get("app") or {}
    return {
        "podio_item_id": item["item_id"],
        "app_id": app.get("app_id"),
        "app_item_id": item.get("app_item_id"),
        "title": item.get("title"),
        "status": item.get("status"),
        "fields_json": item.get("fields") or [],
        "link": item.get("link"),
        "podio_created": _dt(item.get("created_on")),
        "podio_updated": _dt(item.get("last_event_on")),
        "revision": rev,
    }
