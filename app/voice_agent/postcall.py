"""After a call: transcribe the stereo recording and pull the script answers out of it.

Sam does not save answers while he talks (see llm.BG_TRACKER). The careful, whole-call
transcript is more accurate than what he hears live, so the record of a call comes from here.
Result is merged into crm.voice_agent_calls.outcome as {"extracted": {...}, "transcript": "..."}.
Nothing is written to Podio from here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

import httpx

from app import db

from .llm import FALLBACK_BETA, FIELD_GUIDE, MODEL, TRACK_SCHEMA, shared_client

log = logging.getLogger("voice_agent.postcall")

ON = os.environ.get("VOICE_AGENT_POSTCALL", "1") != "0"
MIN_SECS = float(os.environ.get("VOICE_AGENT_POSTCALL_MIN_SECS", "30"))   # skip no-answers and hang-ups
AAI = "https://api.assemblyai.com/v2"
_tasks: set = set()

SCHEMA = {
    "type": "object",
    "properties": {
        "answers": TRACK_SCHEMA["properties"]["answers"],
        "summary": {"type": "string", "description": "3-5 plain sentences: who, why selling, urgency, condition, money, how the call ended."},
        "outcome": {"type": "string", "enum": ["pass_off", "not_qualified", "callback", "stop_request", "wrong_person", "voicemail", "other"]},
        "temperature": {"type": "string", "enum": ["ULTRA", "HOT", "WARM", "COLD", "unknown"]},
        "contradictions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answers", "summary", "outcome", "temperature", "contradictions"],
    "additionalProperties": False,
}
SYSTEM = (
    "You fill in the notes for a recorded phone call between Sam, a rep for a home-buying company, and a home seller. "
    "Use only what the SELLER said or clearly confirmed. Values short, in the seller's own terms; money in digits. "
    "\"declined\" if they refused, \"n/a\" if it plainly does not apply; leave a field out if it never came up. "
    "Temperature: ULTRA = has to sell (auction or sale date set); HOT = strongly motivated, wants it handled soon; "
    "WARM = thinking about selling; COLD = no real reason or no rush. List any answers that contradict each other.\n\n"
    "Fields:\n" + FIELD_GUIDE)


def _key() -> str:
    return (os.environ.get("ASSEMBLY_AI") or os.environ.get("Assembly_ai") or "").strip()


async def transcribe(wav_path: str) -> str | None:
    """Speaker-labelled transcript of the stereo recording (left = seller, right = Sam)."""
    key = _key()
    if not key:
        log.warning("after-call extraction skipped: no AssemblyAI key")
        return None
    h = {"authorization": key}
    data = await asyncio.to_thread(Path(wav_path).read_bytes)
    async with httpx.AsyncClient(timeout=120) as c:
        up = (await c.post(f"{AAI}/upload", headers=h, content=data)).json()
        r = (await c.post(f"{AAI}/transcript", headers=h, json={"audio_url": up["upload_url"], "multichannel": True})).json()
        if "id" not in r:
            log.warning("transcription not accepted: %s", json.dumps(r)[:200])
            return None
        for _ in range(120):
            await asyncio.sleep(4)
            t = (await c.get(f"{AAI}/transcript/{r['id']}", headers=h)).json()
            if t.get("status") in ("completed", "error"):
                break
        if t.get("status") != "completed":
            log.warning("transcription failed: %s", str(t.get("error"))[:200])
            return None
    who = {"1": "Seller", "2": "Sam"}
    return "\n".join(f"{who.get(str(u.get('channel') or u.get('speaker')), 'Speaker')}: {u['text']}" for u in t.get("utterances") or [])


async def extract(transcript: str) -> dict | None:
    key = (os.environ.get("anthropic_voice") or "").strip() or os.environ.get("ANTHROPIC_API_KEY", "")
    client = shared_client(key)
    r = await client.beta.messages.create(
        model=MODEL, max_tokens=4000,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=[FALLBACK_BETA], fallbacks="default",
        system=SYSTEM, messages=[{"role": "user", "content": "Call transcript:\n\n" + transcript[-60000:]}])
    if r.stop_reason != "end_turn":
        log.warning("extraction stopped with %s", r.stop_reason)
        return None
    out = json.loads(next((b.text for b in r.content if b.type == "text"), "") or "{}")
    out["answers"] = {a["field"]: a["value"] for a in out.get("answers", [])}
    return out


async def run(call_id: str, wav_path: str, after=None) -> None:
    try:
        tr = await transcribe(wav_path)
        if not tr:
            return
        ex = await extract(tr)
        async with db.pool().acquire() as c:
            await c.execute("UPDATE crm.voice_agent_calls SET outcome = coalesce(outcome, '{}'::jsonb) || $2 WHERE id=$1",
                            call_id, {"transcript": tr, "extracted": ex})
        log.info("after-call extraction saved for %s (%d answers)", call_id, len((ex or {}).get("answers", {})))
        if after:
            await after()
    except Exception:  # noqa: BLE001 - never affects a call
        log.exception("after-call extraction failed for %s", call_id)


def start(call_id: str, wav_path: str | None, duration_s: float, after=None) -> None:
    if not (ON and wav_path and duration_s >= MIN_SECS):
        return
    t = asyncio.create_task(run(call_id, wav_path, after))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
