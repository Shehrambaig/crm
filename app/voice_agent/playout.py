"""Real-time 20 ms playout clock for the Twilio media socket.

Why our own clock: Twilio drops audio if you overfill its buffer and gets choppy if you
send in bursts, barge-in is only instant if little audio is queued at Twilio, and the
office ambience must keep flowing during silence. So we send exactly one 160-byte frame
per 20 ms, staying LEAD frames ahead of real time, and mix voice over the ambience bed.

Each spoken text chunk ends with a Twilio `mark`. Twilio echoes a mark when the audio
before it has played, so we know which words the seller actually HEARD; on barge-in we
`clear` Twilio's buffer and the history keeps only the heard words.
"""
from __future__ import annotations

import array
import asyncio
import base64
import logging
import math
import os
import random
import time
import wave
from collections import deque
from pathlib import Path

from . import g711
from .tts import pcm16k_to_8k

log = logging.getLogger("voice_agent.playout")

STALL_SECS = 0.12   # the 20 ms audio clock waking this late is audible
# A streamed reply arrives from the voice engine in pieces, and the second piece can land a few
# hundred ms late. Playing the first piece the instant it arrives then runs the line dry in the
# middle of a word ("what / 's behind that"). So the start of a streamed reply is held until this
# much audio is waiting (or the wait limit passes, or the reply is already complete).
PRIME_MS = float(os.environ.get("VOICE_AGENT_PRIME_MS", "300"))
PRIME_MAX_SECS = float(os.environ.get("VOICE_AGENT_PRIME_MAX_SECS", "0.5"))
LEAD_FRAMES = 4  # ~80 ms queued at Twilio: small enough for instant barge-in, big enough for jitter
# Giving way to the seller. A person who is interrupted does not go silent mid-word: he gets quieter while
# he finds out whether it is a real interruption, trails off, and picks the phrase up again if it was not.
# (Call 40: the instant mute and the sentence started again from the top were the first things noticed.)
SOFT_STOP = os.environ.get("VOICE_AGENT_SOFT_STOP", "1") != "0"
DUCK_GAIN = float(os.environ.get("VOICE_AGENT_DUCK_GAIN", "0.5"))   # voice level while the seller may only be saying "mm-hmm"
GAIN_STEP = 0.1          # per 20 ms frame: getting quieter or coming back takes about 100 ms
FADE_FRAMES = 9          # a stop trails off over 180 ms, always the whole length. Call 47: ending it at the first quiet
                         # frame made most fades 60-140 ms, heard as a cut mid-word (OpenAI and Gemini, review 9)
REWIND_FRAMES = 30       # on carrying on, go back to the last gap between words, at most 0.6 s
AMBIENCE_DBFS = float(os.environ.get("VOICE_AGENT_AMBIENCE_DBFS", "-46"))  # the faint floor of a normal call


