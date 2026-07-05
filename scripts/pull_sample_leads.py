"""Pull N FULL Seller Lead items LIVE from Podio (app 26741112) so you can see the exact
field structure for building Podio filters.

Uses the Transactions app-auth token (cross-app read), same as backfill_leads. Writes the
complete raw JSON of each lead to a file, and prints a readable field digest
(external_id · type · label · sample value). The external_ids — plus category option IDs
and app-reference item_ids — are exactly what the POST /item/app/{id}/filter/ endpoint
keys on.

Run:  .venv/bin/python -m scripts.pull_sample_leads [count] [out_path]
"""
from __future__ import annotations

import asyncio
import json
import sys

from app.config import get_settings
from app.podio.client import PodioClient


def _digest(f: dict) -> str:
    """One-line, filter-relevant summary of a field's value(s)."""
    out = []
    for v in (f.get("values") or [])[:3]:
        val = v.get("value")
        if isinstance(val, dict):
            if "id" in val and "text" in val:                 # category option
                out.append(f"{val.get('text')!r} (option id={val.get('id')})")
            elif "item_id" in val:                            # app reference
                out.append(f"{val.get('title')!r} (item_id={val.get('item_id')})")
            elif "start" in val or "start_date" in val:       # date range
                out.append(json.dumps({k: val.get(k) for k in ('start', 'end', 'start_date', 'end_date') if val.get(k)}))
            else:
                out.append(json.dumps(val, default=str)[:70])
        elif val is None:
            out.append(json.dumps(v, default=str)[:70])       # e.g. phone fields put it on `v`
        else:
            s = str(val)
            out.append(s if len(s) <= 70 else s[:67] + "…")
    return " ; ".join(out)


async def main() -> int:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    out_path = sys.argv[2] if len(sys.argv) > 2 else "sample_leads.json"
    s = get_settings()
    app_id = s.app_seller_leads
    client = PodioClient(
        s.podio_client_id, s.podio_client_secret, api_base=s.podio_api_base, timeout=120.0
    )
    try:
        await client.authenticate_app(s.podio_transactions_app_id, s.podio_transactions_app_token)
        res = await client.post(
            f"/item/app/{app_id}/filter/",
            json={"limit": count, "offset": 0, "sort_by": "last_edit_on", "sort_desc": True},
        )
        items = res.get("items") or []
        print(f"Seller Leads app {app_id}: total={res.get('total')}  pulled={len(items)}\n")
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(items, fh, indent=2, ensure_ascii=False, default=str)
        print(f"✓ full raw JSON of {len(items)} leads → {out_path}\n")
        for i, it in enumerate(items, 1):
            print(f"===== LEAD {i}: item_id={it.get('item_id')}  app_item_id={it.get('app_item_id')}  "
                  f"title={it.get('title')!r} =====")
            for f in it.get("fields") or []:
                if not f.get("values"):
                    continue
                print(f"  {str(f.get('external_id')):<28} {str(f.get('type')):<11} "
                      f"{str(f.get('label') or '')[:24]:<24} | {_digest(f)}")
            print()
        return 0
    finally:
        await client.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
