"""Pull the Team Members Podio app (27996137) and save it two ways:

  1. raw mirror   -> crm.items          (same shape as every other synced app)
  2. clean roster -> crm.team_members   (item_id, name, department/"team",
                                          podio_user_id, employment, ...)

Why both: Seller Leads' `acquisition-manager-2` is an app-reference whose value
is a Team Members **item_id**. So crm.team_members.item_id (grouped by
`department`) is the key for pulling Seller Leads *per acquisition team*
server-side:  filter {"acquisition-manager-2": [<acq member item_ids>]}.

Uses the Transactions app-auth token (reads other apps cross-app), the same
pattern as scripts/backfill_leads.py.

Run:  .venv/bin/python -m scripts.pull_team_members
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone

from app.config import get_settings
from app.crm_store import ensure_schema, upsert_items, upsert_team_members
from app.db import connect_one
from app.podio.client import PodioClient, PodioError

TEAM_MEMBERS_APP_ID = 27996137
PAGE = 100  # only ~20 members; one page in practice


def _dt(s: str | None):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _by_ext(item: dict) -> dict:
    return {f.get("external_id"): f for f in (item.get("fields") or [])}


def _v0(field: dict | None) -> dict:
    vals = (field or {}).get("values") or []
    return vals[0] if vals else {}


def _text(fields: dict, ext: str):
    val = _v0(fields.get(ext)).get("value")
    if isinstance(val, dict):
        return val.get("text") or val.get("value")
    return val


def _category(fields: dict, ext: str):
    val = _v0(fields.get(ext)).get("value")
    return val.get("text") if isinstance(val, dict) else None


def _contact(fields: dict, ext: str):
    val = _v0(fields.get(ext)).get("value")
    if isinstance(val, dict):
        return val.get("user_id"), val.get("profile_id")
    return None, None


def _normalize_item(item: dict) -> dict:
    rev = item.get("current_revision")
    if isinstance(rev, dict):
        rev = rev.get("revision")
    return {
        "podio_item_id": item["item_id"],
        "app_id": TEAM_MEMBERS_APP_ID,
        "app_item_id": item.get("app_item_id"),
        "title": item.get("title"),
        "status": item.get("status"),
        "fields_json": item.get("fields") or [],
        "link": item.get("link"),
        "podio_created": _dt(item.get("created_on")),
        "podio_updated": _dt(item.get("last_event_on")),
        "revision": rev,
    }


def _roster_row(item: dict) -> dict:
    fx = _by_ext(item)
    uid, pid = _contact(fx, "member")
    return {
        "item_id": item["item_id"],
        "app_item_id": item.get("app_item_id"),
        "name": _text(fx, "name") or _text(fx, "title-2") or item.get("title"),
        "email": _text(fx, "email"),
        "department": _category(fx, "department"),
        "employment": _category(fx, "employment"),
        "podio_user_id": uid,
        "profile_id": pid,
        "phone": _text(fx, "phone") or _text(fx, "smrtphone-number"),
        "smrtphone": _text(fx, "smrtphone-number"),
        "slack_userid": _text(fx, "slack-userid"),
        "fields_json": item.get("fields") or [],
    }


async def main() -> int:
    s = get_settings()
    client = PodioClient(
        s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base, timeout=120.0
    )
    conn = await connect_one()
    try:
        await ensure_schema(conn)
        await client.authenticate_app(
            s.podio_transactions_app_id, s.podio_transactions_app_token
        )

        items: list[dict] = []
        offset = 0
        while True:
            try:
                res = await client.post(
                    f"/item/app/{TEAM_MEMBERS_APP_ID}/filter/",
                    json={"limit": PAGE, "offset": offset,
                          "sort_by": "last_edit_on", "sort_desc": True},
                )
            except PodioError as e:
                print(f"✗ filter failed at offset {offset}: {e.status} {str(e.body)[:120]}")
                return 1
            batch = res.get("items") or []
            items.extend(batch)
            total = res.get("total")
            offset += len(batch)
            if not batch or (total is not None and offset >= total):
                break
            await asyncio.sleep(0.3)

        mirror = [_normalize_item(it) for it in items]
        roster = [_roster_row(it) for it in items]
        n_items = await upsert_items(conn, mirror)
        n_roster = await upsert_team_members(conn, roster)
        print(f"✓ pulled {len(items)} Team Members  ->  "
              f"crm.items +{n_items}, crm.team_members +{n_roster}  "
              f"(rate_remaining={client.rate.remaining})")

        by_dept: dict[str, list] = defaultdict(list)
        for r in roster:
            by_dept[r["department"] or "(none)"].append(r)

        print("\nRoster by department (item_id = acquisition-manager-2 filter key):")
        for dept in sorted(by_dept, key=lambda d: (d != "Acquisitions", d)):
            mark = "   <-- ACQUISITION TEAM" if dept == "Acquisitions" else ""
            print(f"\n  {dept} ({len(by_dept[dept])}){mark}")
            for r in sorted(by_dept[dept], key=lambda x: (x.get("name") or "").lower()):
                print(f"    item_id={r['item_id']:<12} user_id={str(r.get('podio_user_id')):<10} "
                      f"{(r.get('name') or '?'):<24} [{r.get('employment') or '?'}]")

        acq = [r for r in roster if r.get("department") == "Acquisitions"]
        acq_active = [r for r in acq if (r.get("employment") or "") == "Active"]
        print(f"\nAcquisition team: {len(acq)} members "
              f"({len(acq_active)} Active). item_ids:")
        print(f"  all:    {[r['item_id'] for r in acq]}")
        print(f"  active: {[r['item_id'] for r in acq_active]}")
        return 0
    finally:
        await client.aclose()
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
