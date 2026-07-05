// In-browser Twilio dialer. Real calls originate from a Twilio.Device (WebRTC) that
// registers in the browser — exactly what the smrtPhone extension does, and the only
// way a call actually carries audio (a backend voiceout can't). The backend mints the
// Twilio tokens (/api/dialer/config + /api/dialer/token); this module owns the Device
// lifecycle and a single active call, exposed to React via a tiny external store.
import { useEffect, useState } from "react";
import { Device, type Call } from "@twilio/voice-sdk";
import {
  fetchDialerConfig,
  fetchDialerToken,
  postDialerHangup,
  postTransfer,
  type CallStatusOption,
  type TransferResult,
} from "./api";
import { detectVoicemail } from "./voicemailDetect";

export type DialerStatus =
  | "offline"
  | "initializing"
  | "ready"
  | "connecting"
  | "ringing"
  | "oncall"
  | "error";

export interface EndedCall {
  sid?: string;
  to: string;
  name?: string;
}
export interface DialerState {
  status: DialerStatus;
  error: string | null;
  muted: boolean;
  /** E.164 of the number currently being called, if any. */
  active: string | null;
  /** smrtPhone outbound disposition options (from config), for the post-call notes card. */
  statuses: CallStatusOption[];
  /** the call that just ended and is awaiting notes/disposition, if any. */
  lastCall: EndedCall | null;
  /** AssemblyAI flagged the current call as a voicemail greeting. */
  voicemailDetected: boolean;
  /** The account's outbound numbers for the "call from" picker: E.164 -> friendly name. */
  callerIds: Record<string, string | null>;
  /** The selected outbound caller ID (which owned number outbound calls show as). */
  callerId: string | null;
}

let state: DialerState = {
  status: "offline",
  error: null,
  muted: false,
  active: null,
  statuses: [],
  lastCall: null,
  voicemailDetected: false,
  callerIds: {},
  callerId: null,
};
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
function set(patch: Partial<DialerState>) {
  state = { ...state, ...patch };
  emit();
}

// --- outbound caller-ID picker ("call from" number) -----------------------------
const CALLER_ID_KEY = "crm.dialer.callerId";
let callerIdsLoaded = false;

function applyCallerIds(callerIds: Record<string, string | null>, defaultId: string | null) {
  const nums = Object.keys(callerIds);
  let saved: string | null = null;
  try {
    saved = localStorage.getItem(CALLER_ID_KEY);
  } catch {
    /* private mode — no persistence */
  }
  // remembered pick wins if the account still owns it; else the server's default; else first owned
  const picked = saved && nums.includes(saved) ? saved : defaultId ?? nums[0] ?? null;
  set({ callerIds, callerId: picked });
}

/** Load the account's owned numbers into the picker (once). Safe to call on mount. */
export async function loadCallerIds(): Promise<void> {
  if (callerIdsLoaded) return;
  callerIdsLoaded = true;
  try {
    const cfg = await fetchDialerConfig();
    applyCallerIds((cfg.caller_ids ?? {}) as Record<string, string | null>, cfg.caller_id);
  } catch {
    callerIdsLoaded = false; // allow a later retry
    /* Twilio unreachable — picker stays hidden; dialing uses the server default */
  }
}

/** Choose which owned number outbound calls show as caller ID. Persisted per browser. */
export function setCallerId(id: string) {
  try {
    localStorage.setItem(CALLER_ID_KEY, id);
  } catch {
    /* private mode */
  }
  set({ callerId: id });
}

let device: Device | null = null;
let currentCall: Call | null = null;
let registerPromise: Promise<Device> | null = null;

// Live voicemail detection (AssemblyAI). Armed only when there are VM clips to drop.
let vmDetectArmed = false;
let vmStop: (() => void) | null = null;
export function armVoicemailDetection(enabled: boolean) {
  vmDetectArmed = enabled;
}