def _load_ambience() -> list[bytes]:
    """mu-law frames of the background bed. VOICE_AGENT_AMBIENCE = a mono WAV (8/16 kHz,
    16-bit) of office room tone. Without one, a soft synthetic room tone keeps the line
    from sounding dead between words."""
    path = os.environ.get("VOICE_AGENT_AMBIENCE") or str(Path(__file__).parent / "assets" / "office_ambience.wav")
    pcm: array.array | None = None
    if os.path.exists(path):
        try:
            with wave.open(path) as w:
                raw = w.readframes(w.getnframes())
                rate, ch = w.getframerate(), w.getnchannels()
            s = array.array("h")
            s.frombytes(raw)
            if ch == 2:
                s = array.array("h", ((s[i] + s[i + 1]) >> 1 for i in range(0, len(s), 2)))
            if rate == 16000:
                s = pcm16k_to_8k(s.tobytes(), [])
            elif rate != 8000:
                step = rate / 8000
                s = array.array("h", (s[int(i * step)] for i in range(int(len(s) / step))))
            pcm = s
        except Exception:  # noqa: BLE001
            log.exception("bad ambience file %s; using room tone", path)
    if pcm is None:
        rnd = random.Random(7)
        b = [0.0] * 7
        vals = []
        for _ in range(8000 * 20):  # 20 s: pink-ish room tone (Voss-McCartney approx) plus a little line hiss
            w = rnd.uniform(-1, 1)
            b[0] = 0.99886 * b[0] + w * 0.0555179
            b[1] = 0.99332 * b[1] + w * 0.0750759
            b[2] = 0.96900 * b[2] + w * 0.1538520
            b[3] = 0.86650 * b[3] + w * 0.3104856
            b[4] = 0.55000 * b[4] + w * 0.5329522
            b[5] = -0.7616 * b[5] - w * 0.0168980
            vals.append(sum(b[:6]) + b[6] + w * 0.5362 + rnd.uniform(-1, 1) * 0.9)   # + white = line hiss
            b[6] = w * 0.115926
        pcm = array.array("h", (int(v * 3000) for v in vals))
    # Crossfade the loop seam (200 ms) so the bed never clicks.
    n, xf = len(pcm), 1600
    if n > 2 * xf:
        for i in range(xf):
            a = i / xf
            pcm[i] = int(pcm[i] * a + pcm[n - xf + i] * (1 - a))
        pcm = pcm[: n - xf]
    # Normalize to the target loudness.
    rms = math.sqrt(sum(v * v for v in pcm) / max(1, len(pcm))) or 1
    gain = (32768 * 10 ** (AMBIENCE_DBFS / 20)) / rms
    pcm = array.array("h", (max(-32768, min(32767, int(v * gain))) for v in pcm))
    ul = g711.pcm_to_ulaw(pcm)
    return [ul[i:i + g711.FRAME_BYTES] for i in range(0, len(ul) - g711.FRAME_BYTES + 1, g711.FRAME_BYTES)]


_AMBIENCE: list[bytes] | None = None
_HOLD_MUSIC: list[bytes] | None = None
HOLD_MUSIC_DBFS = float(os.environ.get("VOICE_AGENT_HOLD_MUSIC_DBFS", "-27"))   # clearly music, well under a voice (about -20)


def hold_music() -> list[bytes]:
    """What the seller hears while the specialist rings and is briefed: a soft, slow loop of plucked
    notes, made here in code (no file, nothing to license). It takes the place of the background bed
    for the wait, so Jake's lines are heard over it. VOICE_AGENT_HOLD_MUSIC = a mono WAV to use instead."""
    global _HOLD_MUSIC
    if _HOLD_MUSIC is None:
        path = os.environ.get("VOICE_AGENT_HOLD_MUSIC")
        pcm: list[float] = []
        if path:
            try:
                with wave.open(path, "rb") as w:
                    raw, rate, ch, width = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels(), w.getsampwidth()
                if width != 2 or ch != 1 or rate not in (8000, 16000):
                    raise ValueError("want a mono 16-bit WAV at 8 or 16 kHz")
                data = raw if rate == 8000 else pcm16k_to_8k(raw)
                pcm = [float(x) for x in array.array("h", data)]
            except Exception:  # noqa: BLE001
                log.exception("bad hold music file %s; using the built-in loop", path)
                pcm = []
        if not pcm:
            rate, step = 8000, 0.42                                    # one note every 0.42 s
            chords = [(261.63, 329.63, 392.00, 493.88), (220.00, 261.63, 329.63, 392.00),      # Cmaj7, Am7
                      (174.61, 220.00, 261.63, 329.63), (196.00, 246.94, 293.66, 392.00)]      # Fmaj7, G
            notes = [f for c in chords for f in (c[0], c[2], c[1], c[3])]
            total = int(len(notes) * step * rate)
            pcm = [0.0] * total
            for i, f in enumerate(notes):
                t0, length = int(i * step * rate), int(1.6 * rate)     # each note rings on over the next ones
                for n in range(length):
                    t = n / rate
                    env = min(1.0, t / 0.012) * math.exp(-t * 2.6)     # a soft pluck
                    v = env * (math.sin(2 * math.pi * f * t) + 0.35 * math.sin(4 * math.pi * f * t) + 0.12 * math.sin(6 * math.pi * f * t))
                    pcm[(t0 + n) % total] += v * 6000                  # the tail wraps round, so the loop has no seam
        frames_pcm = array.array("h", [int(max(-32000, min(32000, x))) for x in pcm])
        ul = g711.pcm_to_ulaw(frames_pcm)
        frames = [ul[i:i + g711.FRAME_BYTES] for i in range(0, len(ul) - g711.FRAME_BYTES + 1, g711.FRAME_BYTES)]
        gain = g711.gain_for_dbfs(frames, HOLD_MUSIC_DBFS)
        _HOLD_MUSIC = [g711.scale_ulaw(f, gain) for f in frames]
    return _HOLD_MUSIC


