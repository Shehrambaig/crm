// Pass-off (warm transfer) client store. One live pass-off at a time (the operator
// has one mouth): begin registers the conference server-side, add rings a teammate
// into it (auto-holding the seller), leave hands the call over. Same external-store
// pattern as dialer.ts — components subscribe via useHandoff().
import { useEffect, useState } from "react";
import { API_BASE } from "./api";
import { getCurrentCallSid, hopToConference, useDialer } from "./dialer";

export interface HandoffMember {
  call_sid: string;
  name: string;
  phase: "ringing" | "joined" | "left" | "no_answer";
  department: string | null;
  browser: boolean;
}
export interface HandoffSnap {
  conference: string;
  kind: "manual" | "pd" | "inbound";
  seller: { call_sid: string; name: string; phone: string; held: boolean };
  podio_item_id: number | null;
  operator_left: boolean;
  notice: string | null;
  members: HandoffMember[];
  actions: { t: number; msg: string }[];
}
export interface HandoffDept {
  department: string;
  members: number;
  available: number;
}
export interface HandoffPerson {
  name: string | null;
  email: string | null;
  department: string;
  online: boolean;
  available: boolean;
  has_number: boolean;
}
export interface HandoffInvite {
  found: boolean;
  operator?: string;
  seller_name?: string;
  seller_phone?: string;
  podio_item_id?: number | null;
  conference?: string;
}

export interface HandoffState {
  active: HandoffSnap | null;
  busy: boolean;
  error: string | null;
  /** the operator completed a pass-off and dropped off (PD shows Resume dialing) */
  left: boolean;
}

let state: HandoffState = { active: null, busy: false, error: null, left: false };
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
function set(patch: Partial<HandoffState>) {
  state = { ...state, ...patch };
  emit();
}

