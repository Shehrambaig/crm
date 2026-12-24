"""Team dashboard + in-CRM chat.

Presence merges the crm.team_members roster with the live presence store, so
the wall shows the whole team — online or not. Metrics aggregate today's (ET)
calling activity per agent from crm.call_logs + crm.dispositions, plus a 7-day
dial trend for sparklines. Chat is one team channel in crm.chat_messages,
pushed live over the existing SSE broadcaster; @mentions fire the same bell
notifications task assignment uses (tasks.notify).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel

from app import auth, presence, tasks
from app.db import pool
from app.realtime import broadcaster

router = APIRouter()
COOKIE = "crm_session"
ET = ZoneInfo("America/New_York")


def _user(crm_session: str | None) -> dict:
    u = auth.verify_jwt(crm_session)
    if not u:
        raise HTTPException(401, "sign in")
    return u


def _et_midnight_utc(days_back: int = 0) -> datetime:
    now = datetime.now(ET)
    d = (now - timedelta(days=days_back)).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.astimezone(timezone.utc)


async def _roster(conn) -> list[dict]:
    """Everyone who should appear on the wall / be @-mentionable: the Podio
    Team Members roster UNION agent_phone_prefs (same additive rule as inbound)."""
    rows = await conn.fetch(
        """
        SELECT lower(tm.email) AS email, max(tm.name) AS name
          FROM crm.team_members tm
         WHERE tm.email IS NOT NULL AND tm.email <> ''
         GROUP BY lower(tm.email)
        UNION
        SELECT lower(p.email) AS email, NULL AS name
          FROM crm.agent_phone_prefs p
         WHERE p.email IS NOT NULL AND p.email <> ''
           AND NOT EXISTS (SELECT 1 FROM crm.team_members tm WHERE lower(tm.email) = lower(p.email))
        """
    )
    return [{"email": r["email"], "name": r["name"] or r["email"].split("@")[0].title()} for r in rows]


# ------------------------------------------------------------------ presence --

@router.get("/api/team/presence")
async def team_presence(crm_session: str | None = Cookie(default=None)) -> dict:
    _user(crm_session)
    async with pool().acquire() as conn:
        roster = await _roster(conn)
    live = presence.snapshot()
    seen: set[str] = set()
    agents: list[dict] = []
    for m in roster:
        a = live.get(m["email"]) or {
            "email": m["email"], "name": m["name"], "status": "Available",
            "since": None, "online": False,
        }
        if not live.get(m["email"]):
            a = dict(a)
        a["name"] = a.get("name") or m["name"]
        agents.append(a)
        seen.add(m["email"])
    # sessions that aren't on the Podio roster (e.g. info@) still show up
    for k, a in live.items():
        if k not in seen:
            agents.append(a)
    agents.sort(key=lambda a: (not a["online"], a["name"].lower()))
    return {"agents": agents}


@router.get("/api/team/avatar/{email}")
async def team_avatar(email: str, crm_session: str | None = Cookie(default=None)) -> Response:
    """A teammate's profile photo (Podio, cached in crm.team_members by
    scripts/pull_avatars.py). 404 → the UI falls back to the monogram."""
    _user(crm_session)
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT avatar, avatar_mime FROM crm.team_members "
            "WHERE lower(email) = lower($1) AND avatar IS NOT NULL LIMIT 1",
            email,
        )
    if not row:
        raise HTTPException(404, "no avatar")
    return Response(
        content=bytes(row["avatar"]),
        media_type=row["avatar_mime"] or "image/png",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ------------------------------------------------------------------- metrics --

@router.get("/api/team/metrics")
async def team_metrics(crm_session: str | None = Cookie(default=None)) -> dict:
    _user(crm_session)
    today = _et_midnight_utc()
    week = _et_midnight_utc(6)
    async with pool().acquire() as conn:
        calls = await conn.fetch(
            """
            SELECT lower(agent) AS agent,
                   count(*) FILTER (WHERE direction <> 'inbound')                                          AS dials,
                   count(*) FILTER (WHERE direction <> 'inbound' AND coalesce(duration_secs,0) >= 30)      AS connects,
                   coalesce(sum(duration_secs), 0)                                                         AS talk_secs,
                   count(*) FILTER (WHERE direction = 'inbound')                                           AS inbound
              FROM crm.call_logs
             WHERE created_at >= $1 AND agent IS NOT NULL AND agent <> ''
               AND COALESCE(direction, '') <> 'recording-segment'  -- an extra recording piece is not a dial
             GROUP BY lower(agent)
            """,
            today,
        )
        dispos = await conn.fetch(
            "SELECT lower(agent) AS agent, count(*) AS n FROM crm.dispositions "
            "WHERE created_at >= $1 AND agent IS NOT NULL AND agent <> '' GROUP BY lower(agent)",
            today,
        )
        trend = await conn.fetch(
            """
            SELECT lower(agent) AS agent, (created_at AT TIME ZONE 'America/New_York')::date AS day,
                   count(*) FILTER (WHERE direction <> 'inbound') AS dials
              FROM crm.call_logs
             WHERE created_at >= $1 AND agent IS NOT NULL AND agent <> ''
               AND COALESCE(direction, '') <> 'recording-segment'  -- an extra recording piece is not a dial
             GROUP BY 1, 2
            """,
            week,
        )
    per: dict[str, dict] = {}
    for r in calls:
        per[r["agent"]] = {
            "dials": r["dials"], "connects": r["connects"],
            "talk_secs": int(r["talk_secs"]), "inbound": r["inbound"], "dispositions": 0,
        }
    for r in dispos:
        per.setdefault(r["agent"], {"dials": 0, "connects": 0, "talk_secs": 0, "inbound": 0, "dispositions": 0})
        per[r["agent"]]["dispositions"] = r["n"]
    days = [(datetime.now(ET) - timedelta(days=i)).date() for i in range(6, -1, -1)]
    trends: dict[str, list[int]] = {}
    for r in trend:
        t = trends.setdefault(r["agent"], [0] * 7)
        if r["day"] in days:
            t[days.index(r["day"])] = r["dials"]
    totals = {
        "dials": sum(a["dials"] for a in per.values()),
        "connects": sum(a["connects"] for a in per.values()),
        "talk_secs": sum(a["talk_secs"] for a in per.values()),
        "dispositions": sum(a["dispositions"] for a in per.values()),
        "inbound": sum(a["inbound"] for a in per.values()),
    }
    return {"totals": totals, "agents": per, "trends": trends}


# ---------------------------------------------------------------------- chat --

def _msg_row(r) -> dict:
    return {
        "id": r["id"], "author_email": r["author_email"], "author_name": r["author_name"],
        "body": r["body"], "mentions": list(r["mentions"] or []),
        "created_at": r["created_at"].isoformat(),
    }


class ChatIn(BaseModel):
    body: str


class ReadIn(BaseModel):
    last_id: int


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@router.get("/api/chat/messages")
async def chat_messages(
    limit: int = 60, before_id: int | None = None,
    q: str | None = None, since: str | None = None,
    crm_session: str | None = Cookie(default=None),
) -> dict:
    """Team chat history. Optional filters: `q` (case-insensitive body search) and
    `since` (YYYY-MM-DD, messages on/after that date) — both run server-side so the
    chat-rail filter searches all stored history, not just the loaded window."""
    u = _user(crm_session)
    email = (u.get("email") or "").lower()
    limit = max(1, min(200, limit))
    clauses: list[str] = []
    args: list = []
    if before_id:
        args.append(before_id)
        clauses.append(f"id < ${len(args)}")
    if q and q.strip():
        args.append(f"%{q.strip()}%")
        clauses.append(f"body ILIKE ${len(args)}")
    if since and _DATE_RE.match(since):
        args.append(since)
        clauses.append(f"created_at >= ${len(args)}::date")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    args.append(limit)
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM crm.chat_messages{where} ORDER BY id DESC LIMIT ${len(args)}", *args
        )
        last_read = await conn.fetchval(
            "SELECT last_read_id FROM crm.chat_reads WHERE email = $1", email
        )
        roster = await _roster(conn)
    return {
        "messages": [_msg_row(r) for r in reversed(rows)],
        "last_read_id": last_read or 0,
        "roster": roster,
    }


@router.post("/api/chat/messages")
async def chat_send(body: ChatIn, crm_session: str | None = Cookie(default=None)) -> dict:
    u = _user(crm_session)
    text = body.body.strip()
    if not text:
        raise HTTPException(400, "empty message")
    if len(text) > 4000:
        raise HTTPException(413, "message too long")
    author_email = (u.get("email") or "").lower()
    author_name = u.get("name") or author_email.split("@")[0].title()
    async with pool().acquire() as conn:
        roster = await _roster(conn)
        # @mention parsing: "@First" or "@First Last" (case-insensitive) against
        # the roster. First-name-only matches only when it's unambiguous.
        mentioned: list[dict] = []
        low = text.lower()
        for m in roster:
            full = m["name"].lower()
            first = full.split(" ")[0]
            if f"@{full}" in low:
                mentioned.append(m)
            elif re.search(rf"@{re.escape(first)}\b", low):
                if sum(1 for x in roster if x["name"].lower().split(" ")[0] == first) == 1:
                    mentioned.append(m)
        names = sorted({m["name"] for m in mentioned})
        r = await conn.fetchrow(
            "INSERT INTO crm.chat_messages(author_email, author_name, body, mentions) "
            "VALUES($1,$2,$3,$4) RETURNING *",
            author_email, author_name, text, names,
        )
        row = _msg_row(r)
        for m in mentioned:
            if m["email"] == author_email:
                continue  # self-mentions don't need a bell
            await tasks.notify(conn, m["name"], "chat_mention", {
                "from": author_name,
                "snippet": text[:140],
                "message_id": row["id"],
            })
    broadcaster.publish({"event": "chat", "message": row})
    return {"ok": True, "message": row}


@router.post("/api/chat/read")
async def chat_read(body: ReadIn, crm_session: str | None = Cookie(default=None)) -> dict:
    u = _user(crm_session)
    email = (u.get("email") or "").lower()
    async with pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO crm.chat_reads(email, last_read_id) VALUES($1, $2)
            ON CONFLICT (email) DO UPDATE
                SET last_read_id = greatest(crm.chat_reads.last_read_id, EXCLUDED.last_read_id),
                    updated_at = now()
            """,
            email, body.last_id,
        )
    return {"ok": True}
