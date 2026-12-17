"""Manager-assigned call tasks + in-app notifications.

A task = a lead list + dial strategy handed to an agent from the Leads page.
The assignee is notified (crm.notifications row + live SSE event); opening the
notification loads the leads into the Power Dialer. Every disposition by the
assignee marks that lead worked; when all leads are worked the task completes
and the creator is notified the same way.

Store-layer functions take an asyncpg.Connection (same convention as strategy.py);
route handlers in main.py own pooling, auth and SSE publishing.
"""
from __future__ import annotations

from typing import Any

import asyncpg

from .realtime import broadcaster


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


def _task_row(r: asyncpg.Record) -> dict:
    lead_ids = list(r["lead_ids"] or [])
    worked = list(r["worked_ids"] or [])
    return {
        "id": r["id"],
        "name": r["name"],
        "strategy_id": r["strategy_id"],
        "lead_strategies": dict(r["lead_strategies"] or {}),
        "assignee": r["assignee"],
        "created_by": r["created_by"],
        "lead_ids": lead_ids,
        "worked_ids": worked,
        "lead_count": len(lead_ids),
        "worked_count": len(worked),
        "status": r["status"],
        "created_at": _iso(r["created_at"]),
        "completed_at": _iso(r["completed_at"]),
    }


def _notif_row(r: asyncpg.Record) -> dict:
    return {
        "id": r["id"],
        "user_name": r["user_name"],
        "kind": r["kind"],
        "payload": r["payload"] or {},
        "read_at": _iso(r["read_at"]),
        "created_at": _iso(r["created_at"]),
    }


async def create_task(
    conn: asyncpg.Connection, *, name: str, strategy_id: int | None,
    assignee: str, created_by: str, lead_ids: list[int],
    lead_strategies: dict[str, int] | None = None,
) -> dict:
    r = await conn.fetchrow(
        "INSERT INTO crm.tasks(name, strategy_id, assignee, created_by, lead_ids, lead_strategies) "
        "VALUES($1,$2,$3,$4,$5,$6) RETURNING *",
        name, strategy_id, assignee, created_by, list(dict.fromkeys(lead_ids)),
        lead_strategies or {},
    )
    return _task_row(r)


async def get_task(conn: asyncpg.Connection, tid: int) -> dict | None:
    r = await conn.fetchrow("SELECT * FROM crm.tasks WHERE id=$1", tid)
    return _task_row(r) if r else None


async def list_for(conn: asyncpg.Connection, user_name: str) -> list[dict]:
    """Tasks assigned to me + tasks I created, newest first."""
    rows = await conn.fetch(
        "SELECT * FROM crm.tasks WHERE lower(assignee)=lower($1) OR lower(created_by)=lower($1) "
        "ORDER BY created_at DESC LIMIT 200",
        user_name,
    )
    return [_task_row(r) for r in rows]


async def mark_lead_worked(conn: asyncpg.Connection, podio_item_id: int, agent: str | None) -> list[dict]:
    """Called after a disposition is persisted. Adds the lead to worked_ids on every
    open task assigned to this agent that contains it; returns the tasks that just
    completed (so the caller can notify their creators)."""
    if not agent:
        return []
    rows = await conn.fetch(
        "UPDATE crm.tasks SET worked_ids = worked_ids || $2::bigint "
        "WHERE status='open' AND lower(assignee)=lower($1) "
        "AND $2 = ANY(lead_ids) AND NOT ($2 = ANY(worked_ids)) RETURNING *",
        agent, podio_item_id,
    )
    completed: list[dict] = []
    for r in rows:
        remaining = set(r["lead_ids"]) - set(r["worked_ids"])
        if not remaining:
            done = await conn.fetchrow(
                "UPDATE crm.tasks SET status='completed', completed_at=now() "
                "WHERE id=$1 AND status='open' RETURNING *",
                r["id"],
            )
            if done:
                completed.append(_task_row(done))
    return completed


async def notify(conn: asyncpg.Connection, user_name: str, kind: str, payload: dict) -> dict:
    """Persist a notification and push it live over SSE to any open session."""
    r = await conn.fetchrow(
        "INSERT INTO crm.notifications(user_name, kind, payload) VALUES($1,$2,$3) RETURNING *",
        user_name, kind, payload,
    )
    row = _notif_row(r)
    broadcaster.publish({"event": "notification", "user": user_name, "notification": row})
    return row


async def list_notifications(conn: asyncpg.Connection, user_name: str, limit: int = 50) -> list[dict]:
    rows = await conn.fetch(
        "SELECT * FROM crm.notifications WHERE lower(user_name)=lower($1) "
        "ORDER BY created_at DESC LIMIT $2",
        user_name, limit,
    )
    return [_notif_row(r) for r in rows]


async def mark_read(conn: asyncpg.Connection, user_name: str, ids: list[int]) -> int:
    if not ids:
        return 0
    res = await conn.execute(
        "UPDATE crm.notifications SET read_at=now() "
        "WHERE lower(user_name)=lower($1) AND id = ANY($2::bigint[]) AND read_at IS NULL",
        user_name, ids,
    )
    try:
        return int(res.split()[-1])
    except (ValueError, IndexError):
        return 0
