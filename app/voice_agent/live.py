"""Live view of Sam's calls, for the /agents page.

The call code calls three cheap functions:

    tap(sid, side, ulaw_frame)   every 20 ms audio frame, side = "seller" | "sam"
    event(sid, kind, entry)      the session's event log (transcript lines, answers, end…)
    partial(sid, text)           the seller's words as they are being transcribed

Each returns at once when nobody is watching that call, so a call without a viewer pays one
dict lookup per frame. With a viewer, every 50 ms of audio per side becomes one meter frame:
loudness 0..1 plus BANDS log-spaced frequency bands 0..1 (the wave between the two orbs).
A viewer who presses Listen also gets the raw mu-law frames as binary WebSocket messages:
byte 0 = side (0 seller, 1 Sam), then 160 bytes of 8 kHz mu-law.

Viewers never slow the call: each has a bounded queue, and when a slow browser falls behind
its oldest messages are dropped instead of the call waiting.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass, field

from . import g711

log = logging.getLogger("voice_agent.live")

try:  # numpy is on the box (the listening models need it); without it the wave shows loudness only
    import numpy as np
except Exception:  # noqa: BLE001
    np = None

RATE = 8000
WIN = 400                # samples per meter frame: 50 ms -> 20 frames a second per side
NFFT = 512
BANDS = 24
LO_HZ, HI_HZ = 90.0, 3800.0
DB_FLOOR, DB_CEIL = -72.0, -12.0      # band energy mapped onto 0..1 between these
LEVEL_FLOOR, LEVEL_CEIL = -60.0, -10.0
QUEUE_MAX = 400          # ~4 s of meter frames for one call; audio frames are dropped first
SIDE_CODE = {"seller": 0, "sam": 1}

# Session events forwarded to the page (the rest are timing detail for the call review).
EVENT_KINDS = {
    "connected", "ringing", "sam", "seller", "barge_in", "answers", "end", "first_audio",
    "typing", "filler", "paused", "resumed", "turn_text_corrected", "tone_eased", "rant_check",
}


def _band_edges() -> list[tuple[int, int]]:
    """FFT bin ranges for BANDS log-spaced bands between LO_HZ and HI_HZ (each at least one bin)."""
    hz_per_bin = RATE / NFFT
    edges = [LO_HZ * (HI_HZ / LO_HZ) ** (i / BANDS) for i in range(BANDS + 1)]
    out = []
    for a, b in zip(edges, edges[1:]):
        lo = max(1, int(a / hz_per_bin))
        hi = max(lo + 1, int(math.ceil(b / hz_per_bin)))
        out.append((lo, hi))
    return out


_EDGES = _band_edges()
_WINDOW = np.hanning(WIN).astype("float32") if np is not None else None


def _scale(db: float, lo: float, hi: float) -> float:
    return round(min(1.0, max(0.0, (db - lo) / (hi - lo))), 3)


def meter(ulaw: bytes) -> tuple[float, list[float]]:
    """(loudness 0..1, BANDS band levels 0..1) for one window of mu-law audio."""
    pcm = g711.ulaw_to_pcm(ulaw)
    if np is None:
        s = sum(x * x for x in pcm) / max(1, len(pcm))
        db = 10 * math.log10(s / (32768.0 ** 2) + 1e-12)
        return _scale(db, LEVEL_FLOOR, LEVEL_CEIL), []
    x = np.frombuffer(pcm.tobytes(), dtype=np.int16).astype("float32") / 32768.0
    rms_db = 10 * math.log10(float(np.mean(x * x)) + 1e-12)
    if len(x) == WIN:
        x = x * _WINDOW
    spec = np.abs(np.fft.rfft(x, NFFT)) / (WIN / 2)
    bands = []
    for lo, hi in _EDGES:
        e = float(np.mean(spec[lo:hi] ** 2)) + 1e-12
        bands.append(_scale(10 * math.log10(e), DB_FLOOR, DB_CEIL))
    return _scale(rms_db, LEVEL_FLOOR, LEVEL_CEIL), bands


@dataclass(eq=False)
class Viewer:
    audio: bool = False
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_MAX))

    def put(self, msg) -> None:
        q = self.queue
        if q.full():
            try:
                q.get_nowait()      # drop the oldest: a live view wants the present, not a backlog
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(msg)


_viewers: dict[str, set[Viewer]] = {}
_bufs: dict[tuple[str, str], bytearray] = {}
_voice: dict[str, bool] = {}          # sid -> Sam's last frame carried voice (not just the line bed)


def watching(sid: str) -> bool:
    return bool(_viewers.get(sid))


def subscribe(sid: str, audio: bool = False) -> Viewer:
    v = Viewer(audio=audio)
    _viewers.setdefault(sid, set()).add(v)
    return v


def unsubscribe(sid: str, v: Viewer) -> None:
    s = _viewers.get(sid)
    if s:
        s.discard(v)
        if not s:
            _viewers.pop(sid, None)
            for side in SIDE_CODE:
                _bufs.pop((sid, side), None)


def _send(sid: str, msg, audio_only: bool = False) -> None:
    for v in list(_viewers.get(sid, ())):
        if audio_only and not v.audio:
            continue
        v.put(msg)


def tap(sid: str, side: str, frame: bytes, voice: bool | None = None) -> None:
    """One 20 ms frame of call audio. Never raises: the call must not notice the viewer."""
    if sid not in _viewers:
        return
    try:
        if side == "sam" and voice is not None:
            _voice[sid] = voice
        _send(sid, bytes([SIDE_CODE[side]]) + frame, audio_only=True)
        buf = _bufs.setdefault((sid, side), bytearray())
        buf += frame
        while len(buf) >= WIN:
            chunk = bytes(buf[:WIN])
            del buf[:WIN]
            level, bands = meter(chunk)
            msg = {"type": "meter", "side": side, "level": level, "bands": bands}
            if side == "sam":
                msg["voice"] = _voice.get(sid, False)
            _send(sid, json.dumps(msg))
    except Exception:  # noqa: BLE001
        log.exception("live tap failed")


def event(sid: str, entry: dict) -> None:
    if sid not in _viewers or entry.get("kind") not in EVENT_KINDS:
        return
    try:
        _send(sid, json.dumps({"type": "event", **entry}, default=str))
    except Exception:  # noqa: BLE001
        log.exception("live event failed")


def partial(sid: str, text: str) -> None:
    if sid in _viewers:
        _send(sid, json.dumps({"type": "partial", "text": text}))


def ended(sid: str) -> None:
    """The call is over: tell the viewers, and forget the meter state."""
    _send(sid, json.dumps({"type": "ended"}))
    _send(sid, None)          # None = close the socket after the queue drains
    _voice.pop(sid, None)
    for side in SIDE_CODE:
        _bufs.pop((sid, side), None)
