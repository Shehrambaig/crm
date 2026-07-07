// Reusable live-transcription stream. Pipes a MediaStream's audio to AssemblyAI v3
// streaming STT and emits the far end's completed TURNS (and optionally partials).
//
// This is the shared plumbing behind both the voicemail-greeting detector and the live
// NEPQ coach — same token mint (/api/dialer/transcribe-token), same PCM16 pipe; only the
// consumer differs. (voicemailDetect.ts predates this and still inlines its own copy;
// fold it onto this helper when convenient.)
//
// RESILIENCE: AssemblyAI closes streaming sessions mid-call (idle/session-length limits,
// or a network blip — the browser console shows "Slow network detected") with NO error
// event. Without reconnection the coach simply goes silent after a while. So the audio
// pipeline is built once and the WS auto-reconnects (fresh token, backoff) until the call
// ends. `stop()` (call ended) suppresses reconnection.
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

const MAX_RECONNECTS = 8;

// Primes Universal-3.5 Pro with the call domain (a 3.5-Pro-only `prompt` param, ≤1750
// chars) so seller-side vocabulary transcribes right on the first pass.
const DOMAIN_PROMPT =
  "Phone call between a US property seller and a real-estate cash home-buying company. " +
  "Topics: selling a house as-is, cash offer amounts, asking price, repairs, closing, " +
  "escrow, title, foreclosure, probate, inherited or vacant property, tenants, realtor listings.";

/** Stream `mediaStream`'s audio to AssemblyAI; returns a stop() that tears it all down. */
export async function streamTranscript(
  mediaStream: MediaStream,
  opts: TranscriptOpts,
): Promise<() => void> {
  let stopped = false;
  let lastTurn = "";
  let ws: WebSocket | null = null;
  let reconnects = 0;

  // Audio graph is created ONCE and reused across (re)connections — only the WS is
  // re-established if AssemblyAI drops the session mid-call.
  // OWN A CLONE of the audio track: multiple consumers (vm-detect + this) tap the same
  // remote stream, and Chrome can starve the surviving consumer when another
  // AudioContext over the SAME track closes (observed 2026-07-03: the coach went silent
  // the moment vm-detect's 50s cap fired). A cloned track is fully independent.
  const owned = new MediaStream(mediaStream.getAudioTracks().map((t) => t.clone()));
  const ctx = new AudioContext({ sampleRate: 16000 });
  const source = ctx.createMediaStreamSource(owned);
  // 2048 samples @ 16kHz = 128ms audio batches — small batches get the tail of the
  // seller's speech to AssemblyAI sooner, so end-of-turn (and the coach card) fires faster.
  const processor = ctx.createScriptProcessor(2048, 1, 1);
  const mute = ctx.createGain(); // gain 0 so tapping the audio doesn't echo it to speakers
  mute.gain.value = 0;
  source.connect(processor);
  processor.connect(mute);
  mute.connect(ctx.destination);

  processor.onaudioprocess = (e) => {
    if (stopped || !ws || ws.readyState !== WebSocket.OPEN) return;
    const f32 = e.inputBuffer.getChannelData(0);
    const i16 = new Int16Array(f32.length);
    for (let i = 0; i < f32.length; i++) {
      const s = Math.max(-1, Math.min(1, f32[i]));
      i16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    ws.send(i16.buffer);
  };

  const connect = async (): Promise<void> => {
    // Fresh token per (re)connection; minted only once we already have real call audio.
    const token = await fetchTranscribeToken();
    if (!token) throw new Error("no AssemblyAI streaming token");
    // Universal-3.5 Pro = AssemblyAI's flagship streaming model (best accuracy, fastest;
    // $0.45/hr vs $0.15 for the legacy universal-streaming models). It is MULTILINGUAL —
    // bare, it mis-detected accented English as Dutch/German mid-call (observed
    // 2026-07-04: "Ja, ik bedoel, property is going into foreclosure…"), so
    // language_codes biases every token toward ENGLISH ONLY. If drift is ever seen
    // again, the hard lock is `speech_model=universal-streaming-english` (older, less
    // accurate, but literally cannot emit another language).
    // min_turn_silence=300 (was 400): every ms here sits directly between "seller
    // stopped talking" and the coach card. Cutting off a pausing seller is mitigated
    // by the speculative-turn path — a provisional turn is coached early and the real
    // end-of-turn still commits the context. Tune on real calls if turns split.
    const url =
      `wss://streaming.assemblyai.com/v3/ws?sample_rate=16000&encoding=pcm_s16le` +
      `&speech_model=universal-3-5-pro` +
      `&language_codes=${encodeURIComponent('["en"]')}` +
      `&prompt=${encodeURIComponent(DOMAIN_PROMPT)}` +
      `&min_turn_silence=300&token=${encodeURIComponent(token)}`;
    const sock = new WebSocket(url);
    sock.binaryType = "arraybuffer";
    ws = sock;

    sock.onopen = () => {
      reconnects = 0; // a clean open refills the backoff budget for later drops
      opts.onOpen?.();
    };
    sock.onerror = (e) => opts.onError?.(e);
    sock.onmessage = (m) => {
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
    // THE FIX: reconnect when AssemblyAI closes the session mid-call, so the coach keeps
    // hearing the seller. Ignored on intentional teardown (`stopped`) or if superseded.
    sock.onclose = () => {
      if (stopped || ws !== sock) return;
      if (reconnects >= MAX_RECONNECTS) {
        opts.onError?.(new Error("transcript: gave up reconnecting to AssemblyAI"));
        return;
      }
      const delay = Math.min(3000, 300 * 2 ** reconnects);
      reconnects += 1;
      console.log(`[transcript] AssemblyAI session closed — reconnecting #${reconnects} in ${delay}ms`);
      window.setTimeout(() => {
        if (!stopped) connect().catch((err) => opts.onError?.(err));
      }, delay);
    };
  };

  await connect();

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
      owned.getTracks().forEach((t) => t.stop()); // our clones — safe to stop
    } catch {
      /* ignore */
    }
    try {
      void ctx.close();
    } catch {
      /* ignore */
    }
    try {
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "Terminate" }));
      ws?.close();
    } catch {
      /* ignore */
    }
  };

  if (opts.maxMs) maxTimer = window.setTimeout(cleanup, opts.maxMs);
  return cleanup;
}