// The clip auto-dropped when a voicemail is detected — set per-call by the runner with the
// strategy's chosen clip, or to a default for manual calls. null = detect but don't auto-drop.
let armedVmClipUrl: string | null = null;
export function setArmedVmClip(url: string | null) {
  armedVmClipUrl = url;
}
let lastCallVmDropped = false;
export function wasLastCallVmDropped(): boolean {
  return lastCallVmDropped;
}
// Abort hook for an in-flight VM clip drop (set while dropVoicemail plays).
let vmDropCancel: (() => void) | null = null;
function cancelVmDrop() {
  if (vmDropCancel) {
    console.log("[dialer] VM drop cancelled by agent");
    vmDropCancel();
    vmDropCancel = null;
  }
}
// Hands-off outcome classification (from the AssemblyAI stream + call duration), so the
// runner can advance/retry without a manual disposition card.
let lastCallHadSpeech = false;
let lastCallDurationMs = 0;
export function getLastCallOutcome(): "voicemail" | "human" | "noanswer" {
  if (lastCallVmDropped) return "voicemail";
  // the far end spoke (not a VM greeting) OR the call lasted past the ring window ⇒ answered
  if (lastCallHadSpeech || lastCallDurationMs > 32000) return "human";
  return "noanswer";
}

/** The active call's INCOMING (seller) audio stream, or null if not yet available.
 *  Same extraction the vm-detector uses — Twilio exposes it a beat after 'accept'. */
export function getCurrentRemoteStream(): MediaStream | null {
  const call = currentCall;
  if (!call) return null;
  const getRemote = (call as unknown as { getRemoteStream?: () => MediaStream | null }).getRemoteStream;
  const mh = (call as unknown as { _mediaHandler?: { _remoteStream?: MediaStream } })._mediaHandler;
  const s = (getRemote && getRemote.call(call)) || mh?._remoteStream || null;
  return s && s.getAudioTracks().length ? s : null;
}

/** Poll until the seller's audio stream is ready (media arrives shortly after accept). */
export async function waitForRemoteStream(timeoutMs = 8000): Promise<MediaStream | null> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const s = getCurrentRemoteStream();
    if (s) return s;
    // Poll fast (100ms) so STT starts within ~a tenth of a second of the call connecting —
    // otherwise we lose the seller's opening words before transcription is even live.
    await new Promise((r) => setTimeout(r, 100));
  }
  return null;
}

function startVmDetect(call: Call) {
  let tries = 0;
  const attempt = () => {
    if (currentCall !== call) return; // call ended / changed → stop polling
    const getRemote = (call as unknown as { getRemoteStream?: () => MediaStream | null }).getRemoteStream;
    const mh = (call as unknown as { _mediaHandler?: { _remoteStream?: MediaStream } })._mediaHandler;
    const s = (getRemote && getRemote.call(call)) || mh?._remoteStream || null;
    const remote = s && s.getAudioTracks().length ? s : null;
    if (remote) {
      console.log("[vm-detect] streaming call audio to AssemblyAI");
      detectVoicemail(remote, () => {
        set({ voicemailDetected: true });
        // auto-drop the armed clip into the voicemail, then hang up (runner reads the flag)
        if (armedVmClipUrl) {
          dropVoicemail(armedVmClipUrl)
            .then(() => {
              lastCallVmDropped = true;
              hangup();
            })
            .catch((e) => console.warn("[vm-detect] auto-drop failed:", e?.message || e));
        }
      }, () => {
        lastCallHadSpeech = true; // the far end said something → a human answered
      })
        .then((stop) => {
          if (currentCall === call) vmStop = stop;
          else stop(); // call already ended
        })
        .catch((e) => console.warn("[vm-detect] could not start:", e?.message || e));
      return;
    }
    // the remote stream isn't ready at 'accept' — media arrives a beat later
    if (++tries < 20) setTimeout(attempt, 300);
    else console.warn("[vm-detect] no remote audio stream after waiting ~6s");
  };
  attempt();
}