def ambience() -> list[bytes]:
    """Background bed, for the whole call: faint line hiss plus room tone, so the line is never
    dead silent between Sam's words (user decision 2026-12-17; it was off from 2026-12-15).
    VOICE_AGENT_AMBIENCE_ON=0 turns it off; VOICE_AGENT_AMBIENCE = a WAV to use instead."""
    global _AMBIENCE
    if _AMBIENCE is None:
        if os.environ.get("VOICE_AGENT_AMBIENCE_ON", "1").lower() in ("1", "true", "yes"):
            _AMBIENCE = _load_ambience()
        else:
            _AMBIENCE = [bytes([g711.MULAW_SILENCE]) * g711.FRAME_BYTES]
    return _AMBIENCE


MAX_REC_BYTES = 8000 * 60 * 35   # 35 minutes of mu-law


_TYPING: bytes | None = None


# Loudness of the keyboard sound (1.0 was the first version: only audible if you listened for it).
TYPING_GAIN = float(os.environ.get("VOICE_AGENT_TYPING_GAIN", "4.0"))


_TYPING_REAL: list[bytes] | None = None
TYPING_LEVEL = float(os.environ.get("VOICE_AGENT_TYPING_LEVEL", "-27"))   # dBFS of the loudest keystroke (20 ms)
_typing_last = -1


def typing_clip(seconds: float = 1.6) -> bytes:
    """Typing while a reply is slow: a real recording, a different stretch each time
    (app/voice_agent/sounds/typing-*.ulaw). The synthesised keyboard is only the fallback."""
    global _TYPING_REAL, _typing_last
    if _TYPING_REAL is None:
        d = os.path.join(os.path.dirname(__file__), "sounds")
        _TYPING_REAL = []
        try:
            for name in sorted(os.listdir(d)):
                if name.startswith("typing-") and name.endswith(".ulaw"):
                    with open(os.path.join(d, name), "rb") as f:
                        b = f.read()
                    b = b[:len(b) - len(b) % g711.FRAME_BYTES]
                    if len(b) >= 8000:
                        # every stretch at the same loudness: its loudest keystroke at TYPING_LEVEL
                        loud = max(g711.rms_dbfs(b[i:i + g711.FRAME_BYTES]) for i in range(0, len(b), g711.FRAME_BYTES))
                        k = 10 ** ((TYPING_LEVEL - loud) / 20)
                        pcm = g711.ulaw_to_pcm(b)
                        b = g711.pcm_to_ulaw(array.array("h", [max(-32000, min(32000, int(v * k))) for v in pcm]))
                        _TYPING_REAL.append(b)
        except OSError:
            pass
    if _TYPING_REAL:
        i = random.randrange(len(_TYPING_REAL))
        if i == _typing_last and len(_TYPING_REAL) > 1:
            i = (i + 1) % len(_TYPING_REAL)        # never the same stretch twice running
        _typing_last = i
        return _TYPING_REAL[i]
    return _typing_synth(seconds)


