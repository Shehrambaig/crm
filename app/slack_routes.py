"""Slack bridge HTTP routes.

  GET  /api/slack/status            -> is the current agent connected?
  GET  /api/slack/oauth/start       -> redirect the agent to Slack to connect (signed state)
  GET  /api/slack/oauth/callback    -> Slack returns here; exchange + store the user token
  POST /api/slack/oauth/disconnect  -> forget the agent's token
  GET  /api/slack/channels          -> channels the agent can post to (their token)
  GET  /api/slack/messages          -> recent bridged messages (optionally one channel)
  POST /api/slack/send              -> post to a channel AS the agent (their token)
  POST /api/slack/events            -> Slack Events API (SESSION-EXEMPT; verifies X-Slack-Signature)

Everything except /events runs behind the normal session gate (the agent's browser
carries the CRM cookie). /events is called by Slack's servers with no cookie, so it
is listed in main.py's _OPEN_EXACT and authenticates via the Slack request signature.
"""
from __future__ import annotations

import json
import re

from fastapi import APIRouter, Cookie, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from app import auth, slack_bridge
from app.config import get_settings
from app.db import pool
from app.realtime import broadcaster

router = APIRouter()
COOKIE = "crm_session"


def _user(crm_session: str | None) -> dict:
    u = auth.verify_jwt(crm_session)
    if not u:
        raise HTTPException(401, "sign in")
    return u


def _email(u: dict) -> str:
    return (u.get("email") or "").lower()


def _redirect_uri(request: Request) -> str:
    s = get_settings()
    if s.slack_redirect_uri:
        return s.slack_redirect_uri
    return str(request.base_url).rstrip("/") + "/api/slack/oauth/callback"


def _msg_row(r) -> dict:
    return {
        "id": r["id"], "channel_id": r["channel_id"], "channel_name": r["channel_name"],
        "slack_ts": r["slack_ts"], "thread_ts": r["thread_ts"],
        "slack_user_id": r["slack_user_id"], "author_name": r["author_name"],
        "author_email": r["author_email"], "body": r["body"], "direction": r["direction"],
        "created_at": r["created_at"].isoformat(),
    }


# --------------------------------------------------------------------------- #
# connection status + OAuth
# --------------------------------------------------------------------------- #
@router.get("/api/slack/status")
async def slack_status(crm_session: str | None = Cookie(default=None)) -> dict:
    u = _user(crm_session)
    if not slack_bridge.is_configured():
        return {"configured": False, "connected": False}
    async with pool().acquire() as conn:
        st = await slack_bridge.account_status(conn, _email(u))
    return {"configured": True, **st}


@router.get("/api/slack/oauth/start")
async def slack_oauth_start(request: Request, crm_session: str | None = Cookie(default=None)):
    u = _user(crm_session)
    if not slack_bridge.is_configured():
        raise HTTPException(503, "Slack bridge not configured")
    state = slack_bridge.sign_state(_email(u))
    return RedirectResponse(slack_bridge.authorize_url(_redirect_uri(request), state))


@router.get("/api/slack/oauth/callback")
async def slack_oauth_callback(request: Request, code: str | None = None,
                               state: str | None = None, error: str | None = None,
                               crm_session: str | None = Cookie(default=None)):
    u = _user(crm_session)
    s = get_settings()
    app_url = s.crm_app_url
    if error or not code or not state:
        return RedirectResponse(f"{app_url}/?slack=error")
    # State binds this callback to the agent who started it (CSRF + identity).
    state_email = slack_bridge.verify_state(state)
    if not state_email or state_email != _email(u):
        return RedirectResponse(f"{app_url}/?slack=error")
    try:
        oauth = await slack_bridge.exchange_code(code, _redirect_uri(request))
        async with pool().acquire() as conn:
            await slack_bridge.save_account(conn, _email(u), oauth)
    except Exception:
        return RedirectResponse(f"{app_url}/?slack=error")
    return RedirectResponse(f"{app_url}/?slack=connected")


@router.post("/api/slack/oauth/disconnect")
async def slack_disconnect(crm_session: str | None = Cookie(default=None)) -> dict:
    u = _user(crm_session)
    async with pool().acquire() as conn:
        await slack_bridge.disconnect(conn, _email(u))
    return {"ok": True}


# --------------------------------------------------------------------------- #
# channels + messages + send
# --------------------------------------------------------------------------- #
@router.get("/api/slack/channels")
async def slack_channels(crm_session: str | None = Cookie(default=None)) -> dict:
    u = _user(crm_session)
    async with pool().acquire() as conn:
        token = await slack_bridge.get_token(conn, _email(u))
    if not token:
        raise HTTPException(409, "connect Slack first")
    try:
        chans = await slack_bridge.list_channels(token)
    except slack_bridge.SlackBridgeError as e:
        raise HTTPException(502, str(e))
    return {"channels": chans}


