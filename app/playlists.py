"""Playlists & Agenda Plans — the v2 layered dialing model (2026-07-14).

Layer cake: a *filter* (crm.agendas row) is a pure saved Seller-Leads filter; a
*playlist* = ordered filters + a default dialing pattern (crm.dial_strategies),
with optional per-filter pattern overrides (`filter_patterns`); an *agenda
plan* = ordered playlists. Filters/playlists/plans are global when `assignees`
is empty, otherwise visible to the listed emails (+ managers, who see
everything in the authoring UI).

Leads resolve LIVE at run time: `resolve_playlist()` unions each filter's
matches in filter order (deduped), so a rep always dials a fresh list — there
are no pre-materialized weekly snapshots in this model. It also maps each lead
to its dialing pattern (the matching filter's override, else the playlist
default). A crm.tasks row is created on Play (route handler in main.py owns
that, same as the old publish) carrying that map as `lead_strategies`.

Store-layer functions take an asyncpg.Connection (same convention as
agendas.py / strategy.py); main.py owns pooling, auth and materialization.
"""
from __future__ import annotations

from datetime import date
from typing import Any

import asyncpg

from app import agendas


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


def _clean_emails(v: Any) -> list[str]:
    return [str(x).strip().lower() for x in (v or []) if str(x).strip()]


def _clean_ids(v: Any) -> list[int]:
    out: list[int] = []
    for x in v or []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0:
            out.append(i)
    return out


def visible_to(row: dict, email: str | None, name: str | None = None) -> bool:
    """Global (no assignees) or explicitly assigned to this user — tokens are
    emails when the employee has one, else lowercased names."""
    ass = row.get("assignees") or []
    return not ass or (email or "").lower() in ass or (name or "").lower() in ass


# --------------------------------------------------------------------------- #
# Playlists CRUD
# --------------------------------------------------------------------------- #
def _playlist_row(r: asyncpg.Record) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "filter_ids": list(r["filter_ids"] or []),
        "strategy_id": r["strategy_id"],
        "filter_patterns": dict(r["filter_patterns"] or {}),
        "color": r["color"],
        "group_name": r["group_name"],
        "assignees": list(r["assignees"] or []),
        "created_by": r["created_by"],
        "created_at": _iso(r["created_at"]),
        "updated_at": _iso(r["updated_at"]),
    }


def _clean_patterns(v: Any, filter_ids: list[int]) -> dict[str, int]:
    """{"<filter_id>": <strategy_id>} — only filters actually in the playlist."""
    out: dict[str, int] = {}
    if not isinstance(v, dict):
        return out
    for k, s in v.items():
        try:
            fid, sid = int(k), int(s)
        except (TypeError, ValueError):
            continue
        if fid in filter_ids and sid > 0:
            out[str(fid)] = sid
    return out


def _clean_playlist(data: dict) -> dict:
    sid = data.get("strategy_id")
    fids = _clean_ids(data.get("filter_ids"))
    return {
        "name": (data.get("name") or "").strip(),
        "filter_ids": fids,
        "strategy_id": int(sid) if sid not in (None, "", 0) else None,
        "filter_patterns": _clean_patterns(data.get("filter_patterns"), fids),
        "color": (data.get("color") or None),
        "group_name": (data.get("group_name") or "").strip() or None,
        "assignees": _clean_emails(data.get("assignees")),
    }


async def list_playlists(conn: asyncpg.Connection) -> list[dict]:
    rows = await conn.fetch("SELECT * FROM crm.playlists ORDER BY lower(name)")
    return [_playlist_row(r) for r in rows]


async def get_playlist(conn: asyncpg.Connection, pid: int) -> dict | None:
    r = await conn.fetchrow("SELECT * FROM crm.playlists WHERE id=$1", pid)
    return _playlist_row(r) if r else None


async def create_playlist(conn: asyncpg.Connection, data: dict) -> dict:
    d = _clean_playlist(data)
    if not d["name"]:
        raise ValueError("playlist name is required")
    r = await conn.fetchrow(
        "INSERT INTO crm.playlists(name, filter_ids, strategy_id, filter_patterns, color, group_name, assignees, created_by) "
        "VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *",
        d["name"], d["filter_ids"], d["strategy_id"], d["filter_patterns"], d["color"],
        d["group_name"], d["assignees"], data.get("created_by"),
    )
    return _playlist_row(r)


