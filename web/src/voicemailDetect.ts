// Live voicemail detection. We stream the call's INCOMING audio (the lead/voicemail
// side, from the Twilio Device) to AssemblyAI's v3 streaming STT and watch the
// transcript for voicemail-greeting phrases. When we see one, we fire onDetected
// (timed to the greeting's pause ~ the beep) so the caller can drop the clip.
import { fetchTranscribeToken } from "./api";

const VM_PHRASES = [
  "leave a message",
  "after the tone",
  "after the beep",
  "at the tone",
  "at the beep",
  "is not available",
  "not available right now",
  "unavailable",
  "record your message",
  "please leave",
  "voicemail",
  "voice mail",
  "the person you",
  "are trying to reach",
  "please record",
  "start recording",
  "when you are finished",
  "your call has been forwarded",
  "has been forwarded to",
  "automated voice",
  "mailbox",
  "wireless customer",
  "google voice",
  "to leave a callback",
  "press pound",
  "press 1",
];

/** Stream `remoteStream` to AssemblyAI; call `onDetected()` once the transcript looks
 *  like a voicemail greeting. Returns a stop() to tear everything down. */
export async function detectVoicemail(
  remoteStream: MediaStream,
  onDetected: () => void,
  onSpeech?: () => void,
): Promise<() => void> {
  const token = await fetchTranscribeToken();
  if (!token) throw new Error("no AssemblyAI streaming token");
  // Universal-3.5 Pro (flagship; multilingual) steered to English-only — same model +
  // language_codes rationale as transcript.ts. Greeting detection needs no domain prompt.
  const url =
    `wss://streaming.assemblyai.com/v3/ws?sample_rate=16000&encoding=pcm_s16le` +
    `&speech_model=universal-3-5-pro&language_codes=${encodeURIComponent('["en"]')}` +
    `&token=${encodeURIComponent(token)}`;
  const ws = new WebSocket(url);
  ws.binaryType = "arraybuffer";

  let stopped = false;
  let fired = false;
  let looksLikeVm = false;
  let transcript = "";
  let fallbackTimer: number | undefined;

  // Own a CLONE of the track — the live coach taps the same remote stream, and closing
  // this context over a shared track can starve the coach's tap (see transcript.ts).
  const owned = new MediaStream(remoteStream.getAudioTracks().map((t) => t.clone()));
  const ctx = new AudioContext({ sampleRate: 16000 });
  const source = ctx.createMediaStreamSource(owned);
  const processor = ctx.createScriptProcessor(4096, 1, 1);
  const mute = ctx.createGain(); // gain 0 so tapping the audio doesn't double it to speakers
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

  const fire = () => {
    if (fired || stopped) return;
    fired = true;
    onDetected();
  };

  ws.onmessage = (m) => {
    let msg: { type?: string; transcript?: string; end_of_turn?: boolean };
    try {
      msg = JSON.parse(typeof m.data === "string" ? m.data : "");
    } catch {
      return;
    }
    if (msg.type !== "Turn" || !msg.transcript) return;
    if (msg.transcript.trim().length > 1) onSpeech?.(); // the far end said something
    transcript = (transcript + " " + msg.transcript).toLowerCase();
    if (!looksLikeVm && VM_PHRASES.some((p) => transcript.includes(p))) {
      looksLikeVm = true;
      console.log("[vm-detect] voicemail greeting detected:", transcript.slice(-90));
      // drop near the beep: prefer the greeting's end-of-turn pause, else a short fallback
      fallbackTimer = window.setTimeout(fire, 4000);
    }
    if (looksLikeVm && msg.end_of_turn) fire();
  };
  ws.onerror = (e) => console.warn("[vm-detect] ws error", e);

  let maxTimer: number | undefined;
  const cleanup = () => {
    if (stopped) return;
    stopped = true;
    if (fallbackTimer) clearTimeout(fallbackTimer);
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
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "Terminate" }));
      ws.close();
    } catch {
      /* ignore */
    }
  };

  // Hard cost cap: never stream more than 50s of audio to AssemblyAI. A voicemail
  // greeting always lands in the first ~30s, so by 50s it's a live human → stop.
  maxTimer = window.setTimeout(() => {
    console.log("[vm-detect] 50s stream cap reached — stopping");
    cleanup();
  }, 50_000);

  return cleanup;
}
