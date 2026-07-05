"""Post-call transcription + AI call notes.

Recording-ready webhook -> download the Twilio recording -> AssemblyAI (top
pre-recorded model, speaker-diarized) -> on the completion webhook, generate
call notes with Claude (crm_notes_model, Haiku by default) -> push everything
onto the call's Podio Communications item:

  transcriptionid (276269091) = AssemblyAI transcript id
  call-notes      (244691467) = agent notes (if any) + the AI notes markdown
  transcription   (244691471) = the speaker-labeled transcript text
  call-recording  (244691468) = playable link (CRM-signed proxy; raw Twilio
                                recording URLs require account auth)

Gated by CRM_TRANSCRIBE (default OFF) + ASSEMBLYAI_API_KEY; only recordings
>= CRM_TRANSCRIBE_MIN_SECS (90) are transcribed. Dedup via the atomic
NULL->'pending' claim on crm.call_logs.transcript_status. Everything runs
fire-and-forget so webhooks never block (same pattern as app/podio_comms).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging

import httpx

from app.config import get_settings
from app.db import pool
from app import ai, podio_comms
from app import twilio_telephony as tw

log = logging.getLogger("crm.transcribe")

AAI_BASE = "https://api.assemblyai.com"
TRANSCRIPT_PODIO_CAP = 50_000   # keep the Podio text field payload sane
TRANSCRIPT_LLM_CAP = 150_000    # chars; ~40K tokens, far under Haiku's context

_tasks: set[asyncio.Task] = set()


def webhook_token() -> str:
    """Static shared secret AssemblyAI echoes back in the X-CRM-Token header."""
    s = get_settings()
    secret = (s.crm_jwt_secret or s.twilio_auth_token or "").encode()
    return hmac.new(secret, b"assemblyai-webhook", hashlib.sha256).hexdigest()[:40]


def format_transcript(payload: dict) -> str:
    """AssemblyAI transcript JSON -> speaker-labeled text ("Speaker A: ...")."""
    utterances = payload.get("utterances") or []
    if utterances:
        return "\n".join(
            f"Speaker {u.get('speaker', '?')}: {(u.get('text') or '').strip()}"
            for u in utterances if (u.get("text") or "").strip()
        )
    return (payload.get("text") or "").strip()


NOTES_SYSTEM = """You are a call-notes writer for 360 Home Offers, a real-estate \
cash-home-buying team. You are given the speaker-labeled transcript of a finished \
phone call plus call metadata. Produce structured call notes in EXACTLY this \
markdown format (omit a section entirely when the call has nothing for it):

# CALL NOTES
**Date:** <date or "Not specified in transcript">
**Call Duration:** <one-line characterization>

---

## PARTICIPANTS & TEAMS INVOLVED
| Participant | Role | Team |
|---|---|---|
| <name or Speaker A/B> | <caller/recipient + role if inferable> | <Sales/Operations/Seller/...> |

---

## CALL SUMMARY
**Purpose:** <one or two sentences>

---

## KEY POINTS DISCUSSED
### <topic>
- **<label>:** <fact>

## NEXT STEPS
1. <who does what by when>

## NOTES
- <tone/context observations useful to the team>

Rules: ground EVERYTHING strictly in the transcript — never invent names, \
numbers, dates or commitments. Use participants' real names when spoken, else \
keep Speaker A/B. Be tight and scannable; no preamble outside the format."""


def build_notes_prompt(row: dict, transcript: str) -> str:
    """Call metadata + transcript -> the user prompt for the notes model."""
    direction = (row.get("direction") or "").replace("-", " ")
    meta = [
        f"Direction: {direction or 'unknown'}",
        f"Duration: {row.get('duration_secs') or row.get('recording_duration') or '?'} seconds",
    ]
    if row.get("agent"):
        meta.append(f"Agent (our side): {row['agent']}")
    if row.get("from_phone"):
        meta.append(f"From: {row['from_phone']}")
    if row.get("to_phone"):
        meta.append(f"To: {row['to_phone']}")
    return (
        "Call metadata:\n" + "\n".join(meta)
        + "\n\nTranscript:\n" + transcript[:TRANSCRIPT_LLM_CAP]
    )


async def generate_notes(row: dict, transcript: str) -> str:
    s = get_settings()
    client = await ai._get_client()
    resp = await client.messages.create(
        model=s.crm_notes_model,
        max_tokens=2000,
        system=NOTES_SYSTEM,
        messages=[{"role": "user", "content": build_notes_prompt(row, transcript)}],
    )
    return next((b.text for b in resp.content if b.type == "text"), "").strip()