@router.get("/api/slack/messages")
async def slack_messages(channel: str | None = None, limit: int = 60,
                         before_id: int | None = None,
                         q: str | None = None, since: str | None = None,
                         crm_session: str | None = Cookie(default=None)) -> dict:
    """Bridged Slack messages. Optional `q` (body search) and `since` (YYYY-MM-DD)
    filters run server-side, same as the team-chat endpoint."""
    _user(crm_session)
    limit = max(1, min(200, limit))
    async with pool().acquire() as conn:
        clauses, args = [], []
        if channel:
            args.append(channel)
            clauses.append(f"channel_id = ${len(args)}")
        if before_id:
            args.append(before_id)
            clauses.append(f"id < ${len(args)}")
        if q and q.strip():
            args.append(f"%{q.strip()}%")
            clauses.append(f"body ILIKE ${len(args)}")
        if since and re.match(r"^\d{4}-\d{2}-\d{2}$", since):
            args.append(since)
            clauses.append(f"created_at >= ${len(args)}::date")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(limit)
        rows = await conn.fetch(
            f"SELECT * FROM crm.slack_channel_messages{where} ORDER BY id DESC LIMIT ${len(args)}",
            *args,
        )
    return {"messages": [_msg_row(r) for r in reversed(rows)]}


class SendIn(BaseModel):
    channel: str
    text: str
    thread_ts: str | None = None


@router.post("/api/slack/send")
async def slack_send(body: SendIn, crm_session: str | None = Cookie(default=None)) -> dict:
    u = _user(crm_session)
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "empty message")
    if len(text) > 4000:
        raise HTTPException(413, "message too long")
    email = _email(u)
    async with pool().acquire() as conn:
        token = await slack_bridge.get_token(conn, email)
        if not token:
            raise HTTPException(409, "connect Slack first")
        try:
            sent = await slack_bridge.post_message(token, body.channel, text, body.thread_ts)
        except slack_bridge.SlackBridgeError as e:
            raise HTTPException(502, str(e))
        # Record our own send so Slack redelivering it as an event is a no-op
        # (echo-loop guard = the UNIQUE(channel_id, slack_ts) constraint).
        row = await conn.fetchrow(
            """
            INSERT INTO crm.slack_channel_messages
                (channel_id, slack_ts, thread_ts, slack_user_id, author_name, author_email, body, direction)
            VALUES ($1,$2,$3,$4,$5,$6,$7,'out')
            ON CONFLICT (channel_id, slack_ts) DO UPDATE SET
                direction='out', author_email=EXCLUDED.author_email, author_name=EXCLUDED.author_name
            RETURNING *
            """,
            body.channel, sent["ts"], body.thread_ts, None,
            u.get("name"), email, text,
        )
        out = _msg_row(row)
    broadcaster.publish({"event": "slack", "message": out})
    return {"ok": True, "message": out}


# --------------------------------------------------------------------------- #
# inbound Events API (session-exempt; Slack-signed)
# --------------------------------------------------------------------------- #
@router.post("/api/slack/events")
async def slack_events(request: Request) -> JSONResponse:
    raw = await request.body()
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "bad json")

    # URL-verification handshake: Slack sends this when you save the Request URL, to
    # prove you own the endpoint. It carries no data and has no side effect, so we
    # answer it BEFORE signature verification — the URL then verifies even while the
    # signing secret is still being wired up. Real events (below) ARE signature-checked.
    if data.get("type") == "url_verification":
        return JSONResponse({"challenge": data.get("challenge")})

    s = get_settings()
    ok = slack_bridge.verify_signature(
        s.slack_signing_secret,
        request.headers.get("X-Slack-Request-Timestamp"),
        request.headers.get("X-Slack-Signature"),
        raw,
    )
    if not ok:
        raise HTTPException(403, "bad slack signature")

    if data.get("type") == "event_callback":
        parsed = slack_bridge.parse_message_event(data.get("event") or {})
        if parsed and slack_bridge.channel_allowed(parsed["channel_id"]):
            async with pool().acquire() as conn:
                email, name = await slack_bridge.map_slack_user(conn, parsed["slack_user_id"])
                row = await conn.fetchrow(
                    """
                    INSERT INTO crm.slack_channel_messages
                        (channel_id, channel_name, slack_ts, thread_ts, slack_user_id,
                         author_name, author_email, body, direction)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'in')
                    ON CONFLICT (channel_id, slack_ts) DO NOTHING
                    RETURNING *
                    """,
                    parsed["channel_id"], (data.get("event") or {}).get("channel_name"),
                    parsed["slack_ts"], parsed["thread_ts"], parsed["slack_user_id"],
                    name, email, parsed["body"],
                )
            if row:  # None => duplicate (our own echo or a Slack retry) => don't re-broadcast
                broadcaster.publish({"event": "slack", "message": _msg_row(row)})

    # Always 200 fast — Slack retries on timeout/non-2xx.
    return JSONResponse({"ok": True})
