"""In-band ringback detector.

Some numbers (VoIP lines, forwarded numbers, softphones) are "answered" by the carrier at once and
then play the ringing tone inside the call audio while the person's phone is still ringing. Twilio
reports the call as answered and starts the media stream, so Sam would say "Hello?" to a phone
nobody has picked up yet. The US ringing tone is 440 Hz + 480 Hz, 2 s on / 4 s off; this spots it.
"""
from __future__ import annotations

import math

from . import g711

WINDOW = 1600                 # 200 ms at 8 kHz
RING_SHARE = 0.70             # this much of the window's energy sits at 440 + 480 Hz
MIN_RMS = 60.0                # ignore near-silence (16-bit scale)
_K = {f: 2 * math.cos(2 * math.pi * f / 8000) for f in (440.0, 480.0)}


def _power(seg, k: float) -> float:
    a = b = 0.0
    for x in seg:
        a, b = x + k * a - b, a
    return (a * a + b * b - k * a * b) / (len(seg) ** 2)


class RingDetector:
    def __init__(self):
        self.buf: list[int] = []

    def feed(self, ulaw: bytes) -> bool:
        """Feed caller audio; True when a full 200 ms window of ringing tone has just been heard."""
        self.buf.extend(g711.ulaw_to_pcm(ulaw))
        hit = False
        while len(self.buf) >= WINDOW:
            seg, self.buf = self.buf[:WINDOW], self.buf[WINDOW:]
            tot = sum(v * v for v in seg) / WINDOW
            if tot < MIN_RMS * MIN_RMS:
                continue
            if 2 * (_power(seg, _K[440.0]) + _power(seg, _K[480.0])) / tot >= RING_SHARE:
                hit = True
        return hit
