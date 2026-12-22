"""The /agents page: Sam's live calls, voice tuning, and line-by-line playback.

GET  /api/voice-agent/live                    calls in progress (snapshot each)
WS   /api/voice-agent/live/{id}/ws            one call live: meters, transcript, optional audio
GET  /api/voice-agent/voice-settings          Sam's saved voice (and recent saves)
PUT  /api/voice-agent/voice-settings          save: applies from the NEXT call
GET  /api/voice-agent/voices                  voices on the ElevenLabs account
POST /api/voice-agent/preview                 render one line with given settings -> WAV
GET  /api/voice-agent/calls/{id}/lines        Sam's lines of a past call, placed in its recording

All admin-only, like the rest of the voice agent. The WebSocket checks the same login
cookie itself (HTTP middleware and Depends(Cookie) do not run for WebSockets).

Previews use the exact socket, model and settings a live call uses (TTSPool), so what you
hear here is what a seller would hear; "phone" previews also go through the 8 kHz mu-law
line a call goes through.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import time
import wave
from collections import OrderedDict
from datetime import datetime, timezone

import httpx
from fastapi import Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import auth, db
from app.phone_admin import is_admin, require_admin

from . import g711, live
from .routes import REC_DIR, SESSIONS, router
from .tts import DEFAULT_VOICE, MODEL, VOICES, TTSPool, pcm16k_to_8k, pick_voice

# Sam's default voice by name (tts.DEFAULT_VOICE is an id; env VOICE_AGENT_VOICE picks it)
DEFAULT_VOICE_NAME = next((k for k, v in VOICES.items() if v == DEFAULT_VOICE), DEFAULT_VOICE)

log = logging.getLogger("voice_agent.agents")

# ---------------------------------------------------------------------------- settings

SETTINGS_DDL = """
CREATE TABLE IF NOT EXISTS crm.voice_agent_settings (
    id          int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    data        jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    updated_by  text
);
CREATE TABLE IF NOT EXISTS crm.voice_agent_settings_history (
    id        bigserial PRIMARY KEY,
    data      jsonb NOT NULL,
    saved_at  timestamptz NOT NULL DEFAULT now(),
    saved_by  text
);
"""
_settings_ddl_done = False


def default_settings() -> dict:
    return {
        "voice": DEFAULT_VOICE_NAME,
        "stability": float(os.environ.get("VOICE_AGENT_STABILITY", "0.45")),
        "tone_stability": float(os.environ.get("VOICE_AGENT_TONE_STABILITY", "0.42")),
        "similarity": 0.75,
    }


async def _ensure_settings_table() -> None:
    global _settings_ddl_done
    if not _settings_ddl_done:
        async with db.pool().acquire() as c:
            await c.execute(SETTINGS_DDL)
        _settings_ddl_done = True


def _as_dict(v) -> dict:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return v if isinstance(v, dict) else {}


async def saved_settings() -> dict | None:
    """The saved voice, or None when nobody has saved one (the env defaults then apply)."""
    await _ensure_settings_table()
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT data FROM crm.voice_agent_settings WHERE id = 1")
    return _as_dict(r["data"]) if r else None


async def apply_saved(vars_: dict) -> dict:
    """Merge the saved voice into a new call's vars. A voice named on the call itself wins."""
    try:
        s = await saved_settings()
    except Exception:  # noqa: BLE001 - a settings read must never stop a call
        log.exception("voice settings read failed; using defaults")
        return vars_
    if not s:
        return vars_
    out = dict(vars_)
    if not str(out.get("voice") or "").strip() and s.get("voice"):
        out["voice"] = s["voice"]
    for k in ("stability", "tone_stability", "similarity"):
        if k in s and out.get(k) in (None, ""):
            out[k] = s[k]
    return out


class VoiceSettingsIn(BaseModel):
    voice: str = Field(min_length=1, max_length=40)
    stability: float = Field(ge=0.0, le=1.0)
    tone_stability: float = Field(ge=0.0, le=1.0)
    similarity: float = Field(ge=0.0, le=1.0)


def _check_voice(name: str) -> str:
    n = name.strip()
    if n.lower() in VOICES:
        return n.lower()
    if n.lower() == "bland":
        raise HTTPException(422, "Bland's voice has no ElevenLabs settings; pick an ElevenLabs voice")
    if len(n) == 20 and n.isalnum():
        return n
    raise HTTPException(422, "voice must be a known name or a 20-character ElevenLabs voice id")


