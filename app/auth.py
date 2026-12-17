"""CRM authentication — Sign in with Podio (OAuth2 authorization-code), mapped to
the employees roster, with a signed JWT session cookie.

Flow: /api/auth/login -> podio.com/oauth/authorize -> (user logs in with their Podio
account) -> redirect to crm_redirect_uri?code= -> exchange for token -> read the
Podio user id (token `ref`) + profile -> map to employees -> issue JWT cookie.

The redirect_uri MUST be on the API key's registered domain (Podio requirement).
"""
from __future__ import annotations

import time
from urllib.parse import urlencode

import asyncpg
import httpx
import jwt

from app.config import get_settings

JWT_ALG = "HS256"
SESSION_DAYS = 14
MANAGER_TEAMS = {"management", "dev", "admin"}
USER_FIELDS = ("name", "email", "team", "role", "avatar", "podio_user_id", "employee_id", "is_manager")


def _secret() -> str:
    s = get_settings()
    # dedicated secret in prod; fall back to the (stable) Podio client secret for dev
    return s.crm_jwt_secret or s.podio_client_secret


def authorize_url() -> str:
    s = get_settings()
    q = urlencode({"client_id": s.podio_client_id, "redirect_uri": s.crm_redirect_uri})
    return f"{s.podio_oauth_authorize}?{q}"


async def exchange_code(code: str) -> dict:
    s = get_settings()
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            s.podio_oauth_token,
            json={
                "grant_type": "authorization_code",
                "client_id": s.podio_client_id,
                "client_secret": s.podio_client_secret,
                "code": code,
                "redirect_uri": s.crm_redirect_uri,
            },
        )
    r.raise_for_status()
    return r.json()


async def fetch_podio_profile(access_token: str) -> dict:
    """GET /user/status -> user + profile (name, email)."""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(
            "https://api.podio.com/user/status",
            headers={"Authorization": f"OAuth2 {access_token}"},
        )
    r.raise_for_status()
    d = r.json()
    user = d.get("user") or {}
    profile = d.get("profile") or {}
    img = profile.get("image")
    return {
        "podio_user_id": user.get("user_id"),
        "email": user.get("mail") or (user.get("mails") or [None])[0],
        "name": profile.get("name") or user.get("name"),
        "avatar": img.get("link") if isinstance(img, dict) else None,
    }


def _allowed_domains() -> set[str]:
    raw = get_settings().crm_allowed_email_domains or ""
    return {d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()}


def email_domain_allowed(email: str | None) -> bool:
    """True if the email is on an allowed company domain (verified by Podio at login)."""
    if not email or "@" not in email:
        return False
    return email.rsplit("@", 1)[-1].lower() in _allowed_domains()


async def map_employee(conn: asyncpg.Connection, podio_user_id, email, name) -> dict | None:
    """Resolve a Podio identity to a CRM user. Admitted if it matches an employees
    row (by podio_user_id, then email, then name) OR the email is on an allowed
    company domain. Returns None otherwise — the caller MUST treat that as "not
    authorized" and refuse the session. (Admitting *any* Podio login would let
    anyone on the internet read the CRM.)"""
    row = None
    if podio_user_id:
        row = await conn.fetchrow("SELECT * FROM employees WHERE podio_user_id=$1 LIMIT 1", int(podio_user_id))
    if not row and email:
        row = await conn.fetchrow("SELECT * FROM employees WHERE lower(email)=lower($1) LIMIT 1", email)
    if not row and name:
        row = await conn.fetchrow("SELECT * FROM employees WHERE lower(name)=lower($1) LIMIT 1", name)
    if not row:
        # Not on the roster — admit only a verified company-domain email, as a basic agent.
        if email_domain_allowed(email):
            return {
                "name": name or email.split("@")[0], "email": email, "team": "unknown",
                "role": None, "avatar": None, "podio_user_id": podio_user_id,
                "employee_id": None, "is_manager": False,
            }
        return None
    team = (row["team"] or "").lower()
    return {
        "name": row["name"], "email": row["email"], "team": team, "role": row["role"],
        "avatar": row["avatar_url"], "podio_user_id": row["podio_user_id"],
        "employee_id": str(row["id"]), "is_manager": team in MANAGER_TEAMS,
    }


def issue_jwt(user: dict) -> str:
    now = int(time.time())
    payload = {k: user.get(k) for k in USER_FIELDS}
    payload.update({"iat": now, "exp": now + SESSION_DAYS * 86400})
    return jwt.encode(payload, _secret(), algorithm=JWT_ALG)


def verify_jwt(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        d = jwt.decode(token, _secret(), algorithms=[JWT_ALG])
        return {k: d.get(k) for k in USER_FIELDS}
    except Exception:
        return None
