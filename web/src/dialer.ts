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
export interface CallTarget {
  to: string;
  name?: string;
  podioItemId?: number;
  /** true for the power-dialer conference leg (a parked session, not a direct lead call). */
  pd?: boolean;
  /** true for an answered inbound call (its pass-off must upgrade the bridge first). */
  inbound?: boolean;
  /** true for a pass-off conference leg (a PD call lifted out of its session). */
  handoff?: boolean;
}
/** An inbound call ringing THIS browser (simul-ring leg), awaiting answer/decline. */
export interface IncomingInfo {
  /** caller's number (E.164). */
  from: string;
  /** which of our Twilio numbers they dialed. */
  to: string;
}
export interface DialerState {
  status: DialerStatus;
  error: string | null;
  muted: boolean;
  /** E.164 of the number currently being called, if any. */
  active: string | null;
  /** Who the current call is to — grounds the live coach in the right lead (the
   * Manual Dialer can call someone other than the selected Desk lead). */
  callTarget: CallTarget | null;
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
  /** Inbound call ringing this browser, if any — drives the answer/decline banner. */
  incoming: IncomingInfo | null;
}

let state: DialerState = {
  status: "offline",
  error: null,
  muted: false,
  active: null,
  callTarget: null,
  statuses: [],
  lastCall: null,
  voicemailDetected: false,
  callerIds: {},
  callerId: null,
  incoming: null,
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
// The inbound Call ringing this browser (not yet accepted) — see handleIncoming().
let incomingCall: Call | null = null;

// --- inbound calls (the server simul-rings every agent's Device; first accept wins) ---

function handleIncoming(call: Call) {
  const p = call.parameters as Record<string, string> | undefined;
  const from = p?.From || "unknown";
  // Busy (on a call, or already ringing): reject OUR leg only — the other agents'
  // legs keep ringing, and if everyone passes the caller falls through to voicemail.
  if (currentCall || incomingCall) {
    console.log(`[dialer] incoming from ${from} rejected — this browser is busy`);
    try {
      call.reject();
    } catch {
      /* already gone */
    }
    return;
  }
  console.log(`[dialer] incoming call from ${from}`);
  incomingCall = call;
  // Caller hung up, or another agent answered first (Twilio cancels the losing legs).
  const clear = (label: string) => () => {
    if (incomingCall === call) {
      console.log(`[dialer] incoming from ${from} ${label}`);
      incomingCall = null;
      set({ incoming: null });
    }
  };
  call.on("cancel", clear("cancelled (caller hung up or another agent answered)"));
  call.on("disconnect", clear("disconnected"));
  call.on("error", clear("errored"));
  set({ incoming: { from, to: p?.To || "" } });
}

/** Answer the ringing inbound call. `meta` grounds the in-call UI + live coach in the
 *  matched lead (from the caller-ID lookup) — pass what you have, empty is fine. */
export function acceptIncoming(meta: { name?: string; podioItemId?: number } = {}) {
  const call = incomingCall;
  if (!call) return;
  incomingCall = null;
  // Inbound is a live human — never run the outbound answering-machine detector
  // (a stale PD arming would otherwise VM-drop into a real conversation).
  vmDetectArmed = false;
  armedVmClipUrl = null;
  set({ incoming: null });
  const from = (call.parameters as Record<string, string> | undefined)?.From || "unknown";
  wireCall(call, from, { ...meta, inbound: true }); // listeners first, so accept() lands in the wired state
  call.accept();
}

/** Decline the ringing inbound call (this browser's leg only — others keep ringing). */
export function rejectIncoming() {
  const call = incomingCall;
  incomingCall = null;
  set({ incoming: null });
  try {
    call?.reject();
  } catch {
    /* already gone */
  }
}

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

/** Twilio errors an agent can act on, in plain words (31401/31208 = the browser
 *  blocked the microphone — the 2026-07-15 "can't make a call" incident). */
function friendlyError(e: { code?: number; message?: string } | undefined): string {
  const code = e?.code;
  if (code === 31401 || code === 31208 || /NotAllowedError|Permission denied/i.test(e?.message || "")) {
    return "Microphone blocked — click the lock icon in the address bar, allow the microphone, then reload.";
  }
  if (code === 31205 || code === 20104) return "Your phone session expired — reload the page.";
  if (code === 53405 || code === 31005) return "Connection to the phone network failed — check your internet and try again.";
  return e?.message || "phone error";
}

/** Lazily create + register the Twilio Device (idempotent). Registration itself is
 *  prompt-free (safe at app mount, which arms inbound ringing); the mic-permission
 *  prompt comes when a call actually starts — connect() or accept(), both user
 *  gestures (the Call / Answer buttons). */
async function ensureDevice(): Promise<Device> {
  if (device && (device.state === Device.State.Registered || device.state === Device.State.Registering)) {
    return device;
  }
  if (registerPromise) return registerPromise;
  registerPromise = (async () => {
    try {
      return await createAndRegister();
    } catch (e) {
      // Don't wedge at "initializing" — matters for the silent auto-register at app
      // start (inbound arming), where a Twilio-not-configured box must stay quiet.
      set({ status: "offline" });
      throw e;
    }
  })();
  try {
    return await registerPromise;
  } finally {
    registerPromise = null;
  }
}

async function createAndRegister(): Promise<Device> {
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
    // closing/reloading the tab mid-call drops the seller — ask first
    closeProtection: "You're on a call — leaving this page will hang it up.",
  });
  d.on("registered", () => set({ status: "ready", error: null }));
  d.on("unregistered", () => set({ status: "offline" }));
  d.on("incoming", handleIncoming); // inbound simul-ring leg → answer/decline banner
  d.on("error", (e: { code?: number; message?: string }) => set({ status: "error", error: friendlyError(e) }));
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
}

