"""Log each finished call into the Podio Communications app (27967429) — the same
record smrtPhone used to write. A dedicated, app-token-scoped Podio client creates one
Communications item per call; `crm.call_logs.podio_comm_item_id` dedups (0 = claim in
flight) so repeated Twilio callbacks never double-post.

Gated by `CRM_PODIO_COMM_LOG` (default OFF) — nothing is written to production Podio
until it's turned on. Callers use the fire-and-forget `*_bg` helpers so a webhook never
blocks on the Podio round-trip.

Field map (verified against live smrtPhone rows, 2026-07-03):
  contact (app→Seller Leads) = podio_item_id     call-id (text) = Twilio CallSid
  smrtphone-number (text)    = our number        contact-number (phone) = the other party
  type (category)            = Outgoing/Incoming Call
  outbound/inbound-status    = mapped from the Twilio lifecycle status
  duration (duration, secs)  call-notes / call-recording-text = post-call notes / rec URL
"""
from __future__ import annotations

import asyncio
import logging
import re

from app.config import get_settings
from app.db import pool
from app.podio.client import PodioClient, PodioError
from app import twilio_telephony as tw

log = logging.getLogger("crm.podio_comms")

# CRM-only stub leads (crm.items rows that never exist in Podio — e.g. the PK test
# lead): referencing them in a Podio app-ref field 404s the whole item create.
SYNTHETIC_MIN = 9_999_999_000


def _real_ref(item_id) -> int | None:
    """A Podio-safe lead reference, or None for synthetic/CRM-only leads."""
    try:
        i = int(item_id or 0)
    except (TypeError, ValueError):
        return None
    return i if 0 < i < SYNTHETIC_MIN else None


# category option IDs (from GET /app/27967429 — see scripts/inspect_comms)
TYPE_INCOMING_CALL, TYPE_OUTGOING_CALL = 1, 2
TYPE_INCOMING_TEXT, TYPE_OUTGOING_TEXT = 3, 4
OUT_BUSY_NOANSWER, OUT_ANSWERED = 1, 2
IN_MISSED, IN_VOICEMAIL, IN_ANSWERED = 1, 2, 3

_client: PodioClient | None = None
_lock = asyncio.Lock()
_tasks: set[asyncio.Task] = set()

_ROW_COLS = (
    "call_sid, direction, from_phone, to_phone, status, duration_secs, "
    "answered_by, agent, podio_item_id, notes, disposition, recording_url, "
    "recording_sid, podio_comm_item_id"
)

# ~10 years — Podio recording links must outlive any session-ish TTL
_REC_LINK_TTL = 10 * 365 * 24 * 3600


def recording_link(recording_sid: str) -> str:
    """Long-lived public playback URL for a Twilio recording (CRM-signed proxy —
    raw Twilio recording URLs require account auth, so they're useless in Podio)."""
    return tw.public_url(tw.sign_path(f"/api/twilio/hooks/rec-play/{recording_sid}", ttl_secs=_REC_LINK_TTL))


async def _comms() -> PodioClient:
    """Lazily authenticate a Podio client scoped to the Communications app token."""
    global _client
    async with _lock:
        if _client is None:
            s = get_settings()
            c = PodioClient(
                s.podio_client_id, s.podio_client_secret,
                api_base=s.podio_api_base, timeout=30.0,
            )
            await c.authenticate_app(s.podio_communications_app, s.podio_communications_app_token)
            _client = c
    return _client


def compose_call_notes(agent_notes: str | None, ai_notes: str | None) -> str:
    """The Podio call-notes field carries BOTH the agent's typed notes and the
    AI-generated notes (app/transcribe.py) — whichever writer runs last must
    preserve the other's content, so both compose through this one helper."""
    agent_notes = (agent_notes or "").strip()
    ai_notes = (ai_notes or "").strip()
    if agent_notes and ai_notes:
        return f"## AGENT NOTES\n{agent_notes}\n\n---\n\n{ai_notes}"
    return agent_notes or ai_notes


def _build_fields(row: dict) -> dict:
    """crm.call_logs row -> Podio Communications create payload (fields by external_id)."""
    direction = (row.get("direction") or "")
    is_out = direction.startswith("outbound")
    our = row.get("from_phone") if is_out else row.get("to_phone")
    other = row.get("to_phone") if is_out else row.get("from_phone")
    status = (row.get("status") or "").lower()
    answered = status == "completed" and int(row.get("duration_secs") or 0) > 0

    fields: dict = {
        "call-id": row.get("call_sid") or "",
        "type": TYPE_OUTGOING_CALL if is_out else TYPE_INCOMING_CALL,
        "duration": int(row.get("duration_secs") or 0),
    }
    if is_out:
        fields["outbound-status"] = OUT_ANSWERED if answered else OUT_BUSY_NOANSWER
    elif row.get("answered_by") == "agent":  # set by /hooks/inbound-done on DialCallStatus=completed
        fields["inbound-status"] = IN_ANSWERED
    elif row.get("has_vm"):
        fields["inbound-status"] = IN_VOICEMAIL
    else:
        fields["inbound-status"] = IN_MISSED
    if our:
        fields["smrtphone-number"] = our
    if other:
        fields["contact-number"] = [{"type": "mobile", "value": other}]
    lead_ref = _real_ref(row.get("podio_item_id"))
    if lead_ref:
        fields["contact"] = [lead_ref]
    if row.get("notes"):
        fields["call-notes"] = row["notes"]
    if row.get("recording_sid"):
        fields["call-recording-text"] = recording_link(row["recording_sid"])
    elif row.get("recording_url"):
        fields["call-recording-text"] = row["recording_url"]
    if row.get("_vm_embed"):
        fields["voicemail"] = {"embed": row["_vm_embed"]}
    return fields


