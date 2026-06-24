// In-browser Twilio dialer. Real calls originate from a Twilio.Device (WebRTC) that
// registers in the browser — exactly what the smrtPhone extension does, and the only
// way a call actually carries audio (a backend voiceout can't). The backend mints the
// Twilio tokens (/api/dialer/config + /api/dialer/token); this module owns the Device
// lifecycle and a single active call, exposed to React via a tiny external store.
import { useEffect, useState } from "react";
import { Device, type Call } from "@twilio/voice-sdk";
import { fetchDialerConfig, fetchDialerToken, postTransfer, type CallStatusOption, type TransferResult } from "./api";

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
}

let state: DialerState = {
  status: "offline",
  error: null,
  muted: false,
  active: null,
  statuses: [],
  lastCall: null,
};
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
function set(patch: Partial<DialerState>) {
  state = { ...state, ...patch };
  emit();
}

let device: Device | null = null;
let currentCall: Call | null = null;
let registerPromise: Promise<Device> | null = null;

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
  const t0 = Date.now();
  const secs = () => ((Date.now() - t0) / 1000).toFixed(1);
  set({ status: "connecting", active: to, error: null });
  call.on("ringing", () => {
    console.log(`[dialer] ringing (${secs()}s)`);
    set({ status: "ringing" });
  });
  call.on("accept", () => {
    console.log(`[dialer] accepted/connected (${secs()}s) — call stays up until hangup`);
    set({ status: "oncall" });
  });
  const end = (label: string) => () => {
    const p = call.parameters as Record<string, string> | undefined;
    // WHO/WHAT ended the call + how long it lasted — this is the line to read if a
    // call seems to end "on its own": the cause comes from Twilio/smrtPhone, not a timer.
    console.log(`[dialer] call ${label} after ${secs()}s`, { CallSid: p?.CallSid });
    if (currentCall === call) currentCall = null;
    // surface the just-ended call for the post-call notes/disposition card
    set({
      status: device ? "ready" : "offline",
      active: null,
      muted: false,
      lastCall: { sid: p?.CallSid, to, name },
    });
  };
  call.on("disconnect", end("disconnect"));
  call.on("cancel", end("cancel"));
  call.on("reject", end("reject"));
  call.on("error", (e: { code?: number; message?: string }) => {
    console.warn(`[dialer] call error after ${secs()}s — code ${e?.code}: ${e?.message}`);
    const p = call.parameters as Record<string, string> | undefined;
    if (currentCall === call) currentCall = null;
    set({
      status: "error",
      error: e?.message || "call error",
      active: null,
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
  const res = await fetchDialerToken(to, opts.podioItemId);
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
  currentCall?.disconnect();
  device?.disconnectAll();
  currentCall = null;
  set({ status: device ? "ready" : "offline", active: null, muted: false });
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
  return { ...state, placeCall, hangup, toggleMute, initDialer, clearLastCall, transfer };
}