/** Warm up the Device ahead of dialing — and REQUIRED for inbound: only a registered
 *  Device can receive the simul-ring leg, so App calls this once on mount. */
export async function initDialer(): Promise<void> {
  await ensureDevice();
}

// Calls whose teardown must NOT clobber the dialer state or pop the post-call card —
// the old leg of a conference hop (hopToConference) ends while its successor is live.
const suppressedEnds = new WeakSet<Call>();

function wireCall(
  call: Call,
  to: string,
  meta: { name?: string; podioItemId?: number; pd?: boolean; inbound?: boolean; handoff?: boolean } = {},
) {
  const name = meta.name;
  currentCall = call;
  lastCallVmDropped = false; // reset per call
  lastCallHadSpeech = false;
  lastCallDurationMs = 0;
  const t0 = Date.now();
  const secs = () => ((Date.now() - t0) / 1000).toFixed(1);
  set({ status: "connecting", active: to, callTarget: { to, ...meta }, error: null });
  call.on("ringing", () => {
    console.log(`[dialer] ringing (${secs()}s)`);
    set({ status: "ringing" });
  });
  call.on("accept", () => {
    console.log(`[dialer] accepted/connected (${secs()}s) — call stays up until hangup; vm-detect armed=${vmDetectArmed}`);
    set({ status: "oncall" });
    // Listen for a voicemail greeting — but never on PD legs: the agent leg is a
    // parked conference (the server runs AMD there), so streaming it to AssemblyAI
    // would be pure per-minute cost and could misfire an auto-drop into the bridge.
    if (vmDetectArmed && !meta.pd) startVmDetect(call);
  });
  const end = (label: string) => () => {
    if (suppressedEnds.has(call)) {
      console.log(`[dialer] hopped-away leg ${label} — state stays on the live conference call`);
      return;
    }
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
      callTarget: null,
      muted: false,
      voicemailDetected: false,
      lastCall: { sid: p?.CallSid, to, name },
    });
  };
  call.on("disconnect", end("disconnect"));
  call.on("cancel", end("cancel"));
  call.on("reject", end("reject"));
  // Call-quality warnings (high jitter/packet loss/RTT, low MOS) — shown, not fatal.
  call.on("warning", (name: string) => {
    console.warn(`[dialer] call quality warning: ${name}`);
    set({ error: `Call quality issue (${name.replace(/-/g, " ")}) — check your connection.` });
  });
  call.on("warning-cleared", () => set({ error: null }));
  call.on("error", (e: { code?: number; message?: string }) => {
    console.warn(`[dialer] call error after ${secs()}s — code ${e?.code}: ${e?.message}`);
    const p = call.parameters as Record<string, string> | undefined;
    stopVmDetect();
    if (currentCall === call) currentCall = null;
    set({
      status: "error",
      error: friendlyError(e),
      active: null,
      callTarget: null,
      voicemailDetected: false,
      lastCall: { sid: p?.CallSid, to, name },
    });
  });
}

