"""ElevenLabs Scribe v3 Live realtime STT over the raw WebSocket.

We feed Twilio's mu-law 8 kHz frames straight in (audio_format=ulaw_8000, no resampling)
and use commit_strategy=manual: OUR turn manager decides when a segment ends, using
`turn_probability` from every partial plus our own silence timer. That is what lets us
beat the hosted platform's turn-taking (see session.py).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from urllib.parse import urlencode

import websockets

log = logging.getLogger("voice_agent.stt")

URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"

# The hosted Sam's keyword list, plus ours.
KEYTERMS = [
    "Auction-Proof", "probate", "executor", "HELOC", "foreclosure", "lien", "bankruptcy",
    "square feet", "Zillow", "Redfin", "payoff statement", "past due", "arrears",
    "months behind", "auction", "mortgage", "principal", "reverse mortgage", "tenant",
    "Section 8", "appraisal", "listed", "realtor", "title", "deed", "inherited", "septic",
    "foundation", "roof", "sheriff sale", "escrow", "month to month", "PropStream", "payoff",
    # Everyday answers to the script's either-or questions. Call 39: "it's occupied" came back as "it's auctioned",
    # because "auction" was on this list and "occupied" was not.
    "occupied", "vacant", "owner occupied", "rented out", "current", "behind",
]


MIN_COMMIT_BYTES = 3200  # 0.4 s of 8 kHz mu-law; Scribe's floor is 0.3 s


class ScribeStream:
    """One per call. on_partial(text, turn_probability) and on_commit(text) are sync callbacks."""

    def __init__(self, on_partial, on_commit, *, previous_text: str = "", on_closed=None, on_no_commit=None,
                 extra_keyterms: list[str] | None = None, language: str = "en"):
        self.language = language if language in ("en", "es") else "en"
        self.on_partial = on_partial
        self.on_commit = on_commit
        self.on_no_commit = on_no_commit   # (reason): a commit we sent will get no committed_transcript back
        self.on_closed = on_closed          # called once if the socket dies on its own
        self.previous_text = previous_text[-50:]  # docs: best under 50 chars; the tail is what matters
        self.keyterms = KEYTERMS + [k for k in (extra_keyterms or []) if k and k.strip()][:20]
        self._closing = False
        self._started = asyncio.Event()
        self._ws = None
        self._reader: asyncio.Task | None = None
        self._uncommitted = 0
        self._first = True
        self.connected = asyncio.Event()
        self.last_partial_at = 0.0

    async def connect(self) -> None:
        q = [("model_id", "scribe_v3_live"), ("audio_format", "ulaw_8000"),
             ("commit_strategy", "manual"), ("language_code", self.language)]
        if os.environ.get("VOICE_AGENT_FILTER_BACKGROUND", "1") != "0":
            q.append(("filter_background_audio", "true"))  # hosted Sam: background voice detection on
        q += [("keyterms", k) for k in self.keyterms]
        url = f"{URL}?{urlencode(q)}"
        self._ws = await websockets.connect(
            url, additional_headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
            max_size=2**22, ping_interval=15, open_timeout=8,
        )
        self._reader = asyncio.create_task(self._read())
        try:  # the SDK examples only send audio after session_started; don't hang on it
            await asyncio.wait_for(self._started.wait(), 2.0)
        except asyncio.TimeoutError:
            log.warning("scribe: no session_started within 2s; sending audio anyway")
        self.connected.set()

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                mt = msg.get("message_type")
                if mt == "session_started":
                    log.info("scribe session: %s", msg.get("config"))
                    self._started.set()
                elif mt == "partial_transcript":
                    self.last_partial_at = time.monotonic()
                    self.on_partial(msg.get("text", ""), msg.get("turn_probability"))
                elif mt == "committed_transcript":
                    self.on_commit(msg.get("text", ""))
                elif msg.get("error") or "error" in (mt or "") or mt in (
                        "quota_exceeded", "commit_throttled", "rate_limited", "invalid_request",
                        "session_time_limit_exceeded", "queue_overflow", "resource_exhausted",
                        "chunk_size_exceeded", "insufficient_audio_activity", "unaccepted_terms"):
                    # commit_throttled / insufficient_audio_activity are harmless; the rest precede a close
                    (log.info if mt in ("commit_throttled", "insufficient_audio_activity") else log.error)(
                        "scribe %s: %s", mt, msg)
                    if mt in ("commit_throttled", "insufficient_audio_activity") and self.on_no_commit:
                        self.on_no_commit(mt)
                elif mt == "warning":
                    log.warning("scribe warning: %s", msg)
        except websockets.ConnectionClosed:
            pass
        except Exception:  # noqa: BLE001
            log.exception("scribe reader crashed")
        if not self._closing and self.on_closed:
            log.error("scribe socket closed mid-call")
            self.on_closed()

    async def send_audio(self, ulaw: bytes) -> None:
        if not self._ws:
            return
        msg = {"message_type": "input_audio_chunk",
               "audio_base_64": base64.b64encode(ulaw).decode(),
               "commit": False, "sample_rate": 8000}
        if self._first and self.previous_text:
            msg["previous_text"] = self.previous_text
        self._first = False
        self._uncommitted += len(ulaw)
        try:
            await self._ws.send(json.dumps(msg))
        except websockets.ConnectionClosed:
            pass

    async def commit(self) -> bool:
        """Scribe CLOSES the session if a commit arrives with under 0.3 s of uncommitted audio
        (seen live: two commits 40 ms apart dropped the socket mid-call). Skip those."""
        if self._uncommitted < MIN_COMMIT_BYTES:
            return False
        if self._ws:
            self._uncommitted = 0
            try:
                # The form the API reference and the SDK use: an empty audio chunk with commit=true.
                await self._ws.send(json.dumps({"message_type": "input_audio_chunk", "audio_base_64": "",
                                                "commit": True, "sample_rate": 8000}))
            except websockets.ConnectionClosed:
                pass
        return True

    async def close(self) -> None:
        self._closing = True
        if self._ws:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
        if self._reader:
            self._reader.cancel()