async def update_playlist(conn: asyncpg.Connection, pid: int, data: dict) -> dict | None:
    d = _clean_playlist(data)
    if not d["name"]:
        raise ValueError("playlist name is required")
    r = await conn.fetchrow(
        "UPDATE crm.playlists SET name=$2, filter_ids=$3, strategy_id=$4, filter_patterns=$5, "
        "color=$6, group_name=$7, assignees=$8, updated_at=now() WHERE id=$1 RETURNING *",
        pid, d["name"], d["filter_ids"], d["strategy_id"], d["filter_patterns"], d["color"],
        d["group_name"], d["assignees"],
    )
    return _playlist_row(r) if r else None


async def delete_playlist(conn: asyncpg.Connection, pid: int) -> bool:
    res = await conn.execute("DELETE FROM crm.playlists WHERE id=$1", pid)
    return res.endswith(" 1")


# --------------------------------------------------------------------------- #
# Agenda plans CRUD
# --------------------------------------------------------------------------- #
def _plan_row(r: asyncpg.Record) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "playlist_ids": list(r["playlist_ids"] or []),
        "assignees": list(r["assignees"] or []),
        "created_by": r["created_by"],
        "created_at": _iso(r["created_at"]),
        "updated_at": _iso(r["updated_at"]),
    }


def _clean_plan(data: dict) -> dict:
    return {
        "name": (data.get("name") or "").strip(),
        "playlist_ids": _clean_ids(data.get("playlist_ids")),
        "assignees": _clean_emails(data.get("assignees")),
    }


async def list_plans(conn: asyncpg.Connection) -> list[dict]:
    rows = await conn.fetch("SELECT * FROM crm.agenda_plans ORDER BY lower(name)")
    return [_plan_row(r) for r in rows]


async def create_plan(conn: asyncpg.Connection, data: dict) -> dict:
    d = _clean_plan(data)
    if not d["name"]:
        raise ValueError("agenda name is required")
    r = await conn.fetchrow(
        "INSERT INTO crm.agenda_plans(name, playlist_ids, assignees, created_by) "
        "VALUES($1,$2,$3,$4) RETURNING *",
        d["name"], d["playlist_ids"], d["assignees"], data.get("created_by"),
    )
    return _plan_row(r)


async def update_plan(conn: asyncpg.Connection, pid: int, data: dict) -> dict | None:
    d = _clean_plan(data)
    if not d["name"]:
        raise ValueError("agenda name is required")
    r = await conn.fetchrow(
        "UPDATE crm.agenda_plans SET name=$2, playlist_ids=$3, assignees=$4, updated_at=now() "
        "WHERE id=$1 RETURNING *",
        pid, d["name"], d["playlist_ids"], d["assignees"],
    )
    return _plan_row(r) if r else None


async def delete_plan(conn: asyncpg.Connection, pid: int) -> bool:
    res = await conn.execute("DELETE FROM crm.agenda_plans WHERE id=$1", pid)
    return res.endswith(" 1")


async def plan_exists(conn: asyncpg.Connection, pid: int) -> bool:
    return bool(await conn.fetchval("SELECT 1 FROM crm.agenda_plans WHERE id=$1", pid))


# --------------------------------------------------------------------------- #
# Weekly schedule grid (crm.agenda_schedule) — the "Assigned Agendas" tab.
# One agenda plan per (week_start, member, weekday). Planning board only.
# --------------------------------------------------------------------------- #
def _schedule_row(r: asyncpg.Record) -> dict:
    return {
        "week_start": r["week_start"].isoformat(),
        "member_email": r["member_email"],
        "member_name": r["member_name"],
        "day": r["day"],
        "plan_id": r["plan_id"],
    }


async def list_schedule(conn: asyncpg.Connection, week_start: date) -> list[dict]:
    rows = await conn.fetch(
        "SELECT week_start, member_email, member_name, day, plan_id "
        "FROM crm.agenda_schedule WHERE week_start=$1 ORDER BY lower(member_name), day",
        week_start,
    )
    return [_schedule_row(r) for r in rows]


