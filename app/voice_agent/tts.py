"""ElevenLabs TTS: eleven_v4_turbo over the text-to-dialogue WebSocket (the real-time
v4 path, ~100 ms to first audio).

One socket per Sam reply: text streams in clause by clause, `close_socket` ends the
reply and `is_final` marks the last audio. Barge-in = just close it. A spare socket is
kept pre-opened and authenticated so a reply never waits on a TLS handshake.

Output is pcm_16000 by default (encoded to mu-law by us). Set
VOICE_AGENT_TTS_FORMAT=ulaw_8000 to try direct mu-law (the format ElevenLabs documents
for Twilio; untested on this socket).

The server closes a socket after 20 s without a client message, so the spare sends
{"keep_alive": true} every 8 s until it is used.
"""
from __future__ import annotations

import array
import asyncio
import base64
import json
import logging
import os
from typing import AsyncIterator

import websockets

log = logging.getLogger("voice_agent.tts")

VOICE_NICK = "xKhbyU7E3bC6T89Kn26c"
# Voices that can be picked per call by name ("voice": "patrick"). A raw ElevenLabs voice id works too.
VOICES = {"nick": VOICE_NICK, "patrick": "nrpkgNCrVFdOm3K0SqBQ", "will": "bIHbv24MWmeRgasZH58o",
          "danny": "W93ubvztnBbrUnasPBDG", "eric": "cjVigY5qzO86Huf0OWal",   # patrick = "Boston Patrick" (Boston accent, middle aged)
          "trevor": "69SAlwj2jajrSXUGnYAA",   # "Trevor - Natural Conversational Authentic" (ElevenLabs library, American, middle aged)
          "erikson": "zk0X3tA9s2Z6q362UrZs"}  # instant clone of a team member, made 2026-12-23 from his own call recordings


# Sam's voice when a call names none. The Erikson clone since 2026-12-24 (the user's pick: a voice nobody else uses,
# after "Will sounds generic"). Will was the default 2026-12-22..24; Trevor was set for a few hours and never deployed.
# VOICE_AGENT_VOICE=will (or trevor, nick) puts an earlier one back.
DEFAULT_VOICE = VOICES.get(os.environ.get("VOICE_AGENT_VOICE", "erikson").strip().lower(), VOICES["erikson"])


def pick_voice(name: str | None) -> str:
    n = (name or "").strip()
    if n.lower() in VOICES:
        return VOICES[n.lower()]
    return n if (len(n) == 20 and n.isalnum()) else DEFAULT_VOICE
# v4 Turbo is the real-time model on the raw API and takes audio tags ([warm], [serious]…).
# The hosted expressive Sam's "eleven_v3_conversational" is an Agents-platform model.
MODEL = os.environ.get("VOICE_AGENT_TTS_MODEL", "eleven_v4_turbo")
URL = "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"


def _fmt() -> str:
    return os.environ.get("VOICE_AGENT_TTS_FORMAT", "pcm_16000")


def pcm16k_to_8k(pcm: bytes, carry: list) -> array.array:
    """16 kHz s16le -> 8 kHz by averaging pairs (a cheap low-pass + decimate; fine for
    telephone band). `carry` holds an odd trailing byte/sample across chunks."""
    data = (carry.pop() if carry else b"") + pcm
    if len(data) % 4:
        cut = len(data) - (len(data) % 4)
        carry.append(data[cut:])
        data = data[:cut]
    s = array.array("h")
    s.frombytes(data)
    return array.array("h", ((s[i] + s[i + 1]) >> 1 for i in range(0, len(s), 2)))


