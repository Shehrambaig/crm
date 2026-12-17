"""Slack bridge — a per-agent Slack client surface inside the CRM.

Design (decided with the user):
  * NATIVE identity — replies post as the real agent's Slack account, not a bot.
    That means each agent connects their own Slack once (OAuth user token), and
    outbound messages use *their* token. No bot posts on anyone's behalf.
  * Channels only (no DMs).
  * Bidirectional — inbound channel messages stream into the CRM (Events API),
    outbound replies from the CRM land back in the right channel.

This module is the engine: OAuth, an encrypted-at-rest token store, Slack request
signature verification, send-as-user, and inbound message parsing + the echo-loop
guard. HTTP routes live in app/slack_routes.py.

Uses a DEDICATED CRM Slack app (SLACK_CLIENT_ID / SLACK_CLIENT_SECRET /
SLACK_SIGNING_SECRET) — separate from the shared Scout/Sentry bot in app/slack.py,
so enabling OAuth + event subscriptions here can't disturb the other projects.

SECURITY: crm.slack_accounts holds each agent's Slack *user* token — a credential
that can post as that person anywhere in their workspace. Tokens are encrypted at
rest with Fernet (key derived from CRM_JWT_SECRET); only decrypted in-process to
post. A "disconnect" path deletes the row.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from urllib.parse import urlencode

import asyncpg
import httpx
from cryptography.fernet import Fernet, InvalidToken
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from app.config import get_settings

# User-token scopes the CRM needs: read channel history + list channels + post AS
# the agent. These are `user_scope` (not bot scope) — that is what makes messages
# appear natively as the person.
USER_SCOPES = "channels:history,channels:read,groups:history,groups:read,chat:write"

# Message subtypes we never bridge (joins/leaves, edits, bot posts, our own echoes).
_SKIP_SUBTYPES = {
    "bot_message", "message_changed", "message_deleted", "channel_join",
    "channel_leave", "channel_topic", "channel_purpose", "channel_name",
    "thread_broadcast", "tombstone",
}

_STATE_TTL = 600  # OAuth state validity (seconds)


class SlackBridgeError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# config / crypto
# --------------------------------------------------------------------------- #
def is_configured() -> bool:
    s = get_settings()
    return bool(s.slack_client_id and s.slack_client_secret and s.slack_signing_secret)


def _secret() -> str:
    s = get_settings()
    return s.crm_jwt_secret or s.podio_client_secret or ""


def _fernet() -> Fernet:
    # Derive a valid 32-byte urlsafe Fernet key from the app secret.
    key = base64.urlsafe_b64encode(hashlib.sha256(_secret().encode()).digest())
    return Fernet(key)


def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def decrypt_token(enc: str) -> str:
    try:
        return _fernet().decrypt(enc.encode()).decode()
    except InvalidToken as e:  # secret rotated / corrupt row
        raise SlackBridgeError("stored Slack token could not be decrypted") from e


# --------------------------------------------------------------------------- #
# OAuth state (CSRF): signed email|exp, so the callback can't be forged/replayed
# --------------------------------------------------------------------------- #
def sign_state(email: str) -> str:
    exp = str(int(time.time()) + _STATE_TTL)
    payload = f"{email}|{exp}"
    sig = hmac.new(_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    raw = f"{payload}|{sig}".encode()
    return base64.urlsafe_b64encode(raw).decode()


def verify_state(state: str) -> str | None:
    """Return the email the state was minted for, or None if invalid/expired."""
    try:
        raw = base64.urlsafe_b64decode(state.encode()).decode()
        email, exp, sig = raw.rsplit("|", 2)
    except Exception:
        return None
    if not exp.isdigit() or int(exp) < time.time():
        return None
    expected = hmac.new(_secret().encode(), f"{email}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, sig):
        return None
    return email


def authorize_url(redirect_uri: str, state: str) -> str:
    s = get_settings()
    q = urlencode({
        "client_id": s.slack_client_id or "",
        "user_scope": USER_SCOPES,
        "redirect_uri": redirect_uri,
        "state": state,
    })
    return f"https://slack.com/oauth/v2/authorize?{q}"


async def exchange_code(code: str, redirect_uri: str) -> dict:
    """Exchange the OAuth code for a user token (oauth.v2.access)."""
    s = get_settings()
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(
            "https://slack.com/api/oauth.v2.access",
            data={
                "client_id": s.slack_client_id,
                "client_secret": s.slack_client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
    r.raise_for_status()
    d = r.json()
    if not d.get("ok"):
        raise SlackBridgeError(f"slack oauth failed: {d.get('error', 'unknown')}")
    return d


# --------------------------------------------------------------------------- #
# request signature verification (inbound Events API)
# --------------------------------------------------------------------------- #
def verify_signature(signing_secret: str | None, timestamp: str | None,
                     signature: str | None, body: bytes) -> bool:
    """Slack v0 request signing. Fails closed: no secret / missing header / stale
    timestamp (>5 min, replay) / mismatch all return False."""
    if not signing_secret or not timestamp or not signature:
        return False
    if not timestamp.lstrip("-").isdigit() or abs(time.time() - int(timestamp)) > 60 * 5:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(signing_secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


# --------------------------------------------------------------------------- #
# inbound event parsing + echo/loop guard
# --------------------------------------------------------------------------- #
def parse_message_event(event: dict) -> dict | None:
    """Turn a Slack `message` event into a row to store, or None to skip.

    Skips non-messages, edits/deletes/joins, bot posts, and anything without text.
    (The echo of our OWN outbound send is dropped later by the UNIQUE(channel,ts)
    constraint — we record our sends' ts, so Slack redelivering them is a no-op.)
    """
    if not isinstance(event, dict) or event.get("type") != "message":
        return None
    if event.get("subtype") in _SKIP_SUBTYPES:
        return None
    if event.get("bot_id"):  # posted by a bot/app, not a human
        return None
    ts = event.get("ts")
    channel = event.get("channel")
    text = (event.get("text") or "").strip()
    if not ts or not channel or not text:
        return None
    return {
        "channel_id": channel,
        "slack_ts": ts,
        "thread_ts": event.get("thread_ts"),
        "slack_user_id": event.get("user"),
        "body": text,
    }


def channel_allowed(channel_id: str) -> bool:
    """If CRM_SLACK_BRIDGE_CHANNELS is set, only those channel IDs are surfaced;
    empty = surface every channel the app receives events for."""
    raw = (get_settings().slack_bridge_channels or "").strip()
    if not raw:
        return True
    allow = {c.strip() for c in raw.split(",") if c.strip()}
    return channel_id in allow


# --------------------------------------------------------------------------- #
# Slack Web API calls (per-agent user token) — sync SDK wrapped off the loop
# --------------------------------------------------------------------------- #
async def post_message(token: str, channel: str, text: str, thread_ts: str | None = None) -> dict:
    import asyncio
    client = WebClient(token=token)
    try:
        resp = await asyncio.to_thread(
            lambda: client.chat_postMessage(
                channel=channel, text=text, thread_ts=thread_ts,
                unfurl_links=False, unfurl_media=False,
            )
        )
        return {"ts": resp.get("ts"), "channel": resp.get("channel")}
    except SlackApiError as e:
        err = e.response.get("error") if getattr(e, "response", None) else str(e)
        raise SlackBridgeError(str(err)[:200])


async def list_channels(token: str) -> list[dict]:
    import asyncio
    client = WebClient(token=token)
    try:
        resp = await asyncio.to_thread(
            lambda: client.conversations_list(
                types="public_channel,private_channel", exclude_archived=True, limit=200,
            )
        )
        chans = [
            {"id": c["id"], "name": c.get("name"), "is_member": c.get("is_member", False)}
            for c in resp.get("channels", [])
        ]
        return [c for c in chans if channel_allowed(c["id"])]
    except SlackApiError as e:
        err = e.response.get("error") if getattr(e, "response", None) else str(e)
        raise SlackBridgeError(str(err)[:200])


# --------------------------------------------------------------------------- #
# token store (crm.slack_accounts) + identity mapping
# --------------------------------------------------------------------------- #
async def save_account(conn: asyncpg.Connection, email: str, oauth: dict) -> None:
    authed = oauth.get("authed_user") or {}
    token = authed.get("access_token")
    if not token:
        raise SlackBridgeError("no user token in Slack OAuth response")
    team = oauth.get("team") or {}
    await conn.execute(
        """
        INSERT INTO crm.slack_accounts
            (email, slack_user_id, slack_team_id, token_enc, scopes, connected_at, revoked)
        VALUES ($1, $2, $3, $4, $5, now(), false)
        ON CONFLICT (email) DO UPDATE SET
            slack_user_id = EXCLUDED.slack_user_id,
            slack_team_id = EXCLUDED.slack_team_id,
            token_enc     = EXCLUDED.token_enc,
            scopes        = EXCLUDED.scopes,
            connected_at  = now(),
            revoked       = false
        """,
        email.lower(), authed.get("id"), team.get("id"),
        encrypt_token(token), authed.get("scope"),
    )


async def account_status(conn: asyncpg.Connection, email: str) -> dict:
    row = await conn.fetchrow(
        "SELECT slack_user_id, slack_team_id, connected_at FROM crm.slack_accounts "
        "WHERE email=$1 AND NOT revoked",
        email.lower(),
    )
    if not row:
        return {"connected": False}
    return {
        "connected": True,
        "slack_user_id": row["slack_user_id"],
        "slack_team_id": row["slack_team_id"],
        "connected_at": row["connected_at"].isoformat() if row["connected_at"] else None,
    }


async def get_token(conn: asyncpg.Connection, email: str) -> str | None:
    enc = await conn.fetchval(
        "SELECT token_enc FROM crm.slack_accounts WHERE email=$1 AND NOT revoked",
        email.lower(),
    )
    return decrypt_token(enc) if enc else None


async def disconnect(conn: asyncpg.Connection, email: str) -> None:
    await conn.execute("DELETE FROM crm.slack_accounts WHERE email=$1", email.lower())


async def map_slack_user(conn: asyncpg.Connection, slack_user_id: str | None) -> tuple[str | None, str | None]:
    """Slack user id -> (crm_email, display_name) via the roster's slack_userid."""
    if not slack_user_id:
        return None, None
    row = await conn.fetchrow(
        "SELECT email, name FROM crm.team_members WHERE slack_userid=$1 LIMIT 1",
        slack_user_id,
    )
    if row:
        return (row["email"] or "").lower() or None, row["name"]
    return None, None