async def set_schedule_cell(
    conn: asyncpg.Connection, *, week_start: date, member_email: str,
    member_name: str | None, day: int, plan_id: int, created_by: str | None,
) -> None:
    await conn.execute(
        """
        INSERT INTO crm.agenda_schedule(week_start, member_email, member_name, day, plan_id, created_by)
        VALUES ($1,$2,$3,$4,$5,$6)
        ON CONFLICT (week_start, member_email, day) DO UPDATE
            SET plan_id = EXCLUDED.plan_id, member_name = EXCLUDED.member_name, updated_at = now()
        """,
        week_start, member_email, member_name, day, plan_id, created_by,
    )


async def clear_schedule_cell(
    conn: asyncpg.Connection, *, week_start: date, member_email: str, day: int,
) -> None:
    await conn.execute(
        "DELETE FROM crm.agenda_schedule WHERE week_start=$1 AND member_email=$2 AND day=$3",
        week_start, member_email, day,
    )


async def copy_schedule_week(
    conn: asyncpg.Connection, *, from_week: date, to_week: date, created_by: str | None,
) -> int:
    """Replace the target week with a copy of the source week's grid (atomic)."""
    async with conn.transaction():
        await conn.execute("DELETE FROM crm.agenda_schedule WHERE week_start=$1", to_week)
        res = await conn.execute(
            """
            INSERT INTO crm.agenda_schedule(week_start, member_email, member_name, day, plan_id, created_by)
            SELECT $2, member_email, member_name, day, plan_id, $3
            FROM crm.agenda_schedule WHERE week_start=$1
            """,
            from_week, to_week, created_by,
        )
    tail = res.split()[-1]
    return int(tail) if tail.isdigit() else 0


# --------------------------------------------------------------------------- #
# Live resolution — playlist -> fresh lead ids (filter order, deduped)
# --------------------------------------------------------------------------- #
async def resolve_playlist(
    conn: asyncpg.Connection, playlist: dict, universe: list[dict], today: date,
) -> tuple[list[int], dict[str, int]]:
    """Union the playlist's filters over the lead universe, preserving filter
    order (all of filter 1's matches, then filter 2's new ones, ...).

    Returns (ordered lead ids, {"<lead_id>": <strategy_id>}) — each lead gets
    the pattern of the FIRST filter that matched it: its `filter_patterns`
    override when set, else the playlist-level strategy_id. Leads stay out of
    the map entirely when neither yields a pattern (manual dialing)."""
    fids = playlist.get("filter_ids") or []
    if not fids:
        return [], {}
    rows = await conn.fetch("SELECT id, filter FROM crm.agendas WHERE id = ANY($1::bigint[])", fids)
    filt_by_id = {r["id"]: (r["filter"] or {}) for r in rows}
    overrides = playlist.get("filter_patterns") or {}
    default_sid = playlist.get("strategy_id")
    seen: set[int] = set()
    out: list[int] = []
    strats: dict[str, int] = {}
    for fid in fids:
        filt = filt_by_id.get(fid)
        if filt is None:
            continue
        sid = overrides.get(str(fid)) or default_sid
        for lead in universe:
            lid = lead.get("podio_item_id")
            if lid in seen:
                continue
            if agendas.matches(lead, filt, today):
                seen.add(lid)
                out.append(lid)
                if sid:
                    strats[str(lid)] = int(sid)
    return out, strats


# --------------------------------------------------------------------------- #
# One-time migration: legacy filter+strategy rows -> wrapping playlists.
# Runs at startup; the empty-table guard makes it idempotent.
# --------------------------------------------------------------------------- #
async def migrate_legacy_agendas(conn: asyncpg.Connection) -> int:
    n = await conn.fetchval("SELECT count(*) FROM crm.playlists")
    if n:
        return 0
    rows = await conn.fetch("SELECT * FROM crm.agendas ORDER BY id")
    created = 0
    for r in rows:
        await conn.execute(
            "INSERT INTO crm.playlists(name, filter_ids, strategy_id, color, group_name, created_by) "
            "VALUES($1,$2,$3,$4,$5,$6)",
            r["name"], [r["id"]], r["strategy_id"], r["color"], r["group_name"], r["created_by"],
        )
        created += 1
    return created