def _typing_synth(seconds: float = 1.6) -> bytes:
    """A burst of typing on a mechanical keyboard, mu-law 8 kHz (synthesised). Each key is a
    sharp click as the switch goes down, a low "thock" as the key bottoms out, and a softer
    click as it comes back up; now and then a deeper space bar. Played while a reply is slow."""
    global _TYPING
    if _TYPING is None:
        rnd = random.Random(11)
        n = int(8000 * seconds)
        pcm = [0.0] * n

        def add(t0: int, length: int, amp: float, freq: float, decay: float, noise: float) -> None:
            ph = rnd.uniform(0, math.pi)
            for i in range(min(length, n - t0)):
                env = math.exp(-i / decay)
                pcm[t0 + i] += amp * env * ((1 - noise) * math.sin(2 * math.pi * freq * i / 8000 + ph) + noise * rnd.uniform(-1, 1))

        t = int(8000 * 0.04)
        while t < n - 900:
            g = TYPING_GAIN * rnd.uniform(0.75, 1.15)
            space = rnd.random() < 0.14
            add(t, 40, 1500 * g, rnd.uniform(2600, 3400), 7, 0.75)                                     # switch click
            add(t + 16, 480 if space else 300, (2300 if space else 1700) * g,
                rnd.uniform(110, 150) if space else rnd.uniform(170, 260), 75 if space else 42, 0.12)   # thock
            add(t + 16, 120, 700 * g, rnd.uniform(900, 1400), 18, 0.35)                                # case resonance
            add(t + rnd.randint(520, 760), 36, 650 * g, rnd.uniform(2800, 3600), 6, 0.8)               # key coming up
            t += int(8000 * rnd.choice((0.085, 0.10, 0.11, 0.13, 0.15, 0.19, 0.27, 0.36)))             # uneven, like real typing
        _TYPING = g711.pcm_to_ulaw(array.array("h", [max(-32000, min(32000, int(v))) for v in pcm]))
    return _TYPING


