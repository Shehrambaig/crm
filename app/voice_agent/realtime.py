"""Sam on ElevenLabs Realtime (speech to speech), as a per-call test mode.

One model hears the seller and answers in audio: no transcriber, no separate voice, no
text step. Twilio's mu-law frames go straight in and the model's mu-law audio goes
straight to the same Playout clock the chain uses (line hiss, stereo recording).

What stays ours: the checklist (the model saves answers through `record_answers`, code
decides what is missing), the pass-off guard, the test-number allowlist, the recording.
What we give up here: there is no text to screen before it is spoken, and turn-taking is
the model's own.

Chosen per call with mode "realtime" (free-conversation rules) or "realtime-script".
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
import uuid

import httpx
import websockets

from . import g711, live
from .checklist import Checklist
from .llm import TOOLS, build_system
from .playout import Playout

log = logging.getLogger("voice_agent.realtime")

MODEL = os.environ.get("VOICE_AGENT_REALTIME_MODEL", "eleven_realtime_v1_max")
VOICE = os.environ.get("VOICE_AGENT_REALTIME_VOICE", "xKhbyU7E3bC6T89Kn26c")   # Nick, same as the chain
EAGERNESS = os.environ.get("VOICE_AGENT_REALTIME_EAGERNESS", "medium")
MINT_URL = "https://api.elevenlabs.io/v1/convai/realtime/client_secrets"
WS_URL = "wss://api.elevenlabs.io/v1/convai/realtime"
MAX_CALL_SECS = float(os.environ.get("VOICE_AGENT_MAX_CALL_SECS", "1500"))
SILENCE_NUDGE = float(os.environ.get("VOICE_AGENT_REALTIME_NUDGE", "10"))
VOICE_DBFS = -42.0   # inbound frames louder than this count as the seller talking (for reply timing)

ADDENDUM = """
# How this call runs (speech to speech)
- You hear the seller directly and everything you produce is spoken aloud to them. Never voice reasoning, a plan, or a note about these rules.
- When the person answers, YOU give the opener, once: greet them by first name, say you are Sam with Auction-Proof, and check that they reached out about possibly selling the place on their street. Then check that now is an okay time.
- SAVING ANSWERS ON THIS CALL (this replaces the "say your line first" rule): when the seller gives a fact, call `record_answers` FIRST, silently, with nothing spoken. Its result is the CALL STATE note: read it, never say it, then speak your next line. Never speak and save in the same reply.
- You are only ever Sam. Never speak the seller's side or answer your own question. After you ask something, stop and wait for the seller.
- Speak in one even, friendly tone for the whole call. No sighs, hums or laughs.
"""


def is_realtime(vars_: dict | None) -> bool:
    return str((vars_ or {}).get("mode") or "").strip().lower().startswith("realtime")


def instructions(vars_: dict) -> str:
    """The chain's rules, minus the parts that only make sense with a text step."""
    v = dict(vars_)
    v["mode"] = "script" if "script" in str(vars_.get("mode") or "").lower() else "free"
    text = "\n\n".join(b["text"] for b in build_system(v, text_actions=False))
    out = []
    for line in text.split("\n"):
        if line.startswith(("- OUTPUT FORMAT", "- You do NOT speak first", "- Every reply has a spoken line")):
            continue
        out.append(line)
    return "\n".join(out) + "\n" + ADDENDUM


def tools() -> list[dict]:
    return [{"type": "function", "name": t["name"], "description": t.get("description", ""),
             "parameters": t["input_schema"]} for t in TOOLS]


