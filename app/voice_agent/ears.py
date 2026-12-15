"""Two small local models that listen to the caller's audio. Nothing leaves the box.

SileroVAD   "is a person speaking right now?"  (2 MB, ~0.2 ms per 32 ms of audio)
            Used to (a) keep faint non-speech sound away from the transcriber, which turns it into
            words ("Nothing.", "No.") and (b) pause Sam the moment the seller really speaks, without
            waiting ~2 s for transcribed words.
SmartTurn   "has the speaker finished, or only paused?"  (Pipecat Smart Turn v3.2, 8 MB, BSD-2)
            Run once per pause on the last 8 s of the caller's voice.

Both are optional: if onnxruntime/numpy or the model files are missing, `load()` returns None and the
session falls back to its energy detector and text rules.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("voice_agent.ears")

try:
    import numpy as np
    import onnxruntime as ort
except Exception:  # noqa: BLE001 - optional dependency
    np = None
    ort = None

from . import g711

MODELS = Path(__file__).parent / "models"
SR = 8000
WIN = 256          # Silero's window at 8 kHz (32 ms)
CTX = 32           # samples of the previous window it wants in front


def _session(path: Path):
    so = ort.SessionOptions()
    so.inter_op_num_threads = 1
    so.intra_op_num_threads = 1
    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])


_SESS: dict[str, object] = {}


def _shared(name: str):
    if name not in _SESS:
        _SESS[name] = _session(MODELS / name)
    return _SESS[name]


def ulaw_to_float(ulaw: bytes):
    return np.frombuffer(g711.ulaw_to_pcm(ulaw).tobytes(), dtype=np.int16).astype(np.float32) / 32768.0


class SileroVAD:
    """Streaming speech probability for 8 kHz audio. One instance per call (it keeps state)."""

    def __init__(self):
        self.sess = _shared("silero_vad.onnx")
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.ctx = np.zeros(CTX, dtype=np.float32)
        self.buf = np.zeros(0, dtype=np.float32)
        self.sr = np.array(SR, dtype=np.int64)
        self.prob = 0.0

    def feed(self, ulaw: bytes) -> list[float]:
        """Add a frame of mu-law audio; returns one probability per completed 32 ms window."""
        self.buf = np.concatenate([self.buf, ulaw_to_float(ulaw)])
        out = []
        while len(self.buf) >= WIN:
            chunk, self.buf = self.buf[:WIN], self.buf[WIN:]
            x = np.concatenate([self.ctx, chunk])[None, :]
            p, self.state = self.sess.run(None, {"input": x, "state": self.state, "sr": self.sr})
            self.ctx = chunk[-CTX:]
            self.prob = float(p[0][0])
            out.append(self.prob)
        return out


# ---------------------------------------------------------------- Whisper log-mel (numpy only)
_N_FFT, _HOP, _N_MELS, _SR16 = 400, 160, 80, 16000


def _hz_to_mel(f):
    f = np.asarray(f, dtype=np.float64)
    mel = 3.0 * f / 200.0
    lin = f >= 1000.0
    mel = np.where(lin, 15.0 + np.log(np.maximum(f, 1e-10) / 1000.0) * (27.0 / np.log(6.4)), mel)
    return mel


def _mel_to_hz(m):
    m = np.asarray(m, dtype=np.float64)
    f = 200.0 * m / 3.0
    lin = m >= 15.0
    return np.where(lin, 1000.0 * np.exp(np.log(6.4) / 27.0 * (m - 15.0)), f)


def _mel_filters():
    """Slaney-scale, slaney-normalised triangular filters: (201, 80), as transformers builds them."""
    fft_freqs = np.linspace(0, _SR16 // 2, _N_FFT // 2 + 1)
    mel_pts = np.linspace(_hz_to_mel(0.0), _hz_to_mel(8000.0), _N_MELS + 2)
    freqs = _mel_to_hz(mel_pts)
    diff = np.diff(freqs)
    slopes = freqs[None, :] - fft_freqs[:, None]
    down = -slopes[:, :-2] / diff[:-1]
    up = slopes[:, 2:] / diff[1:]
    fb = np.maximum(0.0, np.minimum(down, up))
    fb *= (2.0 / (freqs[2:_N_MELS + 2] - freqs[:_N_MELS]))[None, :]
    return fb


_FILTERS = None
_WINDOW = None


def whisper_features(audio16k, seconds: int = 8):
    """Same numbers as transformers.WhisperFeatureExtractor(chunk_length=8)(..., do_normalize=True):
    last `seconds` of audio (zero-padded in front), zero-mean/unit-variance, log-mel -> (1, 80, 800)."""
    global _FILTERS, _WINDOW
    if _FILTERS is None:
        _FILTERS = _mel_filters()
        _WINDOW = np.hanning(_N_FFT + 1)[:-1]
    n = seconds * _SR16
    a = np.asarray(audio16k, dtype=np.float32)
    a = a[-n:] if len(a) >= n else np.pad(a, (n - len(a), 0))
    a = (a - a.mean()) / np.sqrt(a.var() + 1e-7)
    a = np.pad(a.astype(np.float64), _N_FFT // 2, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(a, _N_FFT)[::_HOP]
    spec = np.abs(np.fft.rfft(frames * _WINDOW, axis=1)) ** 2          # (801, 201)
    mel = np.log10(np.maximum(spec @ _FILTERS, 1e-10)).T[:, :-1]         # (80, 800)
    mel = np.maximum(mel, mel.max() - 8.0)
    return ((mel + 4.0) / 4.0).astype(np.float32)[None, :, :]


def upsample_8k_to_16k(x):
    """Linear interpolation x2. Phone audio has nothing above 4 kHz to restore."""
    x = np.asarray(x, dtype=np.float32)
    if len(x) < 2:
        return np.repeat(x, 2)
    out = np.empty(len(x) * 2, dtype=np.float32)
    out[0::2] = x
    out[1::2] = np.append((x[:-1] + x[1:]) * 0.5, x[-1])
    return out


class SmartTurn:
    """P(the speaker has finished) for the audio ending now. Stateless."""

    def __init__(self):
        self.sess = _shared("smart_turn_v3.onnx")

    def complete_prob(self, ulaw_tail: bytes) -> float:
        feats = whisper_features(upsample_8k_to_16k(ulaw_to_float(ulaw_tail)))
        return float(self.sess.run(None, {"input_features": feats})[0][0][0])


def load():
    """(SileroVAD factory, SmartTurn or None). (None, None) when unavailable or switched off."""
    if os.environ.get("VOICE_AGENT_EARS", "1") == "0" or np is None or ort is None:
        return None, None
    vad = st = None
    try:
        _shared("silero_vad.onnx")
        vad = SileroVAD
    except Exception as e:  # noqa: BLE001
        log.warning("silero vad unavailable: %s", e)
    try:
        if os.environ.get("VOICE_AGENT_SMART_TURN", "1") != "0":
            st = SmartTurn()
    except Exception as e:  # noqa: BLE001
        log.warning("smart turn unavailable: %s", e)
    return vad, st
