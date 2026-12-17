"""Full-item projection + field write-back for the Lead Workspace.

The Seller Leads app template is one long field list where layout is encoded in
special calculation fields: dividers (label is letterless like "-" / "111-",
value renders "**SECTION TITLE**\\n\\n* * *") and nav ribbons (label ">"/">>>>",
a row of podio.com anchor links). This module reconstructs that structure into
ordered sections of typed fields so the CRM can render the whole item, and maps
CRM edits back through Podio's PUT /item/{id}/value/{external_id}.

`crm.items.fields_json` only contains fields that HAVE values, so the app
template (GET /app/{app_id}, cached in-process) supplies the empty-but-editable
fields and the full category option lists.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import time
from typing import Any

from app.podio import service as podio_service
from app.podio_fields import M1_EXTERNAL_IDS, index_fields, strip_html

NAV_LABELS = {">", ">>>>"}


def as_fields_list(fields_json: Any) -> list[dict]:
    """fields_json however it arrives (list, {"fields": ...}, or a — possibly
    repeatedly — double-encoded JSON string) -> the plain list of field dicts."""
    for _ in range(3):
        if isinstance(fields_json, str):
            try:
                fields_json = json.loads(fields_json)
            except ValueError:
                return []
        elif isinstance(fields_json, dict):
            fields_json = fields_json.get("fields")
        else:
            break
    return fields_json if isinstance(fields_json, list) else []
_DIVIDER_VAL = re.compile(r"^\s*\*\*(.+?)\*\*")
_LETTERS = re.compile(r"[A-Za-z]")
_EDITABLE_TYPES = {"text", "category", "date", "number", "money"}

# ---------------------------------------------------------------- app template

_TEMPLATE_TTL = 6 * 3600
_template_cache: dict[int, tuple[float, list[dict]]] = {}


def _template_options(settings: dict | None) -> list[dict]:
    return [
        {"id": o.get("id"), "text": o.get("text"), "color": o.get("color")}
        for o in (settings or {}).get("options") or []
        if o.get("status") != "deleted"
    ]


async def get_app_template(app_id: int) -> list[dict] | None:
    """Ordered field defs for an app, cached for hours (one slow-bucket call).
    Returns None when Podio is unreachable — callers degrade to item-only data."""
    hit = _template_cache.get(app_id)
    if hit and time.monotonic() - hit[0] < _TEMPLATE_TTL:
        return hit[1]
    try:
        c = await podio_service.get_podio()
        app = await c.get(f"/app/{app_id}")
    except Exception:  # noqa: BLE001 — degrade to fields_json-only projection
        return hit[1] if hit else None
    fields = []
    for f in app.get("fields") or []:
        if f.get("status") != "active":
            continue
        cfg = f.get("config") or {}
        st = cfg.get("settings") or {}
        fields.append(
            {
                "field_id": f.get("field_id"),
                "external_id": f.get("external_id"),
                "type": f.get("type"),
                "label": cfg.get("label") or "",
                "help": strip_html(cfg.get("description")) or None,
                "delta": cfg.get("delta", 0),
                "options": _template_options(st) if f.get("type") == "category" else None,
                "multiple": bool(st.get("multiple")) if f.get("type") == "category" else False,
                "script": (st.get("script") or "") if f.get("type") == "calculation" else "",
            }
        )
    fields.sort(key=lambda f: f["delta"])
    _template_cache[app_id] = (time.monotonic(), fields)
    return fields


# ------------------------------------------------------------ value extraction


def _table_aware_text(s: Any) -> Any:
    """strip_html flattens table cells together — keep them readable instead."""
    if not isinstance(s, str):
        return s
    s = re.sub(r"</t[dh]>", " | ", s, flags=re.IGNORECASE)
    s = re.sub(r"</tr>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<hr\s*/?>", "\n", s, flags=re.IGNORECASE)
    return strip_html(s)


def _date_value(v: dict) -> dict:
    return {
        "start": v.get("start_utc") or v.get("start") or v.get("start_date"),
        "end": v.get("end_utc") or v.get("end") or v.get("end_date"),
    }


def extract_value(ftype: str, values: list[dict] | None) -> Any:
    if not values:
        return None
    v0 = values[0]
    if ftype in ("text", "calculation"):
        return _table_aware_text(v0.get("value"))
    if ftype == "category":
        out = []
        for v in values:
            val = v.get("value")
            if isinstance(val, dict):
                out.append({"id": val.get("id"), "text": val.get("text"), "color": val.get("color")})
        return out or None
    if ftype in ("phone", "email"):
        return [{"type": v.get("type"), "value": v.get("value")} for v in values if v.get("value")]
    if ftype == "date":
        return _date_value(v0)
    if ftype == "location":
        return {
            "formatted": v0.get("formatted") or v0.get("value"),
            "city": v0.get("city"),
            "state": v0.get("state"),
            "lat": v0.get("lat"),
            "lng": v0.get("lng"),
        }
    if ftype == "app":
        out = []
        for v in values:
            val = v.get("value") or {}
            out.append(
                {
                    "item_id": val.get("item_id"),
                    "title": val.get("title"),
                    "app_name": (val.get("app") or {}).get("name"),
                    "link": val.get("link"),
                }
            )
        return out or None
    if ftype == "embed":
        out = []
        for v in values:
            emb = v.get("embed") or {}
            if emb.get("url") or emb.get("original_url"):
                out.append({"url": emb.get("url") or emb.get("original_url"), "title": emb.get("title")})
        return out or None
    if ftype == "money":
        return {"value": v0.get("value"), "currency": v0.get("currency") or "USD"}
    if ftype in ("number", "duration", "progress"):
        return v0.get("value")
    if ftype in ("contact", "member"):
        return [
            {"name": (v.get("value") or {}).get("name")}
            for v in values
            if isinstance(v.get("value"), dict)
        ]
    if ftype in ("image", "file"):
        return [
            {"file_id": (v.get("value") or {}).get("file_id"), "link": (v.get("value") or {}).get("link")}
            for v in values
            if isinstance(v.get("value"), dict)
        ]
    return v0.get("value")


def _divider_title(item_field: dict | None, script: str) -> str | None:
    """Section title from the computed value, else the template script literal."""
    if item_field:
        vals = item_field.get("values") or []
        raw = vals[0].get("value") if vals else None
        if isinstance(raw, str):
            m = _DIVIDER_VAL.match(strip_html(raw).strip())
            if m:
                return m.group(1).strip()
    m = _DIVIDER_VAL.match(html_lib.unescape(script).strip().strip('"').strip())
    return m.group(1).strip() if m else None


def _is_divider(label: str, ftype: str) -> bool:
    return ftype == "calculation" and bool(label) and not _LETTERS.search(label)


def _rich(value: Any) -> bool:
    return isinstance(value, str) and ("|" in value or value.lstrip().startswith("#") or "![image](" in value)


# ------------------------------------------------------------- full projection


def project_full(row: dict, template: list[dict] | None) -> dict:
    """Merge the app template (ordered, complete) with the item's fields_json
    (values) into [{key,title,fields:[...]}] sections."""
    fj = as_fields_list(row.get("fields_json"))
    idx = index_fields(fj)

    if template:
        walk: list[dict] = template
    else:  # degraded: only fields that have values, in item (=template) order
        walk = [
            {
                "field_id": f.get("field_id"),
                "external_id": f.get("external_id"),
                "type": f.get("type"),
                "label": f.get("label") or "",
                "help": None,
                "options": _template_options((f.get("config") or {}).get("settings"))
                if f.get("type") == "category"
                else None,
                "multiple": bool(((f.get("config") or {}).get("settings") or {}).get("multiple"))
                if f.get("type") == "category"
                else False,
                "script": "",
            }
            for f in fj
        ]

    sections: list[dict] = []
    cur = {"key": "lead", "title": "Lead", "fields": []}
    seen_keys: dict[str, int] = {}
    for fd in walk:
        ext, ftype, label = fd["external_id"], fd["type"], fd["label"]
        if not ext or label.strip() in NAV_LABELS:
            continue
        item_f = idx.get(ext)
        if _is_divider(label, ftype):
            title = _divider_title(item_f, fd.get("script") or "")
            if not title:
                continue
            if cur["fields"]:
                sections.append(cur)
            key = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"
            seen_keys[key] = seen_keys.get(key, 0) + 1
            if seen_keys[key] > 1:
                key = f"{key}-{seen_keys[key]}"
            cur = {"key": key, "title": title, "fields": []}
            continue
        value = extract_value(ftype, item_f.get("values") if item_f else None)
        options = fd.get("options")
        if ftype == "category" and not options and item_f:
            options = _template_options((item_f.get("config") or {}).get("settings"))
        cur["fields"].append(
            {
                "ext": ext,
                "fid": fd.get("field_id"),
                "label": label,
                "type": ftype,
                "help": fd.get("help"),
                "value": value,
                "options": options,
                "multiple": fd.get("multiple", False),
                "editable": ftype in _EDITABLE_TYPES,
                "rich": _rich(value) if ftype in ("text", "calculation") else False,
            }
        )
    if cur["fields"]:
        sections.append(cur)
    return {"sections": sections, "template": template is not None}


# ------------------------------------------------------------- field write-back


class FieldWriteError(ValueError):
    """Bad value shape for the field type — a 400, not a Podio failure."""


def build_podio_payload(ftype: str, multiple: bool, value: Any) -> Any | None:
    """CRM edit -> Podio PUT /item/{id}/value body. None means 'clear the field'."""
    if value is None or value == "" or value == []:
        return None
    if ftype == "category":
        ids = value if isinstance(value, list) else [value]
        try:
            ids = [int(i) for i in ids]
        except (TypeError, ValueError) as e:
            raise FieldWriteError("category value must be an option id or list of ids") from e
        if not multiple:
            ids = ids[:1]
        return [{"value": i} for i in ids]
    if ftype == "text":
        return {"value": str(value)}
    if ftype == "number":
        try:
            return {"value": str(float(value))}
        except (TypeError, ValueError) as e:
            raise FieldWriteError("number value must be numeric") from e
    if ftype == "money":
        if not isinstance(value, dict) or value.get("value") in (None, ""):
            raise FieldWriteError('money value must be {"value": n, "currency"?: "USD"}')
        try:
            return {"value": str(float(value["value"])), "currency": value.get("currency") or "USD"}
        except (TypeError, ValueError) as e:
            raise FieldWriteError("money value must be numeric") from e
    if ftype == "date":
        if isinstance(value, str):
            return {"start_date": value[:10]}
        if isinstance(value, dict) and value.get("start_date"):
            out = {"start_date": str(value["start_date"])[:10]}
            if value.get("end_date"):
                out["end_date"] = str(value["end_date"])[:10]
            return out
        raise FieldWriteError('date value must be "YYYY-MM-DD" or {"start_date": ...}')
    raise FieldWriteError(f"field type {ftype!r} is not editable from the CRM")


def stored_values(ftype: str, payload: Any, options: list[dict] | None) -> list[dict]:
    """Podio payload -> the values[] shape GET /item returns, for the local mirror."""
    if payload is None:
        return []
    if ftype == "category":
        by_id = {o["id"]: o for o in options or []}
        return [
            {"value": {"id": p["value"], "text": (by_id.get(p["value"]) or {}).get("text"),
                       "color": (by_id.get(p["value"]) or {}).get("color"), "status": "active"}}
            for p in payload
        ]
    if ftype == "date":
        d = payload["start_date"]
        v = {"start": f"{d} 00:00:00", "start_date": d, "start_utc": d}
        if payload.get("end_date"):
            v.update({"end": f"{payload['end_date']} 00:00:00", "end_date": payload["end_date"]})
        return [v]
    return [dict(payload)]


def patch_fields_json(fields_json: list[dict] | dict | str | None, fdef: dict, values: list[dict]) -> list[dict]:
    """Replace (or append) one field's values in the raw fields_json list."""
    out = [dict(f) for f in as_fields_list(fields_json)]
    for f in out:
        if f.get("external_id") == fdef["external_id"]:
            if values:
                f["values"] = values
            else:
                out = [g for g in out if g.get("external_id") != fdef["external_id"]]
            return out
    if values:
        out.append(
            {
                "type": fdef["type"],
                "label": fdef.get("label") or fdef["external_id"],
                "config": {"label": fdef.get("label"), "settings": {"options": fdef.get("options") or []}},
                "values": values,
                "field_id": fdef.get("fid") or fdef.get("field_id"),
                "external_id": fdef["external_id"],
            }
        )
    return out


def patch_slim(slim: dict | str | None, ext: str, values: list[dict]) -> dict | None:
    if isinstance(slim, str):
        try:
            slim = json.loads(slim)
        except ValueError:
            slim = None
    if not isinstance(slim, dict):
        slim = None
    if ext not in M1_EXTERNAL_IDS:
        return slim
    out = dict(slim or {})
    if values:
        out[ext] = values
    else:
        out.pop(ext, None)
    return out


async def find_field_def(app_id: int, row: dict, ext: str) -> dict | None:
    """Field definition for a write: template first, item's own entry as fallback."""
    template = await get_app_template(app_id)
    for fd in template or []:
        if fd["external_id"] == ext:
            return fd
    for f in (index_fields(as_fields_list(row.get("fields_json"))) or {}).values():
        if f.get("external_id") == ext:
            st = (f.get("config") or {}).get("settings") or {}
            return {
                "field_id": f.get("field_id"),
                "external_id": ext,
                "type": f.get("type"),
                "label": f.get("label"),
                "options": _template_options(st),
                "multiple": bool(st.get("multiple")),
            }
    return None