# ---------------------------------------------------------------------------
# Stage 1: recording ready -> submit to AssemblyAI
# ---------------------------------------------------------------------------

async def _pick_row(conn, recording_sid: str):
    """The call_logs row holding this recording (manual calls store it on the
    agent leg; prefer whichever family row is best linked)."""
    return await conn.fetchrow(
        """
        SELECT call_sid, parent_sid, direction, from_phone, to_phone, agent,
               duration_secs, recording_url, recording_duration, notes,
               podio_item_id, podio_comm_item_id, transcript_status
        FROM crm.call_logs
        WHERE recording_sid = $1 AND recording_url IS NOT NULL
        ORDER BY (podio_comm_item_id IS NOT NULL) DESC,
                 (podio_item_id IS NOT NULL) DESC
        LIMIT 1
        """,
        recording_sid,
    )


async def maybe_transcribe(recording_sid: str) -> None:
    s = get_settings()
    if not recording_sid:
        return
    async with pool().acquire() as conn:
        row = await _pick_row(conn, recording_sid)
        if not row:
            return
        secs = row["recording_duration"] or row["duration_secs"] or 0
        eligible = bool(
            s.crm_transcribe and s.assemblyai_api_key and secs >= s.crm_transcribe_min_secs
        )
        # NULL and 'live' are claimable: a live (coach-stream, seller-side-only)
        # transcript is a stopgap — the recording-based one always supersedes it.
        claimed = await conn.fetchval(
            "UPDATE crm.call_logs SET transcript_status=$2 "
            "WHERE call_sid=$1 AND (transcript_status IS NULL OR transcript_status='live') "
            "RETURNING call_sid",
            row["call_sid"], "pending" if eligible else "skipped",
        )
        if not claimed:
            return
    if not eligible:
        # too short (or transcription off) — still hang the playable recording
        # link on the call's Podio item
        if s.crm_podio_comm_log:
            await _push_recording_only(dict(row))
        return
    try:
        tid = await _submit(dict(row))
    except Exception as e:  # noqa: BLE001 — release the claim for a later retry
        log.warning("transcribe submit FAILED for %s: %s", recording_sid, e)
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE crm.call_logs SET transcript_status=NULL "
                "WHERE call_sid=$1 AND transcript_status='pending'",
                row["call_sid"],
            )
        return
    async with pool().acquire() as conn:
        await conn.execute(
            "UPDATE crm.call_logs SET transcript_id=$2, transcript_status='submitted' "
            "WHERE call_sid=$1",
            row["call_sid"], tid,
        )
    log.info("transcribe submitted %s -> %s", recording_sid, tid)


async def _submit(row: dict) -> str:
    """Download the Twilio recording, upload to AssemblyAI, create the job."""
    s = get_settings()
    async with httpx.AsyncClient(timeout=120.0) as http:
        rec = await http.get(
            row["recording_url"] + ".mp3",
            auth=(s.twilio_account_sid or "", s.twilio_auth_token or ""),
            follow_redirects=True,
        )
        rec.raise_for_status()
        up = await http.post(
            f"{AAI_BASE}/v2/upload",
            headers={"authorization": s.assemblyai_api_key},
            content=rec.content,
        )
        up.raise_for_status()
        payload: dict = {
            "audio_url": up.json()["upload_url"],
            "speaker_labels": True,  # manual calls are mixed-mono conference audio
            "webhook_url": tw.public_url("/api/assembly/hook"),
            "webhook_auth_header_name": "X-CRM-Token",
            "webhook_auth_header_value": webhook_token(),
        }
        if s.crm_transcribe_model:  # unset -> AssemblyAI's current top model
            payload["speech_model"] = s.crm_transcribe_model
        job = await http.post(
            f"{AAI_BASE}/v2/transcript",
            headers={"authorization": s.assemblyai_api_key},
            json=payload,
        )
        job.raise_for_status()
        return job.json()["id"]


# ---------------------------------------------------------------------------
# Stage 2: AssemblyAI completion webhook -> notes -> Podio
# ---------------------------------------------------------------------------

