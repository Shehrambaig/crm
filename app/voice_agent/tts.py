"""ElevenLabs TTS: eleven_v4_turbo over the text-to-dialogue WebSocket (the real-time
v4 path, ~100 ms to first audio).

One socket per Sam reply: text streams in clause by clause, `close_socket` ends the
reply and `is_final` marks the last audio. Barge-in = just close it. A spare socket is
kept pre-opened and authenticated so a reply never waits on a TLS handshake.

Output is pcm_16000 by default (encoded to mu-law by us after mixing; the docs say PCM
output also avoids server-side buffering). Set VOICE_AGENT_TTS_FORMAT=ulaw_8000 to try
direct mu-law.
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
MODEL = "eleven_v4_turbo"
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

    async def feed(self, text: str, flush: bool = False) -> None:
        if self.closed or not text:
            return
        await self.ws.send(json.dumps({"inputs": [{"text": text, "voice_id": self.voice,
                                                   "new_turn": self.first}]}))
        self.first = False
        if flush:
            await self.ws.send(json.dumps({"flush": True}))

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
                    log.error("tts error: %s", msg)
                    break
                if msg.get("audio"):
                    yield base64.b64decode(msg["audio"])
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

    def __init__(self, voice: str = VOICE_NICK, stability: float | None = 0.4):
        self.voice = voice
        self.stability = stability
        self._next: asyncio.Task | None = None
        self.format = _fmt()

    async def _open(self):
        url = f"{URL}?model_id={MODEL}&output_format={self.format}"
        ws = await websockets.connect(url, max_size=2**22, open_timeout=8, ping_interval=10)
        init = {"voices": [self.voice], "xi_api_key": os.environ["ELEVENLABS_API_KEY"]}
        if self.stability is not None:
            init["voice_settings"] = {"stability": self.stability}
        await ws.send(json.dumps(init))
        return ws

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
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
