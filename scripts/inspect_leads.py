"""Inspect how Seller Lead data actually sits in Neon, so we can build the read
projection correctly. Connects to the Neon DB (the `neon` env var = production),
shows podio_items shape + per-app counts, and dumps the JSON STRUCTURE of one
Seller Lead's fields_json with all string values MASKED (no PII printed).

Run:  .venv/bin/python -m scripts.inspect_leads
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit, urlunsplit

import asyncpg

from app.config import get_settings

# external_ids the agenda/dialer M1 slice cares about (from 360proactive's field map)
M1_FIELDS = {
    "first-name", "last-name", "full-name", "phone-numbers", "lead-status",
    "lead-temperature", "task", "acquisition-manager-2", "address-map",
    "market-state", "time-zone-required", "offer-status", "lead-source",
    "latest-conv-notes", "ai-summary", "dialed", "process-call-status",
}


def _dsn(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit(("postgresql", p.netloc, p.path, "", ""))


def _mask(v):
    if isinstance(v, str):
        return f"<str:{len(v)}>" if len(v) > 2 else v
    if isinstance(v, dict):
        return {k: _mask(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_mask(x) for x in v[:2]]
    return v


async def main() -> int:
    s = get_settings()
    conn = await asyncpg.connect(_dsn(s.neon), ssl="require", statement_cache_size=0)

    cols = await conn.fetch(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name='podio_items' ORDER BY ordinal_position"
    )
    print("podio_items columns:")
    for c in cols:
        print(f"   {c['column_name']:<24} {c['data_type']}")

    print("\npodio_items per app_id:")
    rows = await conn.fetch(
        "SELECT app_id, count(*) n FROM podio_items GROUP BY app_id ORDER BY n DESC"
    )
    for r in rows:
        print(f"   app_id={r['app_id']:<12} rows={r['n']}")

    sl = await conn.fetchval("SELECT count(*) FROM seller_leads")
    print(f"\ntyped seller_leads rows: {sl}")

    row = await conn.fetchrow(
        "SELECT * FROM podio_items WHERE app_id=$1 ORDER BY updated_at DESC NULLS LAST LIMIT 1",
        get_settings().app_seller_leads,
    )
    if not row:
        print("\n⚠ no Seller Lead rows in podio_items")
        await conn.close()
        return 0

    print(f"\nsample Seller Lead podio_item (non-json cols): "
          f"{ {k: row[k] for k in row.keys() if k != 'fields_json'} }")
    fj = row["fields_json"]
    fj = json.loads(fj) if isinstance(fj, str) else fj
    fields = fj if isinstance(fj, list) else (fj.get("fields") if isinstance(fj, dict) else [])
    print(f"\nfields_json: type={type(fj).__name__}, {len(fields)} fields. M1-relevant (masked):")
    for f in fields:
        ext = f.get("external_id")
        if ext in M1_FIELDS:
            print(f"   {ext:<24} type={f.get('type'):<11} values={json.dumps(_mask(f.get('values')))[:160]}")
    await conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