function stopVmDetect() {
  if (vmStop) {
    vmStop();
    vmStop = null;
  }
}

/** Lazily create + register the Twilio Device (idempotent). The first call triggers
 *  the browser's mic-permission prompt, so it must run from a user gesture. */
async function ensureDevice(): Promise<Device> {
  if (device && (device.state === Device.State.Registered || device.state === Device.State.Registering)) {
    return device;
  }
  if (registerPromise) return registerPromise;
  registerPromise = (async () => {
    set({ status: "initializing", error: null });
    const cfg = await fetchDialerConfig();
    if (cfg.outbound_statuses?.length) set({ statuses: cfg.outbound_statuses });
    if (!callerIdsLoaded) {
      callerIdsLoaded = true;
      applyCallerIds((cfg.caller_ids ?? {}) as Record<string, string | null>, cfg.caller_id);
    }
    if (!cfg.twilio_token) throw new Error("server returned no Twilio token");
    const d = new Device(cfg.twilio_token, {
      logLevel: "error",
      // opus for quality, pcmu fallback — matches the extension's setup
      codecPreferences: ["opus", "pcmu"] as unknown as Call.Codec[],
    });
    d.on("registered", () => set({ status: "ready", error: null }));
    d.on("unregistered", () => set({ status: "offline" }));
    d.on("error", (e: { message?: string }) => set({ status: "error", error: e?.message || "device error" }));
    d.on("tokenWillExpire", async () => {
      try {
        const c = await fetchDialerConfig();
        if (c.twilio_token) d.updateToken(c.twilio_token);
      } catch {
        /* a failed refresh surfaces as a device error on next use */
      }
    });
    await d.register();
    device = d;
    return d;
  })();
  try {
    return await registerPromise;
  } finally {
    registerPromise = null;
  }
}

/** Warm up the Device ahead of dialing (optional; also fine to let placeCall do it). */
export async function initDialer(): Promise<void> {
  await ensureDevice();
}

function wireCall(call: Call, to: string, name?: string) {
  currentCall = call;
  lastCallVmDropped = false; // reset per call
  lastCallHadSpeech = false;
  lastCallDurationMs = 0;
  const t0 = Date.now();
  const secs = () => ((Date.now() - t0) / 1000).toFixed(1);
  set({ status: "connecting", active: to, error: null });
  call.on("ringing", () => {
    console.log(`[dialer] ringing (${secs()}s)`);
    set({ status: "ringing" });
  });
  call.on("accept", () => {
    console.log(`[dialer] accepted/connected (${secs()}s) — call stays up until hangup; vm-detect armed=${vmDetectArmed}`);
    set({ status: "oncall" });
    if (vmDetectArmed) startVmDetect(call); // listen for a voicemail greeting
  });
  const end = (label: string) => () => {
    const p = call.parameters as Record<string, string> | undefined;
    // WHO/WHAT ended the call + how long it lasted — this is the line to read if a
    // call seems to end "on its own": the cause comes from Twilio/smrtPhone, not a timer.
    console.log(`[dialer] call ${label} after ${secs()}s`, { CallSid: p?.CallSid });
    lastCallDurationMs = Date.now() - t0;
    stopVmDetect();
    if (currentCall === call) currentCall = null;
    // surface the just-ended call for the post-call notes/disposition card
    set({
      status: device ? "ready" : "offline",
      active: null,
      muted: false,
      voicemailDetected: false,
      lastCall: { sid: p?.CallSid, to, name },
    });
  };
  call.on("disconnect", end("disconnect"));
  call.on("cancel", end("cancel"));
  call.on("reject", end("reject"));
  call.on("error", (e: { code?: number; message?: string }) => {
    console.warn(`[dialer] call error after ${secs()}s — code ${e?.code}: ${e?.message}`);
    const p = call.parameters as Record<string, string> | undefined;
    stopVmDetect();
    if (currentCall === call) currentCall = null;
    set({
      status: "error",
      error: e?.message || "call error",
      active: null,
      voicemailDetected: false,
      lastCall: { sid: p?.CallSid, to, name },
    });
  });
}