class RealtimeCallSession:
    """Same surface as CallSession, as far as routes.py and the test harnesses use it."""

    def __init__(self, lead, *, session_id: str | None = None):
        self.id = session_id or uuid.uuid4().hex[:16]
        self.lead = lead
        self.free = "script" not in str(lead.vars.get("mode") or "").lower()
        self.checklist = Checklist(lead.vars, core_only=self.free)
        self.events: list[dict] = []
        self.t_start = time.monotonic()
        self.started_wall = time.time()
        self.ended = asyncio.Event()
        self.outcome: dict | None = None
        self.playout: Playout | None = None
        self.call_sid: str | None = None
        self.created_by: str | None = None
        self.cutins = 0
        self.reply_task = None            # (harness compatibility)
        self.responding = False           # the model is producing a reply
        self.nudges = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
        self._ws = None
        self._ready: asyncio.Task | None = None
        self._tasks: list[asyncio.Task] = []
        self._send_lock = asyncio.Lock()
        self._user_stopped_at: float | None = None
        self._awaiting_first_audio = False
        self._last_activity = time.monotonic()
        self._resp = {"text": "", "tools": [], "audio_bytes": 0, "item": None}
        self._ending = False
        self.user_speaking = False
        self._last_voice_in = 0.0
        self._voice_since_reply = False
        self._cancel_auto_until = 0.0
        self._dropping = False
        self._created_seq = 0

    # ------------------------------------------------------------------ helpers
    def _ev(self, kind: str, **kw) -> None:
        entry = {"t": round(time.monotonic() - self.t_start, 3), "kind": kind, **kw}
        self.events.append(entry)
        live.event(self.id, entry)

    async def _send(self, obj: dict) -> None:
        if self._ws is None:
            return
        async with self._send_lock:
            try:
                await self._ws.send(json.dumps(obj))
            except Exception as e:  # noqa: BLE001
                log.warning("realtime send failed: %s", e)

    def _session_body(self) -> dict:
        return {
            "type": "realtime", "model": MODEL, "instructions": instructions(self.lead.vars),
            "output_modalities": ["audio"], "tools": tools(),
            "audio": {
                "input": {"format": {"type": "audio/pcmu"},
                          "turn_detection": {"type": "semantic_vad", "eagerness": EAGERNESS}},
                "output": {"format": {"type": "audio/pcmu"}, "voice": VOICE},
            },
        }

    # ------------------------------------------------------------------ lifecycle
    def prepare(self) -> None:
        """Mint the session and open the socket while the phone rings."""
        self._ready = asyncio.create_task(self._connect())

    async def _connect(self) -> None:
        t = time.perf_counter()
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(MINT_URL, headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
                             json={"session": self._session_body(),
                                   "expires_after": {"anchor": "created_at", "seconds": 600}})
        if r.status_code != 200:
            raise RuntimeError(f"realtime mint failed: {r.status_code} {r.text[:300]}")
        self._ws = await websockets.connect(
            WS_URL, additional_headers={"Authorization": f"Bearer {r.json()['value']}"},
            open_timeout=10, max_size=2**23, ping_interval=10)
        self._ev("realtime_ready", ms=round((time.perf_counter() - t) * 1000), model=MODEL)
        self._tasks.append(asyncio.create_task(self._recv()))

    async def on_start(self, stream_sid: str, call_sid: str, send_json) -> None:
        self.call_sid = self.call_sid or call_sid
        if self._ready is None:
            self.prepare()
        try:
            await self._ready
        except Exception as e:  # noqa: BLE001
            log.exception("realtime connect failed")
            self.outcome = {"outcome": "error", "reason": f"realtime connect failed: {e}"[:300]}
            self.playout = Playout(send_json)
            self.playout.on_stall = lambda ms, speaking: self._ev("clock_late", ms=ms, speaking=speaking)
            self.playout.start(stream_sid)
            await self._shutdown("realtime_connect_failed")
            return
        self.playout = Playout(send_json)
        self.playout.tap = lambda side, frame, voice=None: live.tap(self.id, side, frame, voice)
        self.playout.start(stream_sid)
        self._last_activity = time.monotonic()
        self._ev("connected", call_sid=call_sid)
        self._tasks.append(asyncio.create_task(self._tick()))

    async def on_media(self, payload: str, ts: int | None) -> None:
        if not self.playout or self._ws is None or self.ended.is_set():
            return
        data = self.playout.add_inbound(payload, ts)   # caller side of the recording
        if g711.rms_dbfs(data) > VOICE_DBFS:
            self._last_voice_in = time.monotonic()
            self._voice_since_reply = True
        await self._send({"type": "input_audio_buffer.append", "audio": payload})

    def on_mark(self, label: str) -> None:
        if self.playout:
            self.playout.handle_mark(label)

    async def on_stop(self) -> None:
        await self._shutdown("stream_stopped")

    async def _shutdown(self, why: str) -> None:
        if self.ended.is_set():
            return
        self.ended.set()
        self._ev("usage", **self.usage)
        self._ev("end", why=why)
        cur = asyncio.current_task()
        for t in self._tasks:
            if t is not cur and not t.done():
                t.cancel()
        if self._ready and not self._ready.done():
            self._ready.cancel()
        if self.playout:
            await asyncio.sleep(0.3)
            await self.playout.stop()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ timers
    async def _tick(self) -> None:
        while not self.ended.is_set():
            await asyncio.sleep(0.5)
            now = time.monotonic()
            if now - self.t_start > MAX_CALL_SECS:
                self.outcome = self.outcome or {"outcome": "time_limit", "answers": dict(self.checklist.slots)}
                await self._shutdown("time_limit")
                return
            busy = (self.responding or self.user_speaking or now - self._last_voice_in < 1.0
                    or bool(self.playout and self.playout.speaking))
            if busy:
                self._last_activity = now
            elif now - self._last_activity >= SILENCE_NUDGE and not self._ending:
                self.nudges += 1
                self._last_activity = now
                if self.nudges > 3:
                    self.outcome = self.outcome or {"outcome": "no_response", "answers": dict(self.checklist.slots)}
                    await self._shutdown("silence")
                    return
                self._ev("silence_nudge", n=self.nudges)
                await self._send({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "system",
                    "content": [{"type": "input_text", "text":
                                 f"[SYSTEM: silence for {int(SILENCE_NUDGE)} seconds ({self.nudges} of 3). "
                                 "Check briefly that they are still there; after the third, say goodbye and call end_call.]"}]}})
                await self._send({"type": "response.create"})

    # ------------------------------------------------------------------ server events
    async def _recv(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    await self._on_event(json.loads(raw))
                except Exception:  # noqa: BLE001
                    log.exception("realtime event failed")
        except Exception as e:  # noqa: BLE001
            log.warning("realtime socket closed: %s", e)
        if not self.ended.is_set():
            self.outcome = self.outcome or {"outcome": "error", "reason": "realtime connection lost",
                                            "answers": dict(self.checklist.slots)}
            await self._shutdown("realtime_lost")

    async def _on_event(self, m: dict) -> None:
        t = m.get("type", "")
        if t == "input_audio_buffer.speech_started":
            self._last_activity = time.monotonic()
            self.nudges = 0
            self.user_speaking = True
            self._cancel_auto_until = 0.0
            if self.playout and (self.playout.speaking or self.responding) and not self._ending:
                # The seller spoke over Sam: stop what has not been played yet.
                total_ms = self._resp["audio_bytes"] / 8
                left_ms = self.playout.queued_ms()
                await self.playout.clear()
                self._ev("barge_in", heard_ms=round(max(0.0, total_ms - left_ms)))
                if self._resp["item"]:
                    await self._send({"type": "conversation.item.truncate", "item_id": self._resp["item"],
                                      "content_index": 0, "audio_end_ms": int(max(0.0, total_ms - left_ms))})
        elif t == "input_audio_buffer.speech_stopped":
            self._user_stopped_at = time.monotonic()
            self.user_speaking = False
            self._last_activity = self._user_stopped_at
        elif t == "conversation.item.input_audio_transcription.completed":
            self._ev("seller", text=(m.get("transcript") or "").strip(), cutin=False)
        elif t == "response.created":
            self._created_seq += 1
            if time.monotonic() < self._cancel_auto_until:
                # Sam already spoke in the reply that saved the answer: a follow-up now would have
                # him talking to himself (or as the seller). Stop it and drop its audio.
                self._cancel_auto_until = 0.0
                self._dropping = True
                self._ev("auto_reply_cancelled")
                await self._send({"type": "response.cancel"})
                return
            self.responding = True
            self._resp = {"text": "", "tools": [], "audio_bytes": 0, "item": None}
        elif t == "response.output_item.added":
            item = m.get("item") or {}
            if item.get("type") == "message":
                self._resp["item"] = item.get("id")
        elif t == "response.output_audio.delta":
            data = base64.b64decode(m.get("delta") or "")
            if not data or self.ended.is_set() or not self.playout or self._dropping:
                return
            if self._voice_since_reply and self._last_voice_in:
                self._ev("first_audio", ms=round((time.monotonic() - self._last_voice_in) * 1000))
            self._voice_since_reply = False
            self._resp["audio_bytes"] += len(data)
            self.playout.enqueue(data)
        elif t == "response.output_audio_transcript.done":
            if not self._dropping:
                self._resp["text"] += (m.get("transcript") or "")
        elif t == "response.function_call_arguments.done":
            try:
                args = json.loads(m.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            if not self._dropping:
                await self._tool(m.get("call_id") or "", m.get("name") or "", args if isinstance(args, dict) else {})
        elif t == "response.done":
            if self._dropping:
                self._dropping = False
                return
            await self._response_done(m.get("response") or {})
        elif t == "error":
            self._ev("realtime_error", detail=json.dumps(m.get("error") or m)[:400])

    async def _tool(self, call_id: str, name: str, args: dict) -> None:
        self._resp["tools"].append(name)
        result = "ok"
        if name == "record_answers":
            changed = self.checklist.record(args)
            if changed:
                self._ev("answers", saved={k: self.checklist.slots[k] for k in changed})
            result = "saved\n" + self.checklist.note()
        elif name == "end_call":
            outcome = dict(args)
            if outcome.get("outcome") == "pass_off":
                # The model proposes; code decides (same guard as the chain).
                miss, contra, block = (self.checklist.missing(), self.checklist.contradictions(),
                                       self.checklist.blockers())
                outcome["checklist_missing"] = miss
                outcome["checklist_contradictions"] = contra
                outcome["checklist_blockers"] = block
                if self.free and self.checklist.sale_set() and (miss or block):
                    outcome["urgent_handoff"] = True
                elif miss or contra or block:
                    outcome["model_outcome"] = "pass_off"
                    outcome["outcome"] = "pass_off_blocked"
            outcome["answers"] = dict(self.checklist.slots)
            self.outcome = outcome
            self._ending = True
        elif name == "voicemail_detected":
            self.outcome = {"outcome": "voicemail", **args}
            self._ending = True
        await self._send({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": call_id, "output": result}})
        if (self._resp["audio_bytes"] > 0 or self._resp["text"].strip()) and not self._ending:
            self._cancel_auto_until = time.monotonic() + 2.0

    async def _response_done(self, resp: dict) -> None:
        u = resp.get("usage") or {}
        self.usage["input_tokens"] += int(u.get("input_tokens") or 0)
        self.usage["output_tokens"] += int(u.get("output_tokens") or 0)
        self.usage["cached_tokens"] += int((u.get("input_token_details") or {}).get("cached_tokens") or 0)
        text, tools_ = self._resp["text"].strip(), list(self._resp["tools"])
        spoke = bool(text) or self._resp["audio_bytes"] > 0
        if spoke or tools_:
            self._ev("sam", text=text, tools=tools_, status=resp.get("status"))
        self.responding = False
        self._last_activity = time.monotonic()
        if self._ending:
            _t = asyncio.create_task(self._finish())
            self._tasks.append(_t)
        elif tools_ and not spoke:
            # Saved first, as instructed: the spoken line comes next. The server usually starts it by
            # itself once it has the tool result; if it has not within a moment, ask for it.
            self._tasks.append(asyncio.create_task(self._ensure_followup(self._created_seq)))

    async def _ensure_followup(self, seq: int) -> None:
        await asyncio.sleep(0.7)
        if self._created_seq == seq and not self.ended.is_set() and not self.user_speaking:
            self._ev("followup_requested")
            await self._send({"type": "response.create"})

    async def _finish(self) -> None:
        """Let the goodbye play out, then hang up."""
        t0 = time.monotonic()
        while self.playout and self.playout.speaking and time.monotonic() - t0 < 20:
            await asyncio.sleep(0.05)
        await self._shutdown("voicemail" if (self.outcome or {}).get("outcome") == "voicemail" else "end_call")