/** Sticky caller ID from a pattern's number pool: the same lead always sees the
 *  same number (a same-area-code one when the pool has it). Rotating numbers per
 *  dial is the pattern carrier spam analytics flag — and a seller calling back
 *  should reach a number they recognize. Mirrors twilio_dialer.caller_for(). */
export function stickyCallerId(pool: string[], leadPhone: string): string | undefined {
  if (!pool.length) return undefined;
  const d = leadPhone.replace(/\D/g, "").slice(-10);
  const local = d.length === 10 ? pool.filter((n) => n.replace(/\D/g, "").slice(-10).slice(0, 3) === d.slice(0, 3)) : [];
  const cands = local.length ? local : pool;
  let h = 0;
  for (const ch of d) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return cands[h % cands.length];
}

/** Place a call to `to` (E.164). Returns the Twilio Call. Throws if blocked/erroring.
 *  `opts.callerId` overrides the browser's "Call from" pick for this one call —
 *  a dialing pattern's caller-number pool rotates through here. */
export async function placeCall(
  to: string,
  opts: { podioItemId?: number; name?: string; callerId?: string; state?: string | null } = {},
): Promise<Call> {
  const d = await ensureDevice();
  // state = the property's state: the calling-window/state-rule fallback when the
  // phone's area code alone can't pin the recipient's time zone
  const res = await fetchDialerToken(to, opts.podioItemId, opts.callerId ?? state.callerId ?? undefined, opts.state);
  if (!res.ok || !res.params) {
    throw new Error(
      res.blocked ? "blocked: " + (res.reasons || []).join(", ") : res.error || "could not get a call token",
    );
  }
  // Twilio connect params must be string-valued — drop nulls.
  const params: Record<string, string> = {};
  for (const [k, v] of Object.entries(res.params)) if (v != null) params[k] = String(v);
  const call = await d.connect({ params });
  wireCall(call, to, { name: opts.name, podioItemId: opts.podioItemId });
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
  set({ status: device ? "ready" : "offline", active: null, callTarget: null, muted: false, voicemailDetected: false });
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

/** Twilio CallSid of the active browser leg (known once the call is accepted). */
export function getCurrentCallSid(): string | undefined {
  return (currentCall?.parameters as Record<string, string> | undefined)?.CallSid;
}

/** Move this Device onto another conference (the PD pass-off hop): the current
 *  leg is dropped WITHOUT firing the post-call card — the conversation continues
 *  on the new leg — and a fresh leg connects with `params` (CRM-signed
 *  Mode=handoff, minted by POST /api/calls/handoff/begin). */
export async function hopToConference(
  params: Record<string, string>,
  meta: { name?: string; podioItemId?: number } = {},
): Promise<Call> {
  const d = await ensureDevice();
  const old = currentCall;
  if (old) {
    suppressedEnds.add(old);
    try {
      old.disconnect();
    } catch {
      /* already gone */
    }
    currentCall = null;
  }
  const call = await d.connect({ params });
  wireCall(call, meta.name || "pass-off", { ...meta, handoff: true });
  return call;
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
  wireCall(call, "power dialer", { name: `Session ${sessionId}`, pd: true });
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
  return {
    ...state,
    placeCall,
    stickyCallerId,
    hangup,
    toggleMute,
    initDialer,
    clearLastCall,
    transfer,
    dropVoicemail,
    acceptIncoming,
    rejectIncoming,
  };
}