async def _lead_by_phone(conn, phone: str | None) -> int | None:
    """Match a phone number against the seller-lead mirror's phone-numbers so
    comm items (calls AND texts) land on the lead."""
    digits = re.sub(r"\D", "", phone or "")[-10:]
    if len(digits) != 10:
        return None
    return await conn.fetchval(
        """
        SELECT podio_item_id FROM crm.items
        WHERE app_id = $1 AND NOT deleted AND podio_item_id < $3 AND EXISTS (
            SELECT 1 FROM jsonb_array_elements(
                COALESCE(slim->'phone-numbers','[]'::jsonb)) p
            WHERE right(regexp_replace(p->>'value','[^0-9]','','g'),10) = $2
        )
        LIMIT 1
        """,
        get_settings().app_seller_leads, digits, SYNTHETIC_MIN,
    )


async def _enrich_inbound(row: dict) -> None:
    """Inbound rows carry no lead link or VM state — resolve both (best-effort):
    a voicemail row marks the item Voicemail (and supplies the VM recording for
    the item's voicemail embed), and the caller's number is matched against the
    seller-lead mirror so the item lands on the lead."""
    try:
        async with pool().acquire() as conn:
            vm = await conn.fetchrow(
                "SELECT recording_sid FROM crm.inbound_voicemails WHERE call_sid=$1 LIMIT 1",
                row.get("call_sid"),
            )
            row["has_vm"] = vm is not None
            if vm and vm["recording_sid"]:
                row["vm_recording_sid"] = vm["recording_sid"]
            if not row.get("podio_item_id"):
                row["podio_item_id"] = await _lead_by_phone(conn, row.get("from_phone"))
    except Exception as e:  # noqa: BLE001 — enrichment must never block the log
        log.warning("inbound enrich failed for %s: %s", row.get("call_sid"), e)


async def _create_item(row: dict) -> int | None:
    s = get_settings()
    c = await _comms()
    res = await c.post(
        f"/item/app/{s.podio_communications_app}/",
        json={"fields": _build_fields(row)},
    )
    return (res or {}).get("item_id")


async def maybe_log_call(call_sid: str) -> None:
    """Create the Communications item for a finished call, exactly once. No-op when the
    gate is off, the token is missing, the row is unknown, or it's already been logged."""
    s = get_settings()
    if not (s.crm_podio_comm_log and s.podio_communications_app_token and call_sid):
        return
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {_ROW_COLS} FROM crm.call_logs WHERE call_sid = $1", call_sid
        )
        if not row:
            return
        # atomic claim: only the writer that flips NULL->0 proceeds (dedup across callbacks)
        claimed = await conn.fetchval(
            "UPDATE crm.call_logs SET podio_comm_item_id = 0 "
            "WHERE call_sid = $1 AND podio_comm_item_id IS NULL RETURNING call_sid",
            call_sid,
        )
        if not claimed:
            return
    row = dict(row)
    if (row.get("direction") or "") == "inbound":
        await _enrich_inbound(row)
        if row.get("vm_recording_sid"):  # embed fields need a pre-created embed
            try:
                c = await _comms()
                emb = await c.post("/embed/", json={"url": recording_link(row["vm_recording_sid"])})
                if emb and emb.get("embed_id"):
                    row["_vm_embed"] = emb["embed_id"]
            except Exception as e:  # noqa: BLE001
                log.warning("vm embed failed for %s: %s", row.get("call_sid"), e)
    try:
        item_id = await _create_item(row)
    except (PodioError, Exception) as e:  # noqa: BLE001 — never break the call flow
        log.warning("podio comm log FAILED for %s: %s", call_sid, e)
        async with pool().acquire() as conn:  # release the claim so it can retry later
            await conn.execute(
                "UPDATE crm.call_logs SET podio_comm_item_id = NULL "
                "WHERE call_sid = $1 AND podio_comm_item_id = 0",
                call_sid,
            )
        return
    async with pool().acquire() as conn:
        await conn.execute(
            "UPDATE crm.call_logs SET podio_comm_item_id = $2 WHERE call_sid = $1",
            call_sid, item_id or None,
        )
    log.info("podio comm logged call %s -> item %s", call_sid, item_id)


