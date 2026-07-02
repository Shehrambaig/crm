// Reusable live-transcription stream. Pipes a MediaStream's audio to AssemblyAI v3
// streaming STT and emits the far end's completed TURNS (and optionally partials).
//
// This is the shared plumbing behind both the voicemail-greeting detector and the live
// NEPQ coach — same token mint (/api/dialer/transcribe-token), same PCM16 pipe; only the
// consumer differs. (voicemailDetect.ts predates this and still inlines its own copy;
// fold it onto this helper when convenient.)
import { fetchTranscribeToken } from "./api";

export interface TranscriptOpts {
  /** A completed utterance from the far end (AssemblyAI end_of_turn). Deduped. */
  onTurn: (text: string) => void;
  /** Optional: interim text as the far end is still speaking. */
  onPartial?: (text: string) => void;
  onOpen?: () => void;
  onError?: (e: unknown) => void;
  /** Optional hard cap (ms) on how long to stream — omit to run for the whole call. */
  maxMs?: number;
}

/** Stream `mediaStream`'s audio to AssemblyAI; returns a stop() that tears it all down. */
export async function streamTranscript(
  mediaStream: MediaStream,
  opts: TranscriptOpts,
): Promise<() => void> {
  // Minted here (not before) so it's only requested once the caller has real call audio —
  // a call that never connects never mints a token that would just expire unused.
  const token = await fetchTranscribeToken();
  if (!token) throw new Error("no AssemblyAI streaming token");
  // `min_end_of_turn_silence_when_confident` (ms): how long AssemblyAI waits after the
  // seller stops before finalizing the turn. The default (~560ms) is tuned for dictation;
  // for live coaching we want the card sooner, so trim it. Lower = faster cards but more
  // risk of cutting a pausing seller mid-thought — tune on real calls.
  const url =
    `wss://streaming.assemblyai.com/v3/ws?sample_rate=16000&encoding=pcm_s16le` +
    `&min_end_of_turn_silence_when_confident=400&token=${encodeURIComponent(token)}`;
  const ws = new WebSocket(url);
  ws.binaryType = "arraybuffer";

  let stopped = false;
  let lastTurn = "";

  const ctx = new AudioContext({ sampleRate: 16000 });
  const source = ctx.createMediaStreamSource(mediaStream);
  // 2048 samples @ 16kHz = 128ms audio batches (was 4096 = 256ms). Smaller batches get the
  // tail of the seller's speech to AssemblyAI sooner, so end-of-turn finalizes faster and
  // the coach card fires earlier. (Lower still risks main-thread glitches; 2048 is the floor.)
  const processor = ctx.createScriptProcessor(2048, 1, 1);
  const mute = ctx.createGain(); // gain 0 so tapping the audio doesn't echo it to speakers
  mute.gain.value = 0;
  source.connect(processor);
  processor.connect(mute);
  mute.connect(ctx.destination);

  processor.onaudioprocess = (e) => {
    if (stopped || ws.readyState !== WebSocket.OPEN) return;
    const f32 = e.inputBuffer.getChannelData(0);
    const i16 = new Int16Array(f32.length);
    for (let i = 0; i < f32.length; i++) {
      const s = Math.max(-1, Math.min(1, f32[i]));
      i16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    ws.send(i16.buffer);
  };

  ws.onopen = () => opts.onOpen?.();
  ws.onerror = (e) => opts.onError?.(e);
  ws.onmessage = (m) => {
    let msg: { type?: string; transcript?: string; end_of_turn?: boolean };
    try {
      msg = JSON.parse(typeof m.data === "string" ? m.data : "");
    } catch {
      return;
    }
    if (msg.type !== "Turn" || !msg.transcript) return;
    const text = msg.transcript.trim();
    if (!text) return;
    if (msg.end_of_turn) {
      if (text === lastTurn) return; // AssemblyAI can re-send the same turn (formatted pass)
      lastTurn = text;
      opts.onTurn(text);
    } else {
      opts.onPartial?.(text);
    }
  };

  let maxTimer: number | undefined;
  const cleanup = () => {
    if (stopped) return;
    stopped = true;
    if (maxTimer) clearTimeout(maxTimer);
    try {
      processor.disconnect();
      source.disconnect();
      mute.disconnect();
    } catch {
      /* ignore */
    }
    try {
      void ctx.close();
    } catch {
      /* ignore */
    }
    try {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "Terminate" }));
      ws.close();
    } catch {
      /* ignore */
    }
  };

  if (opts.maxMs) maxTimer = window.setTimeout(cleanup, opts.maxMs);
  return cleanup;
}