/** Place a call to `to` (E.164). Returns the Twilio Call. Throws if blocked/erroring. */
export async function placeCall(
  to: string,
  opts: { podioItemId?: number; name?: string } = {},
): Promise<Call> {
  const d = await ensureDevice();
  const res = await fetchDialerToken(to, opts.podioItemId, state.callerId ?? undefined);
  if (!res.ok || !res.params) {
    throw new Error(
      res.blocked ? "blocked: " + (res.reasons || []).join(", ") : res.error || "could not get a call token",
    );
  }
  // Twilio connect params must be string-valued — drop nulls.
  const params: Record<string, string> = {};
  for (const [k, v] of Object.entries(res.params)) if (v != null) params[k] = String(v);
  const call = await d.connect({ params });
  wireCall(call, to, opts.name);
  return call;
}

/** Dismiss the post-call card (after notes/disposition are saved, or skipped). */
export function clearLastCall() {
  set({ lastCall: null });
}

export function hangup() {
  // Ending a call must ALWAYS work, whatever state we're in: cancel a VM drop
  // mid-play, stop the detector, drop the browser leg, and belt-and-braces tell
  // the server to end the leg + its children (kills the lead leg even if the
  // browser side is wedged — no orphan call can keep running).
  const sid = (currentCall?.parameters as Record<string, string> | undefined)?.CallSid;
  cancelVmDrop();
  stopVmDetect();
  currentCall?.disconnect();
  device?.disconnectAll();
  currentCall = null;
  set({ status: device ? "ready" : "offline", active: null, muted: false, voicemailDetected: false });
  if (sid) postDialerHangup(sid).catch(() => {});
}

/** Voicemail drop: inject a prerecorded clip's audio into the LIVE smrtPhone call
 *  (replaces the mic input with the clip). The call stays entirely on smrtPhone —
 *  only the audio is ours. Resolves when the clip finishes; the caller then hangs up. */
export async function dropVoicemail(audioUrl: string): Promise<void> {
  const call = currentCall;
  if (!call) throw new Error("no active call to drop a voicemail into");
  const ctx = new AudioContext();
  try {
    if (ctx.state === "suspended") await ctx.resume();
    const resp = await fetch(audioUrl, { credentials: "include" });
    if (!resp.ok) throw new Error("could not load the recording");
    const buf = await ctx.decodeAudioData(await resp.arrayBuffer());
    if (currentCall !== call) throw new Error("call ended before the voicemail could drop");
    const dest = ctx.createMediaStreamDestination();
    const node = ctx.createBufferSource();
    node.buffer = buf;
    node.connect(dest);
    const clipTrack = dest.stream.getAudioTracks()[0];
    // Inject via the peer connection's audio sender — replaceTrack is IN-PLACE (no
    // renegotiation), so it swaps the mic for the clip without risking a call drop.
    const pc = (call as unknown as { _mediaHandler?: { version?: { pc?: RTCPeerConnection } } })._mediaHandler
      ?.version?.pc;
    const sender = pc?.getSenders?.().find((s) => s.track?.kind === "audio");
    if (sender) {
      await sender.replaceTrack(clipTrack);
    } else {
      // fallback: the Call's single-arg input swap
      const callSetTracks = (call as unknown as { _setInputTracksFromStream?: (s: MediaStream) => Promise<void> })
        ._setInputTracksFromStream;
      if (typeof callSetTracks !== "function")
        throw new Error("could not access the call's audio to inject the voicemail");
      await callSetTracks.call(call, dest.stream);
    }
    // Lead-in silence so the message lands AFTER the beep. We drop the instant the greeting
    // is detected, but the VM only records after the beep (~1-2s later). Playing silence
    // first means the actual words start once recording has begun → captured in full.
    const LEAD_SILENCE_SEC = 2.5;
    console.log(`[dialer] dropping voicemail clip (${LEAD_SILENCE_SEC}s lead silence so it lands after the beep)`);
    await new Promise<void>((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        vmDropCancel = null;
        resolve();
      };
      // registered globally so hangup() can abort the drop mid-play — the agent
      // must never be locked out of ending a call while a clip plays
      vmDropCancel = () => {
        try {
          node.stop();
        } catch {
          /* not started yet / already stopped */
        }
        finish();
      };
      node.onended = finish;
      node.start(ctx.currentTime + LEAD_SILENCE_SEC);
    });
  } finally {
    try {
      await ctx.close();
    } catch {
      /* ignore */
    }
  }
}