async def maybe_update_notes(call_sid: str) -> None:
    """After the post-call card is saved, push notes/disposition onto the already-created
    Communications item (best-effort)."""
    s = get_settings()
    if not (s.crm_podio_comm_log and s.podio_communications_app_token and call_sid):
        return
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT podio_comm_item_id, notes, ai_notes, disposition, direction "
            "FROM crm.call_logs WHERE call_sid = $1",
            call_sid,
        )
    if not row or not row["podio_comm_item_id"] or row["podio_comm_item_id"] <= 0:
        return
    fields: dict = {}
    if row["notes"]:  # keep any AI notes already pushed by app/transcribe.py
        fields["call-notes"] = compose_call_notes(row["notes"], row["ai_notes"])
    if row["disposition"] and (row["direction"] or "").startswith("outbound"):
        fields["outbound-status"] = (
            OUT_ANSWERED if "answer" in row["disposition"].lower() else OUT_BUSY_NOANSWER
        )
    if not fields:
        return
    try:
        c = await _comms()
        await c.request("PUT", f"/item/{row['podio_comm_item_id']}", json={"fields": fields})
    except Exception as e:  # noqa: BLE001
        log.warning("podio comm notes-update failed for %s: %s", call_sid, e)


def build_sms_fields(kind: str, our: str | None, other: str | None, body: str | None,
                     message_sid: str | None, lead_id: int | None) -> dict:
    """One SMS -> Podio Communications create payload (kind: inbound|outbound)."""
    fields: dict = {
        "type": TYPE_INCOMING_TEXT if kind == "inbound" else TYPE_OUTGOING_TEXT,
        "text-message": (body or "")[:10_000],
    }
    if message_sid:
        fields["call-id"] = message_sid
    if our:
        fields["smrtphone-number"] = our
    if other:
        fields["contact-number"] = [{"type": "mobile", "value": other}]
    lead_ref = _real_ref(lead_id)
    if lead_ref:
        fields["contact"] = [lead_ref]
    return fields


async def maybe_log_sms(kind: str, row_id: int) -> None:
    """Mirror one SMS into the Communications app, exactly once (same gate and
    NULL->0 claim pattern as calls; kind: inbound|outbound)."""
    s = get_settings()
    if not (s.crm_podio_comm_log and s.podio_communications_app_token and row_id):
        return
    table = "crm.inbound_sms" if kind == "inbound" else "crm.outbound_sms"
    async with pool().acquire() as conn:
        if kind == "inbound":
            row = await conn.fetchrow(
                "SELECT body, raw->>'MessageSid' AS message_sid, raw->>'From' AS other, "
                "COALESCE(to_phone, raw->>'To') AS our, NULL::bigint AS podio_item_id "
                "FROM crm.inbound_sms WHERE id=$1",
                row_id,
            )
        else:
            row = await conn.fetchrow(
                "SELECT body, message_sid, to_phone AS other, from_phone AS our, podio_item_id "
                "FROM crm.outbound_sms WHERE id=$1",
                row_id,
            )
        if not row:
            return
        claimed = await conn.fetchval(
            f"UPDATE {table} SET podio_comm_item_id = 0 "  # noqa: S608 — fixed table names
            "WHERE id=$1 AND podio_comm_item_id IS NULL RETURNING id",
            row_id,
        )
        if not claimed:
            return
        lead_id = row["podio_item_id"] or await _lead_by_phone(conn, row["other"])
    fields = build_sms_fields(kind, row["our"], row["other"], row["body"], row["message_sid"], lead_id)
    try:
        c = await _comms()
        res = await c.post(f"/item/app/{s.podio_communications_app}/", json={"fields": fields})
        item_id = (res or {}).get("item_id")
    except (PodioError, Exception) as e:  # noqa: BLE001 — release the claim for retry
        log.warning("podio sms log FAILED for %s #%s: %s", kind, row_id, e)
        async with pool().acquire() as conn:
            await conn.execute(
                f"UPDATE {table} SET podio_comm_item_id=NULL "  # noqa: S608
                "WHERE id=$1 AND podio_comm_item_id=0",
                row_id,
            )
        return
    async with pool().acquire() as conn:
        await conn.execute(
            f"UPDATE {table} SET podio_comm_item_id=$2 WHERE id=$1",  # noqa: S608
            row_id, item_id or None,
        )
    log.info("podio comm logged %s sms #%s -> item %s", kind, row_id, item_id)


def _schedule(coro) -> None:
    """Fire-and-forget with a keepalive ref so the task isn't GC'd mid-flight."""
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def log_call_bg(call_sid: str) -> None:
    _schedule(maybe_log_call(call_sid))


def update_notes_bg(call_sid: str) -> None:
    _schedule(maybe_update_notes(call_sid))


def log_sms_bg(kind: str, row_id: int) -> None:
    _schedule(maybe_log_sms(kind, row_id))
