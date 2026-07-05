"""Project a Podio item's raw `fields_json` into a typed lead summary.

Reuses the canonical Podio field external_ids from 360proactive's Seller Leads
field map (src/sync/field_maps/seller_leads.py). The typed `seller_leads` table is
not yet populated on Neon, so the CRM reads lead data straight from
`podio_items.fields_json` (a list of {external_id, type, values}) and extracts only
the fields the agent dialer/agenda loop needs.
"""
from __future__ import annotations

import html
import re
from typing import Any

_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(s: Any) -> Any:
    """Podio text fields can contain HTML — render them as clean text."""
    if not isinstance(s, str):
        return s
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"</(p|div|li)>", "\n", s, flags=re.IGNORECASE)
    s = _TAG_RE.sub("", s)
    s = html.unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()

# column -> (podio external_id, kind)
M1_LEAD_MAP: dict[str, tuple[str, str]] = {
    "full_name":            ("full-name", "text"),
    "first_name":           ("first-name", "text"),
    "last_name":            ("last-name", "text"),
    "phones":               ("phone-numbers", "phone"),
    "lead_status":          ("lead-status", "category"),
    "lead_temperature":     ("lead-temperature", "category"),
    "follow_up_date":       ("task", "date"),
    "assigned_to":          ("acquisition-manager-2", "app_ref"),
    "property_address":     ("address-map", "location"),
    "market_state":         ("market-state", "category"),
    "time_zone":            ("time-zone-required", "category"),
    "offer_status":         ("offer-status", "category"),
    "lead_source":          ("lead-source", "category"),
    "process_call_status":  ("process-call-status", "category"),
    "dialing":              ("dialed", "category"),
    "latest_conv_notes":    ("latest-conv-notes", "text"),
    "ai_summary":           ("ai-summary", "text"),
}


def _extract(values: list[dict] | None, kind: str) -> Any:
    if not values:
        return None
    v0 = values[0]
    if kind in ("text", "calc"):
        return strip_html(v0.get("value"))
    if kind == "category":
        val = v0.get("value")
        return val.get("text") if isinstance(val, dict) else val
    if kind == "phone":
        return [v.get("value") for v in values if v.get("value")]
    if kind == "date":
        return v0.get("start_utc") or v0.get("start") or v0.get("start_date")
    if kind == "location":
        return {
            "formatted": v0.get("formatted") or v0.get("value"),
            "city": v0.get("city"),
            "state": v0.get("state"),
            "lat": v0.get("lat"),
            "lng": v0.get("lng"),
        }
    if kind == "app_ref":
        val = v0.get("value") or {}
        return {"item_id": val.get("item_id"), "title": val.get("title") or (val.get("app") or {}).get("name")}
    return v0.get("value")


def index_fields(fields_json: list[dict] | dict | None) -> dict[str, dict]:
    """Index a raw fields_json list by external_id for O(1) lookup."""
    if isinstance(fields_json, dict):
        fields_json = fields_json.get("fields")
    out: dict[str, dict] = {}
    for f in fields_json or []:
        ext = f.get("external_id")
        if ext:
            out[ext] = f
    return out


# The external_ids the agenda needs — used to extract a SLIM jsonb server-side so
# the list query never transfers the full 507-field blob (that made it 88s slow).
M1_EXTERNAL_IDS = [ext for ext, _ in M1_LEAD_MAP.values()]


def project_lead(row: dict) -> dict:
    """Project a row -> lead summary. Accepts either a pre-extracted `slim`
    (dict of external_id -> values, built in SQL) or the full `fields_json` list."""
    slim = row.get("slim")
    if slim is not None:
        def getv(ext: str):
            return slim.get(ext)
    else:
        idx = index_fields(row.get("fields_json"))
        def getv(ext: str):
            f = idx.get(ext)
            return f.get("values") if f else None

    lead: dict[str, Any] = {
        "podio_item_id": row.get("podio_item_id"),
        "app_item_id": row.get("app_item_id"),
        "title": row.get("title"),
        "podio_status": row.get("status"),
        "link": row.get("link"),
        "podio_updated": row.get("podio_updated"),
    }
    for col, (ext, kind) in M1_LEAD_MAP.items():
        lead[col] = _extract(getv(ext), kind)
    return lead