class TTSReply:
    """One Sam reply. feed() text as it streams from Claude, finish(), iterate audio()."""

    def __init__(self, ws, voice: str):
        self.ws = ws
        self.voice = voice
        self.first = True
        self.closed = False
        self.error: dict | None = None   # an error frame from the server (reply is silent)
        self.audio_bytes = 0

    async def feed(self, text: str, flush: bool = False) -> None:
        if self.closed or not text:
            return
        await self.ws.send(json.dumps({"inputs": [{"text": text, "voice_id": self.voice,
                                                   "new_turn": self.first}]}))
        self.first = False
        if flush:
            await self.ws.send(json.dumps({"flush": True}))

    async def flush(self) -> None:
        if not self.closed:
            try:
                await self.ws.send(json.dumps({"flush": True}))
            except websockets.ConnectionClosed:
                pass

    async def finish(self) -> None:
        if not self.closed:
            try:
                await self.ws.send(json.dumps({"close_socket": True}))
            except websockets.ConnectionClosed:
                pass

    async def audio(self) -> AsyncIterator[bytes]:
        """Raw audio chunks in the socket's output format."""
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg.get("error"):
                    log.error("tts error: %s", {k: msg.get(k) for k in ("message", "error", "code", "param")})
                    self.error = msg
                    break
                if msg.get("audio"):
                    chunk = base64.b64decode(msg["audio"])
                    self.audio_bytes += len(chunk)
                    yield chunk
                if msg.get("is_final"):
                    break
        except websockets.ConnectionClosed:
            pass

    async def cancel(self) -> None:
        self.closed = True
        try:
            await self.ws.close()
        except Exception:  # noqa: BLE001
            pass


class TTSPool:
    """Keeps one authenticated socket ready. take() returns it and opens the next."""

    def __init__(self, voice: str = DEFAULT_VOICE, stability: float | None = float(os.environ.get("VOICE_AGENT_STABILITY", "0.5")),
                 similarity: float = 0.8):
        self.voice = voice
        self.stability = stability
        self.similarity = similarity   # v4 only; the dialogue socket's other voice setting
        self._next: asyncio.Task | None = None
        self._ka: dict[int, asyncio.Task] = {}
        self.format = _fmt()

    async def _open(self):
        url = f"{URL}?model_id={MODEL}&output_format={self.format}"
        ws = await websockets.connect(url, max_size=2**22, open_timeout=8, ping_interval=10)
        init = {"voices": [self.voice], "xi_api_key": os.environ["ELEVENLABS_API_KEY"]}
        if self.stability is not None:
            # same as the hosted Sam: stability 0.4, similarity 0.8 (speed 1 is the default)
            init["voice_settings"] = {"stability": self.stability, "similarity": self.similarity}
        await ws.send(json.dumps(init))
        self._ka[id(ws)] = asyncio.create_task(self._keepalive(ws))
        return ws

    @staticmethod
    async def _keepalive(ws) -> None:
        try:
            while True:
                await asyncio.sleep(8)
                await ws.send(json.dumps({"keep_alive": True}))
        except Exception:  # noqa: BLE001 - closed or taken
            pass

    @staticmethod
    def _alive(ws) -> bool:
        return getattr(ws, "close_code", None) is None

    def note_error(self, reply: "TTSReply") -> None:
        """A reply came back with an error frame: if it blames voice_settings, drop them."""
        if reply.error and self.stability is not None and any(
                k in json.dumps(reply.error).lower() for k in ("voice_settings", "similarity", "stability")):
            log.warning("tts rejected voice_settings; continuing without them")
            self.stability = None

    def warm(self) -> None:
        if self._next is None or self._next.done() and self._next.exception():
            self._next = asyncio.create_task(self._open())

    async def take(self) -> TTSReply:
        self.warm()
        task, self._next = self._next, None
        try:
            ws = await task
        except Exception as e:  # noqa: BLE001 - retry once without voice_settings
            log.warning("tts open failed (%s); retrying plain", e)
            self.stability = None
            ws = await self._open()
        if not self._alive(ws):  # the spare died while waiting (idle timeout, network)
            log.info("spare tts socket was closed; opening a fresh one")
            ws = await self._open()
        ka = self._ka.pop(id(ws), None)
        if ka:
            ka.cancel()
        self.warm()
        return TTSReply(ws, self.voice)

    async def render(self, text: str) -> bytes:
        """Whole utterance -> raw audio (for pre-rendered lines: opener, 'Hello?', fillers)."""
        r = await self.take()
        await r.feed(text)
        await r.finish()
        out = bytearray()
        async for chunk in r.audio():
            out += chunk
        return bytes(out)

    async def close(self) -> None:
        if self._next:
            t = self._next
            self._next = None
            try:
                ws = await asyncio.wait_for(t, 3)
                ka = self._ka.pop(id(ws), None)
                if ka:
                    ka.cancel()
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
