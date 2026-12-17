"""Manage Agendas — saved lead filters (+ dial strategy) and the weekly plan.

An *agenda* is a named Seller-Leads filter married to a dial strategy (the
strategy is what does "call twice, drop a VM, text on no-answer"). A *pattern*
is a reusable week template — a grid of agendas across Mon-Fri x Morning/Noon/
Afternoon. Publishing a pattern to the team materializes each cell's matching
leads into a per-agent *assignment* (and a crm.tasks row that surfaces on the
agent's Playlist page).

Store-layer functions take an asyncpg.Connection (same convention as strategy.py
and tasks.py); route handlers in main.py own pooling, auth, materialization
against the lead universe, and SSE/notify. `matches()` is a pure predicate that
mirrors the /api/leads/search hit() semantics so a saved filter resolves to the
exact same lead set the builder previewed.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

import asyncpg

SLOTS = ("morning", "noon", "afternoon")

# recognized filter dimensions (a LeadsQuery subset) — everything else is dropped
_LIST_DIMS = ("statuses", "temps", "states", "sources", "buckets", "assigned")


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


# --------------------------------------------------------------------------- #
# Pure filter predicate — mirrors main.leads_search hit() 1:1 for the agenda
# filter subset, so a saved agenda dials exactly what the builder previewed.
# --------------------------------------------------------------------------- #
def _days_since(iso: Any, today: date) -> float:
    if not iso:
        return 1e9
    try:
        return (today - date.fromisoformat(str(iso)[:10])).days
    except ValueError:
        return 1e9


def matches(lead: dict, filt: dict, today: date) -> bool:
    """True if a universe lead dict satisfies an agenda filter dict."""
    q = (filt.get("q") or "").strip().lower()
    if q:
        qd = re.sub(r"\D", "", q)
        blob = (
            f"{lead.get('full_name') or ''} {lead.get('title') or ''} "
            f"{((lead.get('property_address') or {}).get('formatted')) or ''}"
        ).lower()
        phone_hit = len(qd) > 2 and any(
            qd in re.sub(r"\D", "", p or "") for p in lead.get("phones") or []
        )
        if q not in blob and not phone_hit:
            return False
    checks = [
        (filt.get("statuses"), lead.get("lead_status")),
        (filt.get("temps"), lead.get("lead_temperature")),
        (filt.get("states"), lead.get("market_state")),
        (filt.get("sources"), lead.get("lead_source")),
        (filt.get("buckets"), lead.get("bucket")),
        (filt.get("assigned"), (lead.get("assigned_to") or {}).get("title")),
    ]
    for sel, val in checks:
        if sel and (val or "") not in sel:
            return False
    att = lead.get("attempt_count") or 0
    attempts = filt.get("attempts") or "any"
    if attempts == "none" and att:
        return False
    if attempts == "1-3" and not 1 <= att <= 3:
        return False
    if attempts == "4+" and att < 4:
        return False
    contacted = filt.get("contacted") or "any"
    ds = _days_since(lead.get("last_contacted"), today)
    if contacted == "7d" and ds > 7:
        return False
    if contacted == "30d" and ds > 30:
        return False
    if contacted == "never" and lead.get("last_contacted"):
        return False
    return True


def _clean_filter(filt: Any) -> dict:
    if not isinstance(filt, dict):
        filt = {}
    out: dict = {"q": (filt.get("q") or "").strip()}
    for dim in _LIST_DIMS:
        out[dim] = [str(x) for x in (filt.get(dim) or [])]
    att = filt.get("attempts") or "any"
    out["attempts"] = att if att in ("any", "none", "1-3", "4+") else "any"
    con = filt.get("contacted") or "any"
    out["contacted"] = con if con in ("any", "7d", "30d", "never") else "any"
    return out


def _clean_agenda(data: dict) -> dict:
    sid = data.get("strategy_id")
    return {
        "name": (data.get("name") or "").strip(),
        "filter": _clean_filter(data.get("filter")),
        "strategy_id": int(sid) if sid not in (None, "", 0) else None,
        "color": (data.get("color") or None),
        "group_name": (data.get("group_name") or "").strip() or None,
        "assignees": [str(x).strip().lower() for x in (data.get("assignees") or []) if str(x).strip()],
    }


# --------------------------------------------------------------------------- #
# Agendas CRUD
# --------------------------------------------------------------------------- #
def _agenda_row(r: asyncpg.Record) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "filter": r["filter"] or {},
        "strategy_id": r["strategy_id"],
        "color": r["color"],
        "group_name": r["group_name"],
        "assignees": list(r["assignees"] or []),
        "created_by": r["created_by"],
        "created_at": _iso(r["created_at"]),
        "updated_at": _iso(r["updated_at"]),
    }


async def list_agendas(conn: asyncpg.Connection) -> list[dict]:
    rows = await conn.fetch("SELECT * FROM crm.agendas ORDER BY lower(name)")
    return [_agenda_row(r) for r in rows]


async def get_agenda(conn: asyncpg.Connection, aid: int) -> dict | None:
    r = await conn.fetchrow("SELECT * FROM crm.agendas WHERE id=$1", aid)
    return _agenda_row(r) if r else None


async def create_agenda(conn: asyncpg.Connection, data: dict) -> dict:
    d = _clean_agenda(data)
    if not d["name"]:
        raise ValueError("agenda name is required")
    r = await conn.fetchrow(
        "INSERT INTO crm.agendas(name, filter, strategy_id, color, group_name, assignees, created_by) "
        "VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING *",
        d["name"], d["filter"], d["strategy_id"], d["color"], d["group_name"], d["assignees"], data.get("created_by"),
    )
    return _agenda_row(r)


async def update_agenda(conn: asyncpg.Connection, aid: int, data: dict) -> dict | None:
    d = _clean_agenda(data)
    if not d["name"]:
        raise ValueError("agenda name is required")
    r = await conn.fetchrow(
        "UPDATE crm.agendas SET name=$2, filter=$3, strategy_id=$4, color=$5, group_name=$6, "
        "assignees=$7, updated_at=now() WHERE id=$1 RETURNING *",
        aid, d["name"], d["filter"], d["strategy_id"], d["color"], d["group_name"], d["assignees"],
    )
    return _agenda_row(r) if r else None


async def delete_agenda(conn: asyncpg.Connection, aid: int) -> bool:
    res = await conn.execute("DELETE FROM crm.agendas WHERE id=$1", aid)
    return res.endswith(" 1")


# --------------------------------------------------------------------------- #
# Patterns (week templates) CRUD
# --------------------------------------------------------------------------- #
def _pattern_row(r: asyncpg.Record, slots: list[dict]) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "created_by": r["created_by"],
        "created_at": _iso(r["created_at"]),
        "updated_at": _iso(r["updated_at"]),
        "slots": slots,
    }


def _slot_dict(s: asyncpg.Record) -> dict:
    return {"day": s["day"], "slot": s["slot"], "agenda_id": s["agenda_id"], "position": s["position"]}


async def list_patterns(conn: asyncpg.Connection) -> list[dict]:
    prows = await conn.fetch("SELECT * FROM crm.agenda_patterns ORDER BY lower(name)")
    srows = await conn.fetch(
        "SELECT pattern_id, day, slot, agenda_id, position FROM crm.agenda_pattern_slots "
        "ORDER BY pattern_id, day, position"
    )
    by_pid: dict[int, list[dict]] = {}
    for s in srows:
        by_pid.setdefault(s["pattern_id"], []).append(_slot_dict(s))
    return [_pattern_row(p, by_pid.get(p["id"], [])) for p in prows]


async def _write_slots(conn: asyncpg.Connection, pid: int, slots: list[dict] | None) -> None:
    await conn.execute("DELETE FROM crm.agenda_pattern_slots WHERE pattern_id=$1", pid)
    rows = [
        (pid, int(s["day"]), str(s["slot"]), int(s["agenda_id"]), int(s.get("position") or 0))
        for s in (slots or [])
    ]
    if rows:
        await conn.executemany(
            "INSERT INTO crm.agenda_pattern_slots(pattern_id, day, slot, agenda_id, position) "
            "VALUES($1,$2,$3,$4,$5)",
            rows,
        )


async def _read_slots(conn: asyncpg.Connection, pid: int) -> list[dict]:
    srows = await conn.fetch(
        "SELECT day, slot, agenda_id, position FROM crm.agenda_pattern_slots "
        "WHERE pattern_id=$1 ORDER BY day, position",
        pid,
    )
    return [_slot_dict(s) for s in srows]


async def create_pattern(conn: asyncpg.Connection, *, name: str, slots: list[dict], created_by: str | None) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("pattern name is required")
    async with conn.transaction():
        p = await conn.fetchrow(
            "INSERT INTO crm.agenda_patterns(name, created_by) VALUES($1,$2) RETURNING *",
            name, created_by,
        )
        await _write_slots(conn, p["id"], slots)
        out_slots = await _read_slots(conn, p["id"])
    return _pattern_row(p, out_slots)


async def update_pattern(conn: asyncpg.Connection, pid: int, *, name: str, slots: list[dict]) -> dict | None:
    name = (name or "").strip()
    if not name:
        raise ValueError("pattern name is required")
    async with conn.transaction():
        p = await conn.fetchrow(
            "UPDATE crm.agenda_patterns SET name=$2, updated_at=now() WHERE id=$1 RETURNING *",
            pid, name,
        )
        if not p:
            return None
        await _write_slots(conn, pid, slots)
        out_slots = await _read_slots(conn, pid)
    return _pattern_row(p, out_slots)


async def delete_pattern(conn: asyncpg.Connection, pid: int) -> bool:
    res = await conn.execute("DELETE FROM crm.agenda_patterns WHERE id=$1", pid)
    return res.endswith(" 1")


# --------------------------------------------------------------------------- #
# Assignments (the published weekly plan)
# --------------------------------------------------------------------------- #
def _assignment_row(r: asyncpg.Record) -> dict:
    lead_ids = list(r["lead_ids"] or [])
    return {
        "id": r["id"],
        "week_start": r["week_start"].isoformat() if r["week_start"] else None,
        "member_email": r["member_email"],
        "member_name": r["member_name"],
        "day": r["day"],
        "slot": r["slot"],
        "agenda_id": r["agenda_id"],
        "pattern_id": r["pattern_id"],
        "lead_ids": lead_ids,
        "lead_count": len(lead_ids),
        "task_id": r["task_id"],
        "status": r["status"],
    }


async def assignments_for_week(conn: asyncpg.Connection, week_start: date) -> list[dict]:
    rows = await conn.fetch(
        "SELECT * FROM crm.agenda_assignments WHERE week_start=$1 "
        "ORDER BY lower(member_name), day, slot",
        week_start,
    )
    return [_assignment_row(r) for r in rows]


async def assignments_for_member(
    conn: asyncpg.Connection, week_start: date, member_name: str, member_email: str = ""
) -> list[dict]:
    rows = await conn.fetch(
        "SELECT * FROM crm.agenda_assignments WHERE week_start=$1 AND "
        "(lower(member_name)=lower($2) OR ($3 <> '' AND lower(member_email)=lower($3))) "
        "ORDER BY day, slot",
        week_start, member_name or "", member_email or "",
    )
    return [_assignment_row(r) for r in rows]


async def get_assignment(conn: asyncpg.Connection, aid: int) -> asyncpg.Record | None:
    return await conn.fetchrow("SELECT * FROM crm.agenda_assignments WHERE id=$1", aid)


async def replace_week(conn: asyncpg.Connection, week_start: date, rows: list[dict], created_by: str | None) -> int:
    """Publish = full replace of a week's grid (the publish payload is the whole
    team's plan). Old rows are cleared and the new set inserted atomically."""
    async with conn.transaction():
        await conn.execute("DELETE FROM crm.agenda_assignments WHERE week_start=$1", week_start)
        if rows:
            await conn.executemany(
                "INSERT INTO crm.agenda_assignments"
                "(week_start, member_email, member_name, day, slot, agenda_id, pattern_id, "
                " lead_ids, task_id, created_by) "
                "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                [(
                    week_start, r.get("member_email"), r["member_name"], int(r["day"]), str(r["slot"]),
                    int(r["agenda_id"]), r.get("pattern_id"), list(r.get("lead_ids") or []),
                    r.get("task_id"), created_by,
                ) for r in rows],
            )
    return len(rows)


async def update_assignment(
    conn: asyncpg.Connection, aid: int, *,
    agenda_id: int | None = None, lead_ids: list[int] | None = None, status: str | None = None,
) -> dict | None:
    sets: list[str] = []
    args: list[Any] = [aid]
    if agenda_id is not None:
        args.append(int(agenda_id)); sets.append(f"agenda_id=${len(args)}")
    if lead_ids is not None:
        args.append(list(lead_ids)); sets.append(f"lead_ids=${len(args)}")
    if status is not None:
        args.append(str(status)); sets.append(f"status=${len(args)}")
    if not sets:
        r = await conn.fetchrow("SELECT * FROM crm.agenda_assignments WHERE id=$1", aid)
        return _assignment_row(r) if r else None
    r = await conn.fetchrow(
        f"UPDATE crm.agenda_assignments SET {', '.join(sets)}, updated_at=now() WHERE id=$1 RETURNING *",
        *args,
    )
    return _assignment_row(r) if r else None
