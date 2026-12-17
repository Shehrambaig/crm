"""Phone-system settings: a typed KV store over crm.phone_settings.

The /admin Settings page edits these; the telephony hot paths read them through a
short in-process cache so a webhook never pays a DB round-trip it doesn't need.
Resolution order per key: DB row → .env-backed default → code default. The table
can start (and stay) empty — everything below has a safe default.

The 30s outbound ring cap is COMPANY POLICY (see dialer-telephony-compliance):
it's exposed read-only in the UI and clamped here so an admin typo can't raise it.
"""
from __future__ import annotations

import json
import time
from typing import Any

import asyncpg

from app.config import get_settings

_CACHE_TTL = 10.0  # seconds — webhooks read per-call; admin edits show up within this


def _defaults() -> dict[str, Any]:
    s = get_settings()
    return {
        # --- call engine ---
        "record_calls": s.twilio_record_calls,          # dual-channel from answer
        "outbound_ring_secs": 30,                        # company policy, clamped ≤30
        "pd_lines": s.twilio_pd_lines,                   # default parallel legs
        # Abandoned calls ALWAYS get the identification + opt-out message (FCC
        # 64.1200(a)(7)); "hangup" is no longer a valid choice.
        "pd_surplus_policy": "message",
        # async = AsyncAmd: a person who answers is bridged instantly, the AMD
        # verdict arrives later (compliance-first). sync = wait for the verdict
        # (fewer machine greetings reach the agent, but humans hear dead air).
        "pd_amd_mode": "async",
        # Spoken in the abandonment message ("this is <company>…").
        "company_name": "360 Home Offers",
        # --- call recording notice (all-party-consent states incl. FL/CA/PA/WA) ---
        "recording_notice": True,
        "recording_notice_text": "This call may be recorded for quality and training purposes.",
        # --- inbound routing ---
        "inbound_ring_secs": s.twilio_inbound_ring_secs,
        "inbound_ring_numbers": s.twilio_inbound_ring or "",  # extra PSTN simul-ring
        "inbound_vm_greeting": "We're sorry we missed your call. Please leave a message after the tone.",
        # PSTN forwards must press 1 before they're bridged — otherwise a cell
        # phone's voicemail answers first and swallows the caller.
        "inbound_screen_forwards": True,
        # --- monitoring ---
        "monitor_enabled": True,
        # --- SMS ---
        "sms_stop_footer": True,                         # append "Reply STOP to opt out."
        # --- live NEPQ coach ---
        # Haiku = fastest first card; Sonnet = sharper cards, ~1s slower. Flippable
        # here so model A/B on live calls doesn't need a redeploy.
        "coach_model": s.crm_coach_model,
    }


# key → (python type, clamp) — the admin PUT validates against this registry so a
# stray key or wrong-typed value can't land in the table.
def _coerce(key: str, value: Any) -> Any:
    defaults = _defaults()
    if key not in defaults:
        raise KeyError(f"unknown setting {key!r}")
    want = type(defaults[key])
    if want is bool:
        if isinstance(value, bool):
            return value
        raise ValueError(f"{key} must be a boolean")
    if want is int:
        v = int(value)
        if key == "outbound_ring_secs":
            v = max(5, min(30, v))  # policy cap
        if key == "pd_lines":
            v = max(1, min(8, v))
        if key == "inbound_ring_secs":
            v = max(5, min(60, v))
        return v
    if key == "pd_surplus_policy" and value != "message":
        raise ValueError("pd_surplus_policy must be 'message' — abandoned calls must get the identification message")
    if key == "pd_amd_mode" and value not in ("async", "sync"):
        raise ValueError("pd_amd_mode must be 'async' or 'sync'")
    if key in ("company_name", "recording_notice_text") and not str(value).strip():
        raise ValueError(f"{key} cannot be empty")
    if key == "coach_model" and not str(value).startswith("claude-"):
        raise ValueError("coach_model must be a Claude model id (claude-…)")
    return str(value)


_cache: dict[str, Any] | None = None
_cache_at: float = 0.0


def invalidate() -> None:
    global _cache
    _cache = None


async def all_settings(conn: asyncpg.Connection) -> dict[str, Any]:
    """Every key with its effective value (DB override or default) — the admin GET."""
    out = _defaults()
    rows = await conn.fetch("SELECT key, value FROM crm.phone_settings")
    for r in rows:
        if r["key"] in out:
            out[r["key"]] = r["value"]
    return out


async def get_cached(conn: asyncpg.Connection) -> dict[str, Any]:
    """Effective settings via the TTL cache — for webhooks/hot paths."""
    global _cache, _cache_at
    now = time.monotonic()
    if _cache is not None and now - _cache_at < _CACHE_TTL:
        return _cache
    _cache = await all_settings(conn)
    _cache_at = now
    return _cache


async def put(conn: asyncpg.Connection, updates: dict[str, Any], updated_by: str | None) -> dict[str, Any]:
    """Validate + upsert a batch of settings. Returns the new effective map."""
    for key, value in updates.items():
        coerced = _coerce(key, value)  # raises KeyError/ValueError on bad input
        await conn.execute(
            """
            INSERT INTO crm.phone_settings(key, value, updated_by)
            VALUES ($1, $2::jsonb, $3)
            ON CONFLICT (key) DO UPDATE
                SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()
            """,
            key, json.dumps(coerced), updated_by,
        )
    invalidate()
    return await all_settings(conn)