async function post(url: string, body: unknown) {
  const res = await fetch(API_BASE + url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((j as { detail?: string })?.detail || `HTTP ${res.status}`);
  return j;
}

// ------------------------------------------------------------- state polling
let pollTimer: ReturnType<typeof setInterval> | null = null;

function startPolling(conference: string) {
  stopPolling();
  pollTimer = setInterval(async () => {
    try {
      const res = await fetch(API_BASE + `/api/calls/handoff/state?conference=${encodeURIComponent(conference)}`);
      if (res.status === 404) {
        // the call is over (seller hung up, or the registry expired) — fold the panel
        clearHandoff();
        return;
      }
      if (res.ok) set({ active: (await res.json()).state });
    } catch {
      /* transient network blip — keep the last snapshot */
    }
  }, 2000);
}

function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

export function clearHandoff() {
  stopPolling();
  set({ active: null, busy: false, error: null });
}

// ------------------------------------------------------------------ actions

/** Register the pass-off for the browser's ACTIVE call (manual or inbound — the
 *  backend upgrades an inbound bridge into a conference on the fly). */
export async function beginHandoff(
  kind: "manual" | "inbound",
  meta: { sellerName?: string; podioItemId?: number } = {},
): Promise<HandoffSnap> {
  const callSid = getCurrentCallSid();
  if (!callSid) throw new Error("no active call to pass off");
  set({ busy: true, error: null, left: false });
  try {
    const r = await post("/api/calls/handoff/begin", {
      kind,
      call_sid: callSid,
      seller_name: meta.sellerName,
      podio_item_id: meta.podioItemId,
    });
    set({ active: r.state, busy: false });
    startPolling(r.state.conference);
    return r.state;
  } catch (e) {
    set({ busy: false, error: (e as Error).message });
    throw e;
  }
}

/** PD pass-off: lift the bridged seller out of the session conference, then hop
 *  this Device over to the new pass-off conference (dialing pauses server-side). */
export async function beginPdHandoff(
  sessionId: string,
  sellerCallSid: string,
  meta: { sellerName?: string; podioItemId?: number } = {},
): Promise<HandoffSnap> {
  set({ busy: true, error: null, left: false });
  try {
    const r = await post("/api/calls/handoff/begin", {
      kind: "pd",
      call_sid: sellerCallSid,
      session_id: sessionId,
      seller_name: meta.sellerName,
      podio_item_id: meta.podioItemId,
    });
    await hopToConference(r.connect_params, { name: meta.sellerName, podioItemId: meta.podioItemId });
    set({ active: r.state, busy: false });
    startPolling(r.state.conference);
    return r.state;
  } catch (e) {
    set({ busy: false, error: (e as Error).message });
    throw e;
  }
}

async function action(url: string, body: Record<string, unknown>): Promise<void> {
  const conf = state.active?.conference;
  if (!conf) throw new Error("no pass-off in progress");
  set({ busy: true, error: null });
  try {
    const r = await post(url, { conference: conf, ...body });
    set({ active: r.state, busy: false });
  } catch (e) {
    set({ busy: false, error: (e as Error).message });
    throw e;
  }
}

/** Ring a teammate into the call (auto-holds the seller). Pass exactly one of
 *  department (availability round-robin) / email (specific person) / number. */
export function handoffAdd(target: { department?: string; email?: string; number?: string; name?: string }) {
  return action("/api/calls/handoff/add", target);
}

export function handoffHold(hold: boolean) {
  return action("/api/calls/handoff/hold", { hold });
}

export function handoffDrop(callSid: string) {
  return action("/api/calls/handoff/drop", { call_sid: callSid });
}

/** Complete the pass-off: the server unholds the seller, flips the operator's
 *  EndConferenceOnExit off and hangs up their leg — the browser sees a normal
 *  disconnect (post-call notes card), the call lives on. */
export async function handoffLeave(): Promise<void> {
  await action("/api/calls/handoff/leave", {});
  stopPolling();
  set({ active: null, left: true });
}

export async function fetchHandoffTargets(): Promise<{ departments: HandoffDept[]; members: HandoffPerson[] }> {
  const res = await fetch(API_BASE + "/api/calls/handoff/targets");
  if (!res.ok) throw new Error(`targets ${res.status}`);
  return res.json();
}

/** Context for a ringing pass-off invite (the From is a client: identity) —
 *  who is pulling this agent in, and to which seller. */
export async function fetchHandoffInvite(): Promise<HandoffInvite> {
  const res = await fetch(API_BASE + "/api/calls/handoff/invite");
  return res.ok ? res.json() : { found: false };
}

/** Subscribe a component to the pass-off store (also re-renders on dialer moves). */
export function useHandoff() {
  const [, force] = useState(0);
  useEffect(() => {
    const l = () => force((x) => x + 1);
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  }, []);
  return state;
}

/** DEV-ONLY (`?passoffui`): seed the store so the panel can be styled without a
 *  live call. kind "pd" so useHandoffAutoClear doesn't fold it (no dialer call). */
export function __seedHandoffDemo() {
  stopPolling();
  set({
    active: {
      conference: "call-DEMO",
      kind: "pd",
      seller: { call_sid: "CAseller", name: "Derrek Shipley", phone: "+16025033011", held: true },
      podio_item_id: null,
      operator_left: false,
      notice: null,
      members: [
        { call_sid: "CA1", name: "Dana Dispo", phase: "joined", department: "Disposition", browser: true },
        { call_sid: "CA2", name: "Sam Senior", phase: "ringing", department: null, browser: true },
        { call_sid: "CA3", name: "Uma UW", phase: "no_answer", department: "Underwriting", browser: true },
      ],
      actions: [],
    },
    left: false,
    error: null,
  });
}

/** Fold the panel when the underlying call disappears (seller hung up while we
 *  were NOT mid-leave — leave clears the store itself). Mounted once per panel. */
export function useHandoffAutoClear() {
  const dialer = useDialer();
  const onCall = dialer.status === "oncall";
  useEffect(() => {
    if (!onCall && state.active && state.active.kind !== "pd") clearHandoff();
    // PD: the operator's Device hops conferences mid-flow — the dialer briefly
    // leaves "oncall", so PD cleanup rides on the 404 poll instead.
  }, [onCall]);
}