class SilenceCap:
    """Shortens silent stretches in a streamed reply. The voice service sometimes leaves 0.9-1.5 s
    between two sentences (a short first sentence voiced as its own piece). Only true silence is
    shortened; quiet sounds such as a breath are left alone. Works on whole 20 ms frames."""

    def __init__(self, max_ms: int = 260, floor_dbfs: float = -50.0, below_peak: float = 32.0):
        self.keep = max(1, max_ms // 20)
        self.floor = floor_dbfs
        self.below_peak = below_peak     # the voice service's "silence" is not digital silence:
        self.peak = -90.0                # judge it against how loud this reply's speech is
        self.lowest = 0.0
        self.buf = b""
        self.run = 0
        self.dropped = 0

    def feed(self, ulaw: bytes) -> bytes:
        self.buf += ulaw
        out = bytearray()
        n = len(self.buf) - len(self.buf) % g711.FRAME_BYTES
        for i in range(0, n, g711.FRAME_BYTES):
            fr = self.buf[i:i + g711.FRAME_BYTES]
            lv = g711.rms_dbfs(fr)
            self.peak = max(self.peak, lv)
            self.lowest = min(self.lowest, lv)
            limit = max(self.floor, self.peak - self.below_peak) if self.peak > -30 else self.floor
            if lv < limit:
                self.run += 1
                if self.run > self.keep:
                    self.dropped += 1
                    continue
            else:
                self.run = 0
            out += fr
        self.buf = self.buf[n:]
        return bytes(out)

    def flush(self) -> bytes:
        b, self.buf = self.buf, b""
        return b


class AudioConverter:
    """TTS output chunks (pcm_16000 / pcm_8000 / ulaw_8000) -> mu-law bytes."""

    def __init__(self, fmt: str):
        self.fmt = fmt
        self.carry: list = []

    def convert(self, chunk: bytes) -> bytes:
        if self.fmt.startswith("ulaw"):
            return chunk
        if self.fmt == "pcm_16000":
            return g711.pcm_to_ulaw(pcm16k_to_8k(chunk, self.carry))
        s = array.array("h")
        data = (self.carry.pop() if self.carry else b"") + chunk
        if len(data) % 2:
            self.carry.append(data[-1:])
            data = data[:-1]
        s.frombytes(data)
        return g711.pcm_to_ulaw(s)


class Playout:
    def __init__(self, send_json, *, record: bool = True):
        self.send_json = send_json
        self.stream_sid: str | None = None
        self.voice = bytearray()
        self.marks: list[tuple[int, str]] = []  # (byte offset in self.voice, label)
        self.heard: set[str] = set()
        self._ignore_marks: set[str] = set()
        self._in_flight: set[str] = set()  # marks sent to Twilio, echo not back yet
        self.on_mark = None  # callback(label)
        self.bed = ambience()
        self.bed_off_under_voice = False    # True while the bed is hold music: it gives way to the voice
        self.voice_bed: list[bytes] | None = None   # what sits under the voice meanwhile: the call's normal room tone
        self.bed_pos = 0
        self.frames_sent = 0
        self.t0: float | None = None
        self.last_voice_frame_at = 0.0  # monotonic time the last voice frame will finish PLAYING
        self.voice_started_at = 0.0
        self._primed = True         # False while the start of a streamed reply is being held back
        self._prime_deadline = 0.0
        self._in_stream = False     # a streamed reply is being fed and has not been marked complete
        self.on_gap = None          # callback(ms): a streamed reply ran dry mid-line, then resumed
        self.paused = False         # held mid-line while we find out whether the seller is really interrupting
        self.gain = 1.0             # voice level now; moves towards _gain_to a step per frame
        self._gain_to = 1.0
        self._stopping = 0          # frames left of a trail-off; 0 = not stopping
        self._rewind = bytearray()  # what was said since the last gap between words: said again on carrying on
        self._recent: deque = deque(maxlen=REWIND_FRAMES)   # (frame, level) of the voice just played
        self._vpeak = -90.0         # loudest voice frame of this reply: a "gap" is judged against it
        self._task: asyncio.Task | None = None
        self.record = record
        self.rec_out = bytearray()  # mu-law, Sam side incl. ambience, aligned to the clock
        self.rec_in = bytearray()   # mu-law, caller side, placed by Twilio timestamp
        self.tap = None             # callback(side, frame, voice=None): the /agents live view

    # -- state ---------------------------------------------------------------
    @property
    def speaking(self) -> bool:
        return bool(self.voice) or time.monotonic() < self.last_voice_frame_at

    def queued_ms(self) -> float:
        return len(self.voice) / 8

    # -- producer side -------------------------------------------------------
    def enqueue(self, ulaw: bytes, mark: str | None = None, stream: bool = False) -> None:
        now = time.monotonic()
        if stream and not self.voice:
            dry = now - self.last_voice_frame_at
            if not self._in_stream:
                if PRIME_MS > 0:    # first piece of a streamed reply: hold the start (see PRIME_MS)
                    self._primed = False
                    self._prime_deadline = now + PRIME_MAX_SECS
            elif self._primed and 0.03 < dry < 5.0 and self.on_gap:
                self.on_gap(round(dry * 1000))   # the line ran dry mid-reply for this long
        if stream and not self._in_stream:
            self._gain_to = 1.0     # a new reply never starts quiet
        if stream:
            self._in_stream = True
        else:
            self._primed = True     # ready-made clips are whole already: play at once
        if not self.voice and not self.speaking:
            self.voice_started_at = now
            self._vpeak = -90.0
            self._recent.clear()
        self.voice += ulaw
        if mark:
            self.marks.append((len(self.voice), mark))

    def end_stream(self) -> None:
        """The streamed reply is complete: nothing more is coming, so play whatever is waiting."""
        self._in_stream = False
        self._primed = True

    def _ready(self) -> bool:
        if not self._primed and (len(self.voice) >= PRIME_MS * 8 or time.monotonic() >= self._prime_deadline):
            self._primed = True
        return self._primed

    def add_mark(self, label: str) -> None:
        self.marks.append((len(self.voice), label))

    async def clear(self) -> list[str]:
        """Barge-in: drop everything not yet played. Returns labels that were cut."""
        cut = [label for _, label in self.marks]
        self.paused = False
        self._stopping = 0
        self._rewind = bytearray()
        self._recent.clear()
        self.gain = self._gain_to = 1.0
        self._primed = True
        self._in_stream = False
        self.voice.clear()
        self.marks.clear()
        self.last_voice_frame_at = 0.0
        # Marks already handed to Twilio but not played come back echoed after `clear`:
        # those were NOT heard.
        self._ignore_marks.update(self._in_flight)
        cut += list(self._in_flight)
        self._in_flight.clear()
        if self.stream_sid:
            await self.send_json({"event": "clear", "streamSid": self.stream_sid})
        return cut

    def _gap(self) -> float:
        """Below this level a voice frame is the gap between two words."""
        return max(-50.0, self._vpeak - 28.0) if self._vpeak > -35.0 else -50.0

    def pause(self) -> None:
        """Give way: trail off over 180 ms and hold the rest of
        the line. Nothing is dropped: what was said since the last gap is kept to be said again."""
        if self.paused or self._stopping:
            return
        mid_word = bool(self._recent) and self._recent[-1][1] >= self._gap()
        if not (SOFT_STOP and self.voice and self._primed and mid_word):
            self.paused = True          # nothing playing, or already between two words: a clean stop
            return
        back = []
        for fr, lv in reversed(self._recent):
            if lv < self._gap():
                break
            back.append(fr)
        # no gap in the last 0.6 s: carry on from where the trail-off began instead
        self._rewind = bytearray(b"".join(reversed(back))) if len(back) < len(self._recent) else bytearray()
        self._stopping = FADE_FRAMES

    def resume(self) -> None:
        """Carry on with the held line, from the last gap between words, coming back in over ~100 ms."""
        n = len(self._rewind)
        if n:
            self.voice[0:0] = self._rewind
            self.marks = [(off + n, label) for off, label in self.marks]
            self._rewind = bytearray()
            self.gain = min(self.gain, 0.4)
        self._stopping = 0
        self._recent.clear()
        self._gain_to = 1.0
        self.paused = False

    def duck(self, gain: float = DUCK_GAIN) -> None:
        """Keep talking, quieter: the seller made a sound and it may only be "mm-hmm"."""
        self._gain_to = gain if SOFT_STOP else 1.0

    def unduck(self) -> None:
        self._gain_to = 1.0

    async def fade_out(self) -> None:
        """Before a line is dropped: let it trail off instead of cutting mid-word."""
        if not (SOFT_STOP and self.voice and not self.paused and self._primed):
            return
        self.pause()
        t = time.monotonic()
        while not self.paused and time.monotonic() - t < 0.35:
            await asyncio.sleep(0.02)
        await asyncio.sleep(LEAD_FRAMES * 0.02)     # the tail already handed to Twilio plays out

    def handle_mark(self, label: str) -> None:
        self._in_flight.discard(label)
        if label in self._ignore_marks:
            self._ignore_marks.discard(label)
            return
        self.heard.add(label)
        if self.on_mark:
            self.on_mark(label)

    def add_inbound(self, payload_b64: str, ts_ms: int | None) -> bytes:
        data = base64.b64decode(payload_b64)
        if self.tap:
            self.tap("seller", data)
        if self.record:
            pos = int((ts_ms or 0) * 8) if ts_ms is not None else len(self.rec_in)
            if pos < 0 or pos > MAX_REC_BYTES:   # a bogus timestamp must not allocate gigabytes
                return data
            if pos > len(self.rec_in):
                self.rec_in += bytes([g711.MULAW_SILENCE]) * (pos - len(self.rec_in))
            self.rec_in[pos:pos + len(data)] = data
        return data

    # -- the clock -----------------------------------------------------------
    def start(self, stream_sid: str) -> None:
        self.stream_sid = stream_sid
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        self.t0 = time.monotonic()
        self.stalls: list[tuple[float, int]] = []
        fb = g711.FRAME_BYTES
        try:
            while True:
                now = time.monotonic()
                due = int((now - self.t0) / 0.02) + LEAD_FRAMES
                while self.frames_sent < due:
                    if self.voice and not self.paused and self._ready():
                        v = bytes(self.voice[:fb])
                        del self.voice[:fb]
                        if len(v) < fb:
                            v += bytes([g711.MULAW_SILENCE]) * (fb - len(v))
                        lv = g711.rms_dbfs(v)
                        self._vpeak = max(self._vpeak, lv)
                        fade = 1.0
                        if self._stopping:              # trailing off: quieter each frame, done at a gap
                            self._rewind += v
                            self._stopping -= 1
                            fade = self._stopping / FADE_FRAMES
                            if self._stopping == 0:
                                self._stopping = 0
                                self.paused = True
                        else:
                            self._recent.append((v, lv))
                        if self.gain != self._gain_to:
                            d = self._gain_to - self.gain
                            self.gain += max(-GAIN_STEP, min(GAIN_STEP, d))
                        if self.gain * fade < 0.995:
                            v = g711.scale_ulaw(v, self.gain * fade)
                        # hold music stops while Jake is speaking (call 46: the two were mixed and hard to follow)
                        # ...and his voice keeps the same faint room tone under it as in the rest of the call, so he does
                        # not sound like a different person (call 51: "the one who speaks during the music seems different").
                        under = (self.voice_bed[self.bed_pos % len(self.voice_bed)] if self.voice_bed else None) if self.bed_off_under_voice else self.bed[self.bed_pos]
                        frame = g711.mix_ulaw(v, under) if under is not None else v
                        is_voice = True
                        self.last_voice_frame_at = self.t0 + (self.frames_sent + 1) * 0.02
                        # shift mark offsets
                        fire = [label for off, label in self.marks if off - fb <= 0]
                        self.marks = [(off - fb, label) for off, label in self.marks if off - fb > 0]
                    else:
                        frame = self.bed[self.bed_pos]
                        is_voice = False
                        if self.voice:      # paused or held mid-line: the marks belong to audio not played yet
                            fire = []
                        else:
                            fire = [label for _, label in self.marks]  # marks at the very end
                            self.marks = []
                    self.bed_pos = (self.bed_pos + 1) % len(self.bed)
                    await self.send_json({"event": "media", "streamSid": self.stream_sid,
                                          "media": {"payload": base64.b64encode(frame).decode()}})
                    for label in fire:
                        self._in_flight.add(label)
                        await self.send_json({"event": "mark", "streamSid": self.stream_sid,
                                              "mark": {"name": label}})
                    if self.record:
                        self.rec_out += frame
                    if self.tap:
                        self.tap("sam", frame, voice=is_voice)
                    self.frames_sent += 1
                nxt = self.t0 + (self.frames_sent - LEAD_FRAMES + 1) * 0.02
                await asyncio.sleep(max(0.0, nxt - time.monotonic()))
                late = time.monotonic() - nxt
                if late > STALL_SECS:
                    # The server was busy and this loop ran late: the caller hears a gap of about
                    # this length, but the recording (counted in frames) shows none.
                    self.stalls.append((round(time.monotonic() - self.t0, 2), round(late * 1000)))
                    cb = getattr(self, "on_stall", None)
                    if cb:
                        cb(round(late * 1000), bool(self.voice))
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - socket gone
            log.info("playout stopped")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:  # noqa: BLE001
                pass

    def rec_pos(self) -> float:
        """Where audio enqueued now will start in the recording, in seconds (holds and pauses
        can push it a little later; the call review snaps it to the voice onset)."""
        return round((len(self.rec_out) + len(self.voice)) / 8000, 3)

    def write_recording(self, path: str) -> str | None:
        """Stereo 8 kHz WAV: left = seller, right = Sam (+ambience)."""
        if not self.record or not (self.rec_in or self.rec_out):
            return None
        n = max(len(self.rec_in), len(self.rec_out))
        a = g711.ulaw_to_pcm(bytes(self.rec_in).ljust(n, b"\xff"))
        b = g711.ulaw_to_pcm(bytes(self.rec_out).ljust(n, b"\xff"))
        inter = array.array("h", [0]) * (2 * n)
        inter[0::2] = a
        inter[1::2] = b
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with wave.open(path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(inter.tobytes())
        return path
