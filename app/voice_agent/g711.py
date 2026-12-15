"""G.711 mu-law helpers in pure Python (no audioop: it is gone in Python 3.13).

Twilio Media Streams carry 8 kHz mono mu-law, 160 bytes per 20 ms frame. We decode to
16-bit linear only where we must touch the samples (mixing ambience, measuring energy)
and use 256/65536-entry lookup tables so a frame costs ~160 table reads.
"""
from __future__ import annotations

import array
import math

FRAME_MS = 20
SAMPLE_RATE = 8000
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000  # 160 mu-law bytes = 20 ms
MULAW_SILENCE = 0xFF  # mu-law code for linear 0

_BIAS = 0x84
_CLIP = 32635


def _decode_byte(u: int) -> int:
    u = ~u & 0xFF
    sign = u & 0x80
    exponent = (u >> 4) & 0x07
    mantissa = u & 0x0F
    sample = ((mantissa << 3) + _BIAS) << exponent
    sample -= _BIAS
    return -sample if sign else sample


def _encode_sample(s: int) -> int:
    sign = 0x80 if s < 0 else 0
    if s < 0:
        s = -s
    if s > _CLIP:
        s = _CLIP
    s += _BIAS
    exponent = 7
    mask = 0x4000
    while exponent > 0 and not (s & mask):
        exponent -= 1
        mask >>= 1
    mantissa = (s >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


DECODE = array.array("h", (_decode_byte(i) for i in range(256)))
# Index by (sample + 32768) for a branch-free encode.
_ENCODE = bytes(_encode_sample(i - 32768) for i in range(65536))


def ulaw_to_pcm(data: bytes) -> array.array:
    """mu-law bytes -> signed 16-bit samples."""
    d = DECODE
    return array.array("h", (d[b] for b in data))


def pcm_to_ulaw(samples) -> bytes:
    """Signed 16-bit samples (any iterable of ints) -> mu-law bytes, clipping safely."""
    e = _ENCODE
    out = bytearray(len(samples))
    for i, s in enumerate(samples):
        if s > 32767:
            s = 32767
        elif s < -32768:
            s = -32768
        out[i] = e[s + 32768]
    return bytes(out)


def mix_ulaw(voice: bytes, bed: bytes, bed_gain: float = 1.0) -> bytes:
    """Mix two equal-length mu-law frames (voice over a background bed)."""
    d = DECODE
    e = _ENCODE
    n = min(len(voice), len(bed))
    out = bytearray(n)
    for i in range(n):
        s = d[voice[i]] + int(d[bed[i]] * bed_gain)
        if s > 32767:
            s = 32767
        elif s < -32768:
            s = -32768
        out[i] = e[s + 32768]
    return bytes(out)


def scale_ulaw(frame: bytes, gain: float) -> bytes:
    d = DECODE
    e = _ENCODE
    out = bytearray(len(frame))
    for i, b in enumerate(frame):
        s = int(d[b] * gain)
        if s > 32767:
            s = 32767
        elif s < -32768:
            s = -32768
        out[i] = e[s + 32768]
    return bytes(out)


def rms_dbfs(frame: bytes) -> float:
    """Loudness of a mu-law frame in dBFS (0 = full scale, -inf for digital silence)."""
    if not frame:
        return -120.0
    d = DECODE
    acc = 0
    for b in frame:
        v = d[b]
        acc += v * v
    rms = math.sqrt(acc / len(frame))
    return 20 * math.log10(rms / 32768) if rms > 0 else -120.0


def gain_for_dbfs(frames: list[bytes], target_dbfs: float) -> float:
    """Linear gain that brings the average loudness of `frames` to `target_dbfs`."""
    vals = [rms_dbfs(f) for f in frames if f]
    vals = [v for v in vals if v > -100]
    if not vals:
        return 1.0
    current = sum(vals) / len(vals)
    return 10 ** ((target_dbfs - current) / 20)