@router.get("/api/voice-agent/voice-settings")
async def get_voice_settings(user: dict = Depends(require_admin)) -> dict:
    await _ensure_settings_table()
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT data, updated_at, updated_by FROM crm.voice_agent_settings WHERE id = 1")
        hist = await c.fetch("SELECT id, data, saved_at, saved_by FROM crm.voice_agent_settings_history "
                             "ORDER BY id DESC LIMIT 10")
    return {
        "settings": {**default_settings(), **(_as_dict(r["data"]) if r else {})},
        "saved": bool(r),
        "updated_at": r["updated_at"] if r else None,
        "updated_by": r["updated_by"] if r else None,
        "defaults": default_settings(),
        "model": MODEL,
        "history": [{"id": h["id"], "settings": _as_dict(h["data"]), "saved_at": h["saved_at"],
                     "saved_by": h["saved_by"]} for h in hist],
    }


@router.put("/api/voice-agent/voice-settings")
async def put_voice_settings(body: VoiceSettingsIn, user: dict = Depends(require_admin)) -> dict:
    data = {**body.model_dump(), "voice": _check_voice(body.voice)}
    data = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in data.items()}
    await _ensure_settings_table()
    async with db.pool().acquire() as c:
        async with c.transaction():
            await c.execute(
                "INSERT INTO crm.voice_agent_settings (id, data, updated_at, updated_by) VALUES (1, $1, now(), $2) "
                "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = now(), updated_by = EXCLUDED.updated_by",
                data, user.get("email"))
            await c.execute("INSERT INTO crm.voice_agent_settings_history (data, saved_by) VALUES ($1, $2)",
                            data, user.get("email"))
    log.info("voice settings saved by %s: %s", user.get("email"), data)
    return await get_voice_settings(user)


# ---------------------------------------------------------------------------- voices

_voices_cache: tuple[float, list] = (0.0, [])


@router.get("/api/voice-agent/voices")
async def list_voices(user: dict = Depends(require_admin)) -> dict:
    """Named voices Sam knows, plus the ElevenLabs account's voices (read-only, cached 10 min)."""
    global _voices_cache
    known = [{"id": k, "voice_id": v, "name": k.capitalize(), "category": "sam"} for k, v in VOICES.items()]
    if time.time() - _voices_cache[0] > 600 and os.environ.get("ELEVENLABS_API_KEY"):
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get("https://api.elevenlabs.io/v2/voices", params={"page_size": 100},
                                     headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]})
                r.raise_for_status()
                _voices_cache = (time.time(), [
                    {"id": v["voice_id"], "voice_id": v["voice_id"], "name": v.get("name") or v["voice_id"],
                     "category": v.get("category") or "", "description": (v.get("description") or "")[:160],
                     "labels": v.get("labels") or {}}
                    for v in r.json().get("voices", [])])
        except Exception:  # noqa: BLE001
            log.warning("ElevenLabs voice list failed", exc_info=True)
    known_ids = {v["voice_id"] for v in known}
    return {"voices": known + [v for v in _voices_cache[1] if v["voice_id"] not in known_ids]}


# ---------------------------------------------------------------------------- preview

