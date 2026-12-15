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

KEYTERMS = [
    "360 Homes", "foreclosure", "sheriff sale", "auction", "HELOC", "lien", "probate",
    "executor", "bankruptcy", "mortgage", "escrow", "tenant", "month to month",
    "square feet", "PropStream", "Zillow", "payoff", "past due",
]


class ScribeStream:
    """One per call. on_partial(text, turn_probability) and on_commit(text) are sync callbacks."""

    def __init__(self, on_partial, on_commit, *, previous_text: str = ""):
        self.on_partial = on_partial
        self.on_commit = on_commit
        self.previous_text = previous_text[:50]
        self._ws = None
        self._reader: asyncio.Task | None = None
        self._first = True
        self.connected = asyncio.Event()
        self.last_partial_at = 0.0

    async def connect(self) -> None:
        q = [("model_id", "scribe_v3_live"), ("audio_format", "ulaw_8000"),
             ("commit_strategy", "manual"), ("language_code", "en")]
        q += [("keyterms", k) for k in KEYTERMS]
        url = f"{URL}?{urlencode(q)}"
        self._ws = await websockets.connect(
            url, additional_headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
            max_size=2**22, ping_interval=15, open_timeout=8,
        )
        self._reader = asyncio.create_task(self._read())
        self.connected.set()

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                mt = msg.get("message_type")
                if mt == "partial_transcript":
                    self.last_partial_at = time.monotonic()
                    self.on_partial(msg.get("text", ""), msg.get("turn_probability"))
                elif mt == "committed_transcript":
                    self.on_commit(msg.get("text", ""))
                elif mt in ("error", "auth_error", "quota_exceeded", "input_error") or "error" in (mt or ""):
                    log.error("scribe error: %s", msg)
        except websockets.ConnectionClosed:
            pass
        except Exception:  # noqa: BLE001
            log.exception("scribe reader crashed")

    async def send_audio(self, ulaw: bytes) -> None:
        if not self._ws:
            return
        msg = {"message_type": "input_audio_chunk",
               "audio_base_64": base64.b64encode(ulaw).decode(),
               "commit": False, "sample_rate": 8000}
        if self._first and self.previous_text:
            msg["previous_text"] = self.previous_text
        self._first = False
        try:
            await self._ws.send(json.dumps(msg))
        except websockets.ConnectionClosed:
            pass

    async def commit(self) -> None:
        if self._ws:
            try:
                await self._ws.send(json.dumps({"message_type": "commit"}))
            except websockets.ConnectionClosed:
                pass

    async def close(self) -> None:
        if self._ws:
            await self._ws.close()
        if self._reader:
            self._reader.cancel()
