"""Bland Speech as Sam's voice (the "mouth" only): our ears, Sonnet, rules and checklist stay.

Realtime endpoint wss://api.bland.ai/v2/tts/ws. ONE socket for the whole call (the account allows one
generation at a time, and the voice stays warm between replies): `init` (voice, mu-law 8 kHz = the phone line's own format), then text
deltas as `speak`, `end_of_turn` when Claude is done; audio comes back as raw binary
frames until `utterance_end`. Each reply is a turn (`context_id`) on that socket; a new turn preempts the old one.

Chosen per call (lead "voice": "bland") or VOICE_AGENT_TTS=bland.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import AsyncIterator

import websockets

log = logging.getLogger("voice_agent.tts_bland")

URL = "wss://api.bland.ai/v2/tts/ws"
VOICE_AARON = "324ac45f-b378-45f0-b3f4-bbb04a2584a6"   # the Bland voice the user picked (BTTS v3)


def _key() -> str:
    k = os.environ.get("BLAND_API_KEY") or os.environ.get("bland_api")
    if not k:
        raise RuntimeError("Bland API key not set (BLAND_API_KEY / bland_api)")
    return k


def use_bland(vars_: dict | None = None) -> bool:
    v = str((vars_ or {}).get("voice") or os.environ.get("VOICE_AGENT_TTS", "")).strip().lower()
    return v == "bland"


class BlandReply:
    """One Sam reply = one turn (context_id) on the call's shared socket."""

    def __init__(self, pool: "BlandPool"):
        self.pool = pool
        self.cid = uuid.uuid4().hex
        self.closed = False
        self.error: dict | None = None
        self.audio_bytes = 0
        self._sent = False
        self._done = asyncio.Event()

    async def feed(self, text: str, flush: bool = False) -> None:   # (Bland finds its own speech boundaries)
        if self.closed or not text:
            return
        self._sent = True
        await self.pool.send({"type": "speak", "context_id": self.cid, "text": text})

    async def flush(self) -> None:   # Bland speaks as text arrives
        pass

    async def finish(self) -> None:
        if self.closed:
            return
        if self._sent:
            await self.pool.send({"type": "end_of_turn", "context_id": self.cid})
        else:                           # nothing to say: no utterance_end will come
            self._done.set()

    async def audio(self) -> AsyncIterator[bytes]:
        q = self.pool.queue_for(self.cid)
        try:
            while not self._done.is_set() or not q.empty():
                get = asyncio.ensure_future(q.get())
                done = asyncio.ensure_future(self._done.wait())
                finished, _ = await asyncio.wait({get, done}, return_when=asyncio.FIRST_COMPLETED)
                if get in finished:
                    done.cancel()
                    item = get.result()
                    if item is None:
                        break
                    if isinstance(item, dict):
                        self.error = item
                        break
                    self.audio_bytes += len(item)
                    yield item
                else:
                    get.cancel()
        finally:
            self.pool.drop(self.cid)

    async def cancel(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._done.set()
        if self._sent:
            await self.pool.send({"type": "cancel", "context_id": self.cid})


class BlandPool:
    format = "ulaw_8000"

    def __init__(self, voice: str | None = None):
        self.voice = voice or os.environ.get("VOICE_AGENT_BLAND_VOICE", VOICE_AARON)
        self.stability = float(os.environ.get("VOICE_AGENT_BLAND_STABILITY", "0.7"))
        self.expressiveness = float(os.environ.get("VOICE_AGENT_BLAND_EXPRESSIVENESS", "0.4"))
        self._ws = None
        self._opening: asyncio.Task | None = None
        self._reader: asyncio.Task | None = None
        self._queues: dict[str, asyncio.Queue] = {}
        self._active: str | None = None
        self._send_lock = asyncio.Lock()
        self._render_lock = asyncio.Lock()
        self._closed = False

    # -- connection --------------------------------------------------------------
    async def _open(self):
        ws = await websockets.connect(URL, additional_headers={"Authorization": f"Bearer {_key()}"},
                                      max_size=2**22, open_timeout=8, ping_interval=10)
        await ws.send(json.dumps({"type": "init", "voice": self.voice,
                                  "audio": {"encoding": "mulaw", "sample_rate": 8000},
                                  "controls": {"expressiveness": self.expressiveness, "stability": self.stability}}))
        while True:
            raw = await asyncio.wait_for(ws.recv(), 8)
            if isinstance(raw, (bytes, bytearray)):
                continue
            msg = json.loads(raw)
            if msg.get("type") == "ready":
                break
            if msg.get("type") == "error" or msg.get("code"):
                await ws.close()
                raise RuntimeError(f"bland tts init failed: {str(msg)[:200]}")
        self._ws = ws
        self._reader = asyncio.create_task(self._read(ws))
        return ws

    async def _ensure(self):
        if self._ws is not None and getattr(self._ws, "close_code", None) is None:
            return self._ws
        if self._opening is None or self._opening.done():
            self._opening = asyncio.create_task(self._open())
        return await self._opening

    async def _read(self, ws) -> None:
        """Route audio to the turn it belongs to: every binary frame between a turn's
        utterance_start and utterance_end is that turn's."""
        try:
            async for raw in ws:
                if isinstance(raw, (bytes, bytearray)):
                    q = self._queues.get(self._active or "")
                    if q is not None:
                        q.put_nowait(bytes(raw))
                    continue
                msg = json.loads(raw)
                t, cid = msg.get("type"), msg.get("context_id")
                if t == "utterance_start":
                    self._active = cid
                elif t == "utterance_end":
                    q = self._queues.get(cid or "")
                    if q is not None:
                        q.put_nowait(msg if msg.get("reason") == "failed" else None)
                    if self._active == cid:
                        self._active = None
                elif t == "error":
                    log.error("bland tts error: %s", {k: msg.get(k) for k in ("code", "message")})
                    q = self._queues.get(cid or self._active or "")
                    if q is not None:
                        q.put_nowait(msg)
        except Exception as e:  # noqa: BLE001
            log.warning("bland tts socket closed: %s", e)
        finally:
            for q in self._queues.values():      # nobody may wait forever on a dead socket
                q.put_nowait({"type": "error", "code": "socket_closed"})
            if self._ws is ws:
                self._ws = None

    async def send(self, obj: dict) -> None:
        ws = await self._ensure()
        async with self._send_lock:
            try:
                await ws.send(json.dumps(obj))
            except websockets.ConnectionClosed:
                self._ws = None

    def queue_for(self, cid: str) -> asyncio.Queue:
        return self._queues.setdefault(cid, asyncio.Queue())

    def drop(self, cid: str) -> None:
        self._queues.pop(cid, None)

    # -- the same surface as TTSPool ----------------------------------------------
    def note_error(self, reply) -> None:
        pass

    def warm(self) -> None:
        if not self._closed and self._ws is None and (self._opening is None or self._opening.done()):
            self._opening = asyncio.create_task(self._open())

    async def take(self) -> BlandReply:
        await self._ensure()
        r = BlandReply(self)
        self.queue_for(r.cid)           # registered before any text is sent, so no audio is missed
        return r

    async def render(self, text: str) -> bytes:
        async with self._render_lock:   # one generation at a time on this account
            r = await self.take()
            await r.feed(text)
            await r.finish()
            out = bytearray()
            async for chunk in r.audio():
                out += chunk
            return bytes(out)

    async def close(self) -> None:
        self._closed = True
        if self._opening and not self._opening.done():
            self._opening.cancel()
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.send(json.dumps({"type": "close"}))
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        if self._reader:
            self._reader.cancel()
