"""Pull Seller Leads (app 26741112) for an acquisition team, SERVER-SIDE.

Seller Leads' `acquisition-manager-2` is an app-reference to Team Members, so we
filter on it with the team's member item_ids (read from crm.team_members, which
scripts/pull_team_members.py populates):

    POST /item/app/26741112/filter/
    { "filters": { "acquisition-manager-2": [<member item_ids>] }, ... }

Podio ANDs across filter keys, so you can stack a date window too. Matching leads
are paginated into crm.items (same upsert as backfill_leads).

Examples:
    # how many Acquisitions-team leads exist (no save, 1 request):
    .venv/bin/python -m scripts.pull_leads_by_team --count
    # pull them all into crm.items:
    .venv/bin/python -m scripts.pull_leads_by_team
    # one agent, last 30 days, by name substring:
    .venv/bin/python -m scripts.pull_leads_by_team --member "Erikson" --since 2026-05-24
    # only currently-Active acquisition members:
    .venv/bin/python -m scripts.pull_leads_by_team --active
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import date, datetime, timezone

from app.config import get_settings
from app.crm_store import upsert_items
from app.db import connect_one
from app.podio.client import PodioClient, PodioError

ACQ_MANAGER_FIELD = "acquisition-manager-2"  # app-ref -> Team Members (field_id 245094687)
PAGE = 200  # Seller Leads is field-heavy; 500/page can exceed Podio's 30s window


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
    if isinstance(rev, dict):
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


def _acq_manager_item_id(item: dict):
    """The Team Members item_id referenced by acquisition-manager-2 on a lead."""
    for f in item.get("fields") or []:
        if f.get("external_id") == ACQ_MANAGER_FIELD:
            v = (f.get("values") or [{}])[0].get("value") or {}
            return v.get("item_id")
    return None


async def _load_roster(conn, dept: str, active_only: bool, member: str | None):
    rows = await conn.fetch(
        "SELECT item_id, name, employment FROM crm.team_members WHERE department = $1", dept
    )
    sel = []
    for r in rows:
        if active_only and (r["employment"] or "") != "Active":
            continue
        if member and member.lower() not in (r["name"] or "").lower():
            continue
        sel.append((r["item_id"], r["name"]))
    return sel


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dept", default="Acquisitions", help="Team Members.department to target")
    ap.add_argument("--member", default=None, help="restrict to one member (name substring)")
    ap.add_argument("--active", action="store_true", help="only employment='Active' members")
    ap.add_argument("--since", default=None, help="created_on from-date YYYY-MM-DD (optional AND)")
    ap.add_argument("--until", default=None, help="created_on to-date YYYY-MM-DD (optional AND)")
    ap.add_argument("--status", default=None,
                    help="lead-status option id(s), comma-separated (e.g. 3 = "
                         "'Offer Follow Up - (Add Follow Up Date)')")
    ap.add_argument("--followup-past", action="store_true",
                    help="only leads whose Follow Up Date (task) is in the past "
                         "(Podio 'All past dates')")
    ap.add_argument("--count", action="store_true", help="report match count only; do not save")
    ap.add_argument("--max-pages", type=int, default=80)
    args = ap.parse_args()

    s = get_settings()
    app_id = s.app_seller_leads
    conn = await connect_one()
    client = PodioClient(
        s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base, timeout=120.0
    )
    try:
        roster = await _load_roster(conn, args.dept, args.active, args.member)
        if not roster:
            print(f"✗ no members in crm.team_members for dept={args.dept!r} "
                  f"(active={args.active}, member={args.member!r}). "
                  f"Run scripts.pull_team_members first.")
            return 2
        member_ids = [iid for iid, _ in roster]
        # Label map covers the WHOLE roster, not just the filtered members:
        # acquisition-manager-2 is multi-value, so a matched lead may also list
        # other Team Members we still want to name in the breakdown.
        id_to_name = {r["item_id"]: r["name"]
                      for r in await conn.fetch("SELECT item_id, name FROM crm.team_members")}

        filters: dict = {ACQ_MANAGER_FIELD: member_ids}
        if args.since or args.until:
            rng = {}
            if args.since:
                rng["from"] = args.since
            if args.until:
                rng["to"] = args.until
            filters["created_on"] = rng
        if args.status:
            filters["lead-status"] = [int(x) for x in args.status.split(",") if x.strip()]
        if args.followup_past:
            # 'task' is the Follow Up Date field; everything before the start of
            # today == Podio's "All past dates".
            filters["task"] = {"to": f"{date.today()} 00:00:00"}

        notes = ""
        if args.active:
            notes += " [Active]"
        if "lead-status" in filters:
            notes += f" + lead-status={filters['lead-status']}"
        if "task" in filters:
            notes += f" + follow-up<{filters['task']['to']}"
        if "created_on" in filters:
            notes += f" + created_on {filters['created_on']}"
        print(f"Filtering Seller Leads (app {app_id}) where {ACQ_MANAGER_FIELD} ∈ "
              f"{len(member_ids)} {args.dept} member(s){notes}")

        await client.authenticate_app(
            s.podio_transactions_app_id, s.podio_transactions_app_token
        )

        # 1-request probe: how many match?
        probe = await client.post(
            f"/item/app/{app_id}/filter/",
            json={"filters": filters, "limit": 1, "offset": 0},
        )
        matched = probe.get("filtered", probe.get("total"))
        print(f"  → {matched} leads match (rate_remaining={client.rate.remaining})")
        if args.count:
            return 0

        # Full paginated pull → crm.items
        per_member: Counter = Counter()
        offset = 0
        total_upserted = 0
        for page in range(args.max_pages):
            try:
                res = await client.post(
                    f"/item/app/{app_id}/filter/",
                    json={"filters": filters, "limit": PAGE, "offset": offset,
                          "sort_by": "last_edit_on", "sort_desc": True},
                )
            except PodioError as e:
                print(f"✗ filter failed at offset {offset}: {e.status} {str(e.body)[:120]}")
                break
            items = res.get("items") or []
            if not items:
                break
            for it in items:
                per_member[_acq_manager_item_id(it)] += 1
            n = await upsert_items(conn, [_normalize(it, app_id) for it in items])
            total_upserted += n
            offset += len(items)
            print(f"  page {page+1}: +{n}  (offset {offset}/{matched})  "
                  f"rate_remaining={client.rate.remaining}")
            if matched is not None and offset >= matched:
                break
            await asyncio.sleep(0.3)

        print(f"\n✓ upserted {total_upserted} leads into crm.items")
        print("Per-member breakdown (acquisition-manager-2, multi-value → counts "
              "the 1st listed manager):")
        for iid, n in per_member.most_common():
            print(f"  {n:>5}  {id_to_name.get(iid) or f'(item {iid} — not in roster)'}")
        return 0
    finally:
        await client.aclose()
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
