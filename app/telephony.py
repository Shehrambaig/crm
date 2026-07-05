"""Outbound telephony facade — Twilio only.

The smrtPhone integration was removed 2026-07-02 (the CRM runs entirely on its own
Twilio account). This thin module survives so call sites depend on a stable
`send_sms` + `TelephonyError` rather than importing twilio_telephony directly, and
so `provider()` (still referenced widely) has one place to answer from.
"""
from __future__ import annotations

from app import podio_comms, twilio_telephony
from app.config import get_settings
from app.db import pool


class TelephonyError(RuntimeError):
    """A provider send/dial failed — message is safe to surface to the agent."""


def provider() -> str:
    """The active telephony provider — always Twilio now (kept for call-site compat)."""
    return "twilio"


def sms_provider() -> str:
    return "twilio"


async def _log_outbound(
    *, to: str, message: str, from_: str | None, provider_name: str,
    message_sid: str | None, status: str, podio_item_id: int | None, agent: str | None,
) -> None:
    """First-party outbound-SMS record (crm.outbound_sms) — powers the Inbox thread
    view. Best-effort: a logging failure must never fail a send that already went out."""
    try:
        async with pool().acquire() as conn:
            sms_id = await conn.fetchval(
                """
                INSERT INTO crm.outbound_sms
                    (message_sid, from_phone, to_phone, body, provider, status, podio_item_id, agent)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                ON CONFLICT (message_sid) DO NOTHING
                RETURNING id
                """,
                message_sid, from_ or get_settings().twilio_from,
                twilio_telephony.normalize_e164(to), message, provider_name, status,
                podio_item_id, agent,
            )
        if sms_id:  # mirror the text into the Podio Communications app (gated)
            podio_comms.log_sms_bg("outbound", sms_id)
    except Exception:  # noqa: BLE001
        pass


async def send_sms(
    to: str,
    message: str,
    *,
    from_: str | None = None,
    podio_item_id: int | None = None,
    agent: str | None = None,
) -> dict:
    """Send one SMS on the CRM's Twilio account. Every send is logged to
    crm.outbound_sms (the Inbox thread view's outbound half); a delivery-status
    callback keeps that row's status current."""
    callback = None
    try:
        callback = twilio_telephony.public_url("/api/twilio/hooks/sms-status")
    except twilio_telephony.TwilioNotConfigured:
        pass  # no public base (local dev) — send without receipts
    try:
        out = await twilio_telephony.send_sms(to, message, from_=from_, status_callback=callback)
    except twilio_telephony.TwilioError as e:
        raise TelephonyError(str(e)) from e
    await _log_outbound(
        to=to, message=message, from_=from_, provider_name="twilio",
        message_sid=out.get("sid"), status=out.get("status") or "queued",
        podio_item_id=podio_item_id, agent=agent,
    )
    return out