async def handle_webhook(transcript_id: str, status: str) -> None:
    s = get_settings()
    if not (transcript_id and s.assemblyai_api_key):
        return
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT call_sid, parent_sid, direction, from_phone, to_phone, agent,
                   duration_secs, recording_duration, recording_sid, notes,
                   podio_item_id, podio_comm_item_id
            FROM crm.call_logs WHERE transcript_id = $1
            """,
            transcript_id,
        )
    if not row:
        log.warning("assembly webhook for unknown transcript %s", transcript_id)
        return
    if status != "completed":
        log.warning("transcript %s ended as %r", transcript_id, status)
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE crm.call_logs SET transcript_status='error' WHERE call_sid=$1",
                row["call_sid"],
            )
        return

    async with httpx.AsyncClient(timeout=60.0) as http:
        res = await http.get(
            f"{AAI_BASE}/v2/transcript/{transcript_id}",
            headers={"authorization": s.assemblyai_api_key},
        )
        res.raise_for_status()
    transcript = format_transcript(res.json())
    if not transcript:
        log.warning("transcript %s completed empty", transcript_id)

    notes_md = ""
    if transcript:
        try:
            notes_md = await generate_notes(dict(row), transcript)
        except Exception as e:  # noqa: BLE001 — transcript alone is still worth saving
            log.warning("notes generation failed for %s: %s", transcript_id, e)

    async with pool().acquire() as conn:
        await conn.execute(
            "UPDATE crm.call_logs SET transcript=$2, ai_notes=NULLIF($3,''), "
            "transcript_status='completed', updated_at=now() WHERE call_sid=$1",
            row["call_sid"], transcript, notes_md,
        )
    await _push_to_podio(dict(row), transcript_id, transcript, notes_md)
    log.info("transcript %s completed -> call %s", transcript_id, row["call_sid"])


async def _find_comm_item(row: dict) -> int | None:
    """The Podio Communications item for this call family. Manual calls keep the
    recording on the agent leg but the comm item on the lead leg — check the row,
    its children, and its parent; retry briefly (item creation is fire-and-forget)."""
    for attempt in range(5):
        async with pool().acquire() as conn:
            item = await conn.fetchval(
                """
                SELECT podio_comm_item_id FROM crm.call_logs
                WHERE podio_comm_item_id > 0
                  AND (call_sid = $1 OR parent_sid = $1 OR call_sid = $2)
                LIMIT 1
                """,
                row["call_sid"], row.get("parent_sid") or "",
            )
        if item:
            return int(item)
        await asyncio.sleep(2 + attempt * 5)
    return None


async def _family_agent_notes(row: dict) -> str | None:
    """Agent-typed notes may live on any leg of the call family."""
    if row.get("notes"):
        return row["notes"]
    async with pool().acquire() as conn:
        return await conn.fetchval(
            """
            SELECT notes FROM crm.call_logs
            WHERE notes IS NOT NULL AND (call_sid = $1 OR parent_sid = $1 OR call_sid = $2)
            LIMIT 1
            """,
            row["call_sid"], row.get("parent_sid") or "",
        )


async def _recording_fields(row: dict) -> dict:
    """Playable recording link fields (embed needs a pre-created Podio embed)."""
    fields: dict = {}
    if not row.get("recording_sid"):
        return fields
    link = podio_comms.recording_link(row["recording_sid"])
    fields["call-recording-text"] = link
    try:
        c = await podio_comms._comms()
        emb = await c.post("/embed/", json={"url": link})
        if emb and emb.get("embed_id"):
            fields["call-recording"] = {"embed": emb["embed_id"]}
    except Exception as e:  # noqa: BLE001 — the text link above still lands
        log.warning("podio embed create failed for %s: %s", row["call_sid"], e)
    return fields


async def _push_recording_only(row: dict) -> None:
    """Short/untranscribed calls still get their recording link on the item."""
    item_id = await _find_comm_item(row)
    if not item_id:
        return
    fields = await _recording_fields(row)
    if not fields:
        return
    try:
        c = await podio_comms._comms()
        await c.request("PUT", f"/item/{item_id}", json={"fields": fields})
    except Exception as e:  # noqa: BLE001
        log.warning("podio recording push failed for item %s: %s", item_id, e)


async def _push_to_podio(row: dict, transcript_id: str, transcript: str, notes_md: str) -> None:
    """Write transcript id / notes / transcript / recording link onto the item."""
    s = get_settings()
    if not s.podio_communications_app_token:
        return
    item_id = await _find_comm_item(row)
    if not item_id:
        log.warning("no podio comm item for call %s — transcript stays in call_logs", row["call_sid"])
        return
    agent_notes = await _family_agent_notes(row)
    fields: dict = {"transcriptionid": transcript_id}
    composed = podio_comms.compose_call_notes(agent_notes, notes_md)
    if composed:
        fields["call-notes"] = composed
    if transcript:
        fields["transcription"] = transcript[:TRANSCRIPT_PODIO_CAP]
    fields.update(await _recording_fields(row))
    try:
        c = await podio_comms._comms()
        await c.request("PUT", f"/item/{item_id}", json={"fields": fields})
    except Exception as e:  # noqa: BLE001
        log.warning("podio transcript push failed for item %s: %s", item_id, e)


# ---------------------------------------------------------------------------
# Live (coach-stream) transcript: the NEPQ coach already streams the SELLER side
# of every coached call — save those turns at hangup so a transcript (and notes)
# exists even when recording is off. Seller-side only; the recording-based
# pipeline overwrites it whenever it runs.
# ---------------------------------------------------------------------------

LIVE_NOTES_GRACE_SECS = 90  # recording callbacks land well inside this


async def save_live_transcript(call_sid: str, turns: list[str]) -> None:
    s = get_settings()
    text = "\n".join(f"Seller: {t.strip()}" for t in turns if (t or "").strip())
    if not (call_sid and text):
        return
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT call_sid, parent_sid, direction, from_phone, to_phone, agent,
                   duration_secs, recording_duration, recording_sid, notes,
                   podio_item_id, podio_comm_item_id
            FROM crm.call_logs
            WHERE call_sid = $1 OR parent_sid = $1
            ORDER BY (podio_item_id IS NOT NULL) DESC LIMIT 1
            """,
            call_sid,
        )
        if not row:
            return
        claimed = await conn.fetchval(
            "UPDATE crm.call_logs SET transcript=$2, transcript_status='live', "
            "updated_at=now() WHERE call_sid=$1 "
            "AND (transcript_status IS NULL OR transcript_status='skipped') "
            "RETURNING call_sid",
            row["call_sid"], text,
        )
    if not claimed:
        return  # the recording pipeline already owns this call
    log.info("live transcript saved for %s (%d turns)", row["call_sid"], len(turns))
    # Give the recording-based pipeline first right of way: if a recording callback
    # claims the call within the grace window, it produces the better transcript+notes
    # and we do nothing. Only if the call stays 'live' (recording off / none made)
    # do we generate notes from the live text and push to Podio.
    await asyncio.sleep(LIVE_NOTES_GRACE_SECS)
    async with pool().acquire() as conn:
        status = await conn.fetchval(
            "SELECT transcript_status FROM crm.call_logs WHERE call_sid=$1", row["call_sid"]
        )
    if status != "live":
        return
    notes_md = ""
    try:
        notes_md = await generate_notes(dict(row), text)
    except Exception as e:  # noqa: BLE001 — the transcript alone is still worth pushing
        log.warning("live-notes generation failed for %s: %s", row["call_sid"], e)
    if notes_md:
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE crm.call_logs SET ai_notes=$2, updated_at=now() "
                "WHERE call_sid=$1 AND transcript_status='live'",
                row["call_sid"], notes_md,
            )
    if not s.crm_podio_comm_log:
        return
    item_id = await _find_comm_item(dict(row))
    if not item_id:
        return
    agent_notes = await _family_agent_notes(dict(row))
    fields: dict = {"transcription": ("(live seller-side transcript)\n" + text)[:TRANSCRIPT_PODIO_CAP]}
    composed = podio_comms.compose_call_notes(agent_notes, notes_md)
    if composed:
        fields["call-notes"] = composed
    try:
        c = await podio_comms._comms()
        await c.request("PUT", f"/item/{item_id}", json={"fields": fields})
        log.info("live transcript+notes pushed to podio item %s", item_id)
    except Exception as e:  # noqa: BLE001
        log.warning("live transcript push failed for item %s: %s", item_id, e)


def save_live_transcript_bg(call_sid: str, turns: list[str]) -> None:
    _schedule(save_live_transcript(call_sid, turns))


# ---------------------------------------------------------------------------
# Fire-and-forget entry points (same keepalive pattern as podio_comms)
# ---------------------------------------------------------------------------

def _schedule(coro) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def maybe_transcribe_bg(recording_sid: str) -> None:
    _schedule(maybe_transcribe(recording_sid))


def handle_webhook_bg(transcript_id: str, status: str) -> None:
    _schedule(handle_webhook(transcript_id, status))