export function toggleMute(): boolean {
  if (!currentCall) return false;
  const next = !currentCall.isMuted();
  currentCall.mute(next);
  set({ muted: next });
  return next;
}

export function getCurrentCall(): Call | null {
  return currentCall;
}

/** Pass the live call to another agent/number. warm=false is a blind transfer; warm=true
 *  adds them as a participant (you brief them, then hang up to complete). */
export async function transfer(
  toNumber: string,
  opts: { warm?: boolean } = {},
): Promise<TransferResult> {
  const p = currentCall?.parameters as Record<string, string> | undefined;
  const sid = p?.CallSid;
  if (!sid) throw new Error("no active call to transfer");
  return postTransfer(sid, toNumber, { in_call_number: state.active || undefined, warm: opts.warm });
}

/** Join a CRM power-dialer session (Twilio provider): the Device leg parks in the
 *  session's conference and answered leads are bridged in server-side. The agent's
 *  hangup ends the whole session (their leg ends the conference on exit). */
export async function connectPdSession(sessionId: string, params: Record<string, string>): Promise<Call> {
  const d = await ensureDevice();
  const call = await d.connect({ params });
  wireCall(call, "power dialer", `Session ${sessionId}`);
  return call;
}

/** Join a live call's conference as a MONITOR (listen/whisper/barge). Params come
 *  CRM-signed from POST /api/monitor/coach; the voice webhook verifies them. The
 *  coach leg is intentionally NOT wired into the dialer's call state — it isn't a
 *  sales call and must not trigger the post-call card. The caller owns disconnect. */
export async function connectCoach(params: Record<string, string>): Promise<Call> {
  const d = await ensureDevice();
  return d.connect({ params });
}

/** For the auto-dialer: place a call and hand back the real Twilio CallSid (once known)
 *  plus a promise that resolves when the call ends. The caller then classifies the
 *  outcome (answered / no-answer) from smrtPhone's disposition. */
export async function dialForRunner(
  to: string,
  opts: { podioItemId?: number; name?: string } = {},
): Promise<{ getSid: () => string | undefined; ended: Promise<void> }> {
  const call = await placeCall(to, opts);
  const params = call.parameters as Record<string, string> | undefined;
  let sid: string | undefined = params?.CallSid;
  const ended = new Promise<void>((resolve) => {
    call.on("accept", () => {
      const p = call.parameters as Record<string, string> | undefined;
      sid = p?.CallSid || sid;
    });
    const done = () => resolve();
    call.on("disconnect", done);
    call.on("cancel", done);
    call.on("reject", done);
    call.on("error", done);
  });
  return { getSid: () => sid, ended };
}

/** Subscribe a component to the dialer's live state. */
export function useDialer() {
  const [, force] = useState(0);
  useEffect(() => {
    const l = () => force((x) => x + 1);
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  }, []);
  return { ...state, placeCall, hangup, toggleMute, initDialer, clearLastCall, transfer, dropVoicemail };
}