class PreviewIn(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    voice: str = DEFAULT_VOICE_NAME
    stability: float = Field(0.45, ge=0.0, le=1.0)
    similarity: float = Field(0.75, ge=0.0, le=1.0)
    phone: bool = True    # through the 8 kHz mu-law phone line, like a real call


_preview_cache: "OrderedDict[str, bytes]" = OrderedDict()
_PREVIEW_CACHE_MAX = 60
_preview_gate = asyncio.Semaphore(2)
SAY_RX = re.compile(r"</?say>", re.I)


def _wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def phone_line(pcm16k: bytes) -> bytes:
    """16 kHz PCM -> what a caller hears: 8 kHz, through mu-law and back. Returns 8 kHz PCM."""
    pcm8 = pcm16k_to_8k(pcm16k, [])
    return g711.ulaw_to_pcm(g711.pcm_to_ulaw(pcm8)).tobytes()


async def render_preview(text: str, voice: str, stability: float, similarity: float, phone: bool) -> bytes:
    pool = TTSPool(voice=pick_voice(voice), stability=stability, similarity=similarity)
    pool.format = "pcm_16000"
    try:
        raw = await asyncio.wait_for(pool.render(text), 30)
    finally:
        await pool.close()
    if not raw:
        raise HTTPException(502, "ElevenLabs returned no audio for this line")
    raw = raw[: len(raw) - (len(raw) % 2)]
    return _wav(phone_line(raw), 8000) if phone else _wav(raw, 16000)


@router.post("/api/voice-agent/preview")
async def preview(body: PreviewIn, user: dict = Depends(require_admin)) -> Response:
    if not os.environ.get("ELEVENLABS_API_KEY"):
        raise HTTPException(503, "ELEVENLABS_API_KEY not set")
    text = SAY_RX.sub("", body.text).strip()
    if not text:
        raise HTTPException(422, "nothing to say")
    voice = _check_voice(body.voice)
    key = hashlib.sha256(json.dumps([text, voice, round(body.stability, 3), round(body.similarity, 3),
                                     body.phone, MODEL]).encode()).hexdigest()
    hit = _preview_cache.get(key)
    if hit is None:
        async with _preview_gate:
            try:
                hit = await render_preview(text, voice, body.stability, body.similarity, body.phone)
            except HTTPException:
                raise
            except Exception as e:  # noqa: BLE001
                log.exception("preview render failed")
                raise HTTPException(502, f"voice render failed: {e}") from e
        _preview_cache[key] = hit
        while len(_preview_cache) > _PREVIEW_CACHE_MAX:
            _preview_cache.popitem(last=False)
    else:
        _preview_cache.move_to_end(key)
    return Response(hit, media_type="audio/wav", headers={"Cache-Control": "private, max-age=3600",
                                                          "X-Preview-Cached": "1" if hit is not None else "0"})


# ---------------------------------------------------------------------------- past-call lines

FRAME_S = 0.02


def _sam_energy(path: str) -> list[float]:
    """Sam's channel (right) of a call recording as dBFS per 20 ms frame."""
    import array
    import math
    with wave.open(path, "rb") as w:
        n = w.getnframes()
        data = w.readframes(n)
    s = array.array("h")
    s.frombytes(data)
    right = s[1::2]
    step = int(8000 * FRAME_S)
    out = []
    for i in range(0, len(right) - step + 1, step):
        seg = right[i:i + step]
        e = sum(x * x for x in seg) / step
        out.append(10 * math.log10(e / (32768.0 ** 2) + 1e-12))
    return out


def place_lines(events: list[dict], energy: list[float] | None) -> list[dict]:
    """Sam's lines with their start/end in the recording (seconds).

    New calls carry `rec_at` (the exact recording position when the line was queued). Older
    calls are estimated from the event clock (recording time 0 = the "connected" event).
    With the recording at hand, each start snaps to the nearest voice onset on Sam's channel
    and the line runs until 0.8 s of quiet."""
    t0 = next((e["t"] for e in events if e.get("kind") == "connected"), 0.0)
    lines, pending = [], None
    for e in events:
        k = e.get("kind")
        if k == "first_audio":
            pending = e.get("rec_at")
            if pending is None:
                pending = max(0.0, e["t"] - t0)
        elif k == "sam" and (e.get("text") or "").strip():
            at = e.get("rec_at")
            if at is None:
                at = pending if pending is not None else max(0.0, e["t"] - t0)
            pending = None
            lines.append({"text": e["text"], "start": float(at), "fixed": e.get("fixed") or ("live" if e.get("live") else ""),
                          "t": e["t"]})
    if not energy:
        for i, ln in enumerate(lines):
            nxt = lines[i + 1]["start"] if i + 1 < len(lines) else ln["start"] + 8.0
            ln["end"] = round(max(ln["start"] + 0.5, min(nxt, ln["start"] + 20.0)), 2)
            ln["start"] = round(ln["start"], 2)
            ln["snapped"] = False
        return lines
    floor = sorted(energy)[len(energy) // 5] if energy else -70.0
    thr = max(-48.0, floor + 14.0)
    voiced = [x > thr for x in energy]
    n = len(voiced)
    for i, ln in enumerate(lines):
        f = int(ln["start"] / FRAME_S)
        best = None
        for d in range(-30, 76):          # look 0.6 s before to 1.5 s after the estimate
            j = f + d
            if 0 < j < n and voiced[j] and not voiced[j - 1]:
                if best is None or abs(d) < abs(best - f):
                    best = j
        start_f = best if best is not None else min(max(f, 0), max(n - 1, 0))
        limit = int(lines[i + 1]["start"] / FRAME_S) if i + 1 < len(lines) else n
        limit = min(n, max(limit, start_f + 25), start_f + int(30 / FRAME_S))
        end_f, quiet = start_f, 0
        for j in range(start_f, limit):
            if voiced[j]:
                end_f, quiet = j + 1, 0
            else:
                quiet += 1
                if quiet >= 40 and end_f > start_f:
                    break
        ln["start"] = round(start_f * FRAME_S, 2)
        ln["end"] = round(max(end_f, start_f + 10) * FRAME_S, 2)
        ln["snapped"] = best is not None
    return lines


@router.get("/api/voice-agent/calls/{cid}/lines")
async def call_lines(cid: str, user: dict = Depends(require_admin)) -> dict:
    if not cid.isalnum():
        raise HTTPException(404)
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT events, recording FROM crm.voice_agent_calls WHERE id = $1", cid)
    if not r:
        raise HTTPException(404)
    events = r["events"]
    events = json.loads(events) if isinstance(events, str) else (events or [])
    path = REC_DIR / f"{cid}.wav"
    energy = await asyncio.to_thread(_sam_energy, str(path)) if path.exists() else None
    return {"lines": place_lines(events, energy), "recording": bool(energy)}


# ---------------------------------------------------------------------------- live calls

SELLER_FIELDS = ("seller_first_name", "street", "lead_type", "lead_channel", "beds", "baths", "sqft",
                 "listed", "marketing_offer", "propstream_owed", "hbs_name")
TRANSCRIPT_KINDS = {"sam", "seller", "barge_in"}


def snapshot(sess) -> dict:
    v = sess.lead.vars or {}
    ev = [{"t": e["t"], "kind": e["kind"], "text": e.get("text", "")}
          for e in sess.events if e.get("kind") in TRANSCRIPT_KINDS]
    cl = getattr(sess, "checklist", None)
    return {
        "id": sess.id,
        "to": sess.lead.to,
        "call_sid": getattr(sess, "call_sid", None),
        "started_at": datetime.fromtimestamp(getattr(sess, "started_wall", time.time()), timezone.utc).isoformat(),
        "elapsed": round(time.monotonic() - sess.t_start, 1),
        "phase": getattr(sess, "phase", "live"),
        "engine": "realtime" if type(sess).__name__ == "RealtimeCallSession" else "chain",
        "mode": "free" if getattr(sess, "free", False) else "script",
        "expressive": bool(getattr(sess, "expressive", False)),
        "voice": v.get("voice") or DEFAULT_VOICE_NAME,
        "created_by": getattr(sess, "created_by", None),
        "seller": {k: v.get(k) for k in SELLER_FIELDS if v.get(k)},
        "answers": dict(cl.slots) if cl else {},
        "transcript": ev[-60:],
        "partial": getattr(sess, "partial", ""),
    }


@router.get("/api/voice-agent/live")
async def live_calls(user: dict = Depends(require_admin)) -> dict:
    return {"calls": [snapshot(s) for s in list(SESSIONS.values()) if not s.ended.is_set()]}


def _ws_user(ws: WebSocket) -> dict | None:
    u = auth.verify_jwt(ws.cookies.get("crm_session"))
    return u if is_admin(u) else None


@router.websocket("/api/voice-agent/live/{sid}/ws")
async def live_ws(ws: WebSocket, sid: str) -> None:
    user = _ws_user(ws)
    if not user:
        await ws.close(code=4401)
        return
    sess = SESSIONS.get(sid)
    if not sess or sess.ended.is_set():
        await ws.close(code=4404)
        return
    await ws.accept()
    viewer = live.subscribe(sid, audio=ws.query_params.get("audio") == "1")
    log.info("live view of %s opened by %s (audio=%s)", sid, user.get("email"), viewer.audio)

    async def pump() -> None:
        await ws.send_text(json.dumps({"type": "snapshot", "call": snapshot(sess)}, default=str))
        while True:
            msg = await viewer.queue.get()
            if msg is None:
                await ws.close(code=1000)
                return
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
            else:
                await ws.send_text(msg)

    async def listen() -> None:
        while True:
            m = await ws.receive_text()
            try:
                d = json.loads(m)
            except ValueError:
                continue
            if "listen" in d:
                viewer.audio = bool(d["listen"])
                log.info("live audio %s for %s by %s", "on" if viewer.audio else "off", sid, user.get("email"))

    tasks = [asyncio.create_task(pump()), asyncio.create_task(listen())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for t in tasks:
            t.cancel()
        live.unsubscribe(sid, viewer)
