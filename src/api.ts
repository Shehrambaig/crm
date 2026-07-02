import { useEffect, useRef, useState } from "react";

// When the app is served under a sub-path (prod build with --base=/crm/), every API
// call must carry that prefix. Vite injects BASE_URL ("/crm/" in prod, "/" in dev).
export const API_BASE = (import.meta.env.BASE_URL || "/").replace(/\/$/, "");

export type Bucket = "past_due" | "today" | "future" | "none";

export interface Address {
  formatted?: string | null;
  city?: string | null;
  state?: string | null;
  lat?: number | null;
  lng?: number | null;
}
export interface Lead {
  podio_item_id: number;
  app_item_id?: number | null;
  title?: string | null;
  podio_status?: string | null;
  link?: string | null;
  podio_updated?: string | null;
  full_name?: string | null;
  first_name?: string | null;
  last_name?: string | null;
  phones?: string[] | null;
  lead_status?: string | null;
  lead_temperature?: string | null;
  follow_up_date?: string | null;
  assigned_to?: { item_id?: number; title?: string } | null;
  property_address?: Address | null;
  market_state?: string | null;
  time_zone?: string | null;
  offer_status?: string | null;
  lead_source?: string | null;
  process_call_status?: string | null;
  dialing?: string | null;
  latest_conv_notes?: string | null;
  ai_summary?: string | null;
  // Acquisition grid fields (map to Podio Seller-Leads: Call Attempt Status 1–10,
  // Seller asking $, Max Allowable Offer, Last Contacted Date). Optional — the grid
  // renders "—"/"never"/0 until the backend projects them, so it degrades honestly.
  attempt_count?: number | null;
  seller_asking?: number | null;
  mao?: number | null;
  last_contacted?: string | null;
  bucket: Bucket;
  compliance?: {
    callable: boolean;
    within_window?: boolean;
    suppressed?: boolean;
    local_time?: string;
    tz?: string;
    reasons: string[];
  };
}
export interface Agenda {
  counts: Record<Bucket, number>;
  returned: number;
  leads: Lead[];
}

export async function fetchAgenda(): Promise<Agenda> {
  // URL params scope the agenda (mirror the Podio Seller-Leads filters):
  //   ?manager=<name>&status=<substr>&bucket=past_due
  // e.g. ?manager=Oscar&status=Offer Follow Up&bucket=past_due  -> the 52-lead view.
  const q = typeof location !== "undefined" ? new URLSearchParams(location.search) : new URLSearchParams();
  const manager = q.get("manager");
  const status = q.get("status");
  const bucket = q.get("bucket");
  const params = new URLSearchParams({ limit: manager || status ? "1000" : "200" });
  if (manager) params.set("manager", manager);
  if (status) params.set("status", status);
  if (bucket) params.set("bucket", bucket);
  const res = await fetch(API_BASE + "/api/agenda?" + params.toString());
  if (!res.ok) throw new Error(`agenda ${res.status}`);
  return res.json();
}

async function postJSON(url: string, body: unknown) {
  const res = await fetch(API_BASE + url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.ok ? res.json() : { ok: false, status: res.status };
}

export function postDisposition(
  id: number,
  body: { disposition: string; note?: string; follow_up?: string; agent?: string },
): Promise<{ ok: boolean; auto_text?: { sent: boolean; phone?: string; reason?: string } | null }> {
  return postJSON(`/api/leads/${id}/disposition`, body);
}
export function postCall(id: number, phone: string): Promise<{ ok: boolean; tel?: string }> {
  return postJSON(`/api/leads/${id}/call`, { phone });
}
export function postSms(id: number, to: string, message: string, from?: string) {
  return postJSON(`/api/leads/${id}/sms`, { to, message, from });
}

/* --------------------- auto-dial strategies + dialing --------------------- */
export interface Strategy {
  id: number;
  name: string;
  max_attempts: number;
  delay_min_sec: number;
  delay_max_sec: number;
  sms_enabled: boolean;
  sms_template_id: number | null;
  sms_template_title: string | null;
  is_default: boolean;
  sms_before_call: boolean;
  sms_before_delay_sec: number;
  vm_recording_id: number | null;
}
export type StrategyInput = Omit<Strategy, "id">;
export interface SmsTemplate {
  id: number;
  title: string;
  preview: string;
}

export async function fetchStrategies(): Promise<Strategy[]> {
  const r = await fetch(API_BASE + "/api/strategies");
  return r.ok ? (await r.json()).strategies : [];
}
export async function fetchTemplates(): Promise<SmsTemplate[]> {
  const r = await fetch(API_BASE + "/api/sms/templates");
  return r.ok ? (await r.json()).templates : [];
}
export async function createStrategy(body: StrategyInput): Promise<Strategy> {
  const r = await fetch(API_BASE + "/api/strategies", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `create ${r.status}`);
  return r.json();
}
export async function updateStrategy(id: number, body: StrategyInput): Promise<Strategy> {
  const r = await fetch(API_BASE + `/api/strategies/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `update ${r.status}`);
  return r.json();
}
export async function deleteStrategy(id: number): Promise<void> {
  await fetch(API_BASE + `/api/strategies/${id}`, { method: "DELETE" });
}

export interface DialResult {
  ok: boolean;
  blocked?: boolean;
  call_sid?: string;
  reasons?: string[];
  error?: string;
}
export function postDial(id: number, phone: string): Promise<DialResult> {
  return postJSON(`/api/leads/${id}/dial`, { phone }) as Promise<DialResult>;
}
export type CallStatus = "pending" | "answered" | "no_answer" | "failed";
export interface CallResult {
  found: boolean;
  status: CallStatus;
  disposition?: string | null;
  type?: string | null;
}
export async function fetchCallResult(callSid: string): Promise<CallResult> {
  const r = await fetch(API_BASE + `/api/calls/${encodeURIComponent(callSid)}/result`);
  return r.ok ? r.json() : { found: false, status: "pending" };
}
export interface LatestOutbound extends CallResult {
  call_sid?: string | null;
  created_at?: string | null;
}
export async function fetchLatestOutbound(phone: string): Promise<LatestOutbound> {
  const r = await fetch(API_BASE + `/api/calls/latest-outbound?phone=${encodeURIComponent(phone)}`);
  return r.ok ? r.json() : { found: false, status: "pending" };
}
export interface TemplateSmsResult {
  ok: boolean;
  blocked?: boolean;
  reasons?: string[];
  error?: string;
  to?: string;
}
export function postTemplateSms(id: number, template_id: number): Promise<TemplateSmsResult> {
  return postJSON(`/api/leads/${id}/sms/template`, { template_id }) as Promise<TemplateSmsResult>;
}

// In-browser Twilio dialer: config (token to register the Device) + per-call params.
export interface CallStatusOption {
  id: number;
  text: string;
  color?: string;
  status?: string;
}
export interface DialerConfig {
  twilio_token: string | null;
  caller_id: string | null;
  caller_ids: Record<string, unknown> | null;
  outbound_statuses: CallStatusOption[];
  identity?: string | null;
  /** which account minted the token: "twilio" = the CRM's own; "smrtphone" = resale fallback */
  provider?: "twilio" | "smrtphone";
}
// Short-lived AssemblyAI streaming token (browser streams the call audio for VM detection)
export async function fetchTranscribeToken(): Promise<string | null> {
  const r = await fetch(API_BASE + "/api/dialer/transcribe-token");
  return r.ok ? (await r.json()).token : null;
}

export function postCallLog(
  callSid: string,
  body: { notes?: string; status_id?: number; status_text?: string },
): Promise<{ ok: boolean; saved?: Record<string, unknown>; error?: string }> {
  return postJSON(`/api/calls/${encodeURIComponent(callSid)}/log`, body) as Promise<{
    ok: boolean;
    saved?: Record<string, unknown>;
    error?: string;
  }>;
}

// Voicemail-drop clips (the call stays on smrtPhone; we inject this audio into it)
export interface VmRecording {
  id: number;
  name: string;
  mime: string;
  created_at: string;
}
export async function fetchVmRecordings(): Promise<VmRecording[]> {
  const r = await fetch(API_BASE + "/api/vm/recordings");
  return r.ok ? (await r.json()).recordings : [];
}
export async function uploadVmRecording(name: string, blob: Blob): Promise<{ ok: boolean; id?: number }> {
  const fd = new FormData();
  fd.append("name", name);
  fd.append("file", blob, "vm.webm");
  const r = await fetch(API_BASE + "/api/vm/recordings", { method: "POST", body: fd });
  return r.ok ? r.json() : { ok: false };
}
export async function deleteVmRecording(id: number): Promise<void> {
  await fetch(API_BASE + `/api/vm/recordings/${id}`, { method: "DELETE" });
}
export function vmAudioUrl(id: number): string {
  return API_BASE + `/api/vm/recordings/${id}/audio`;
}

// Call transfer / pass-off
export interface Agent {
  name: string | null;
  number: string;
}
export async function fetchAgents(): Promise<Agent[]> {
  const r = await fetch(API_BASE + "/api/dialer/agents");
  return r.ok ? (await r.json()).agents : [];
}
export interface TransferResult {
  ok: boolean;
  warm?: boolean;
  blocked?: boolean;
  reasons?: string[];
  error?: string;
}
export function postTransfer(
  call_sid: string,
  to_number: string,
  opts: { in_call_number?: string; warm?: boolean } = {},
): Promise<TransferResult> {
  return postJSON("/api/calls/transfer", {
    call_sid,
    to_number,
    in_call_number: opts.in_call_number,
    warm: opts.warm,
  }) as Promise<TransferResult>;
}
export async function fetchDialerConfig(): Promise<DialerConfig> {
  const r = await fetch(API_BASE + "/api/dialer/config");
  if (!r.ok) throw new Error("dialer config " + r.status);
  return r.json();
}
export interface DialerTokenResult {
  ok: boolean;
  params?: Record<string, string | null>;
  blocked?: boolean;
  reasons?: string[];
  error?: string;
}
export function fetchDialerToken(to: string, podio_item_id?: number): Promise<DialerTokenResult> {
  return postJSON("/api/dialer/token", { to, podio_item_id }) as Promise<DialerTokenResult>;
}

// --- CRM-owned Twilio power dialer (app/twilio_dialer.py) ---------------------------
// Distinct from the powerDialer* fns below, which drive the legacy smrtPhone campaign
// puppet; these talk to the CRM's own multi-line engine and surface real error detail.
async function postJSONOrThrow(url: string, body: unknown) {
  const res = await fetch(API_BASE + url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      /* keep the status text */
    }
    throw new Error(detail);
  }
  return res.json();
}

export interface TwilioPdLeg {
  call_sid: string | null;
  lead_id: string;
  name: string;
  phone: string;
  phase: string; // dialing|ringing|answered|bridged|vm_dropped|abandoned|no_answer|done|failed
  answered_by: string | null;
  secs: number;
}
export interface TwilioPdSnapshot {
  session_id: string;
  state: string; // waiting_agent|running|stopping|done
  conference: string;
  caller_id: string;
  lines: number;
  effective_lines: number;
  queue_left: number;
  operator_call_sid: string | null;
  counters: {
    humans_bridged: number;
    humans_abandoned: number;
    abandon_rate: number;
    vm_dropped: number;
    completed: number;
  };
  legs: TwilioPdLeg[];
  actions: { t: number; msg: string }[];
}
export interface TwilioPdStartResult {
  ok: boolean;
  session_id: string;
  conference: string;
  accepted: number;
  excluded: { lead_id: string; reasons: string[] }[];
  connect_params: Record<string, string>;
}
export function twilioPdStart(body: {
  leads: { lead_id: string; phone: string; name?: string; state?: string | null }[];
  lines?: number;
  caller_id?: string;
  vm_clip_id?: number | null;
  surplus_policy?: "hangup" | "message";
  surplus_clip_id?: number | null;
  sms_template_id?: number | null;
  sms_wait_secs?: number;
}): Promise<TwilioPdStartResult> {
  return postJSONOrThrow("/api/twilio/pd/start", body);
}
export async function twilioPdState(sessionId: string): Promise<TwilioPdSnapshot> {
  const r = await fetch(API_BASE + `/api/twilio/pd/${encodeURIComponent(sessionId)}/state`);
  if (!r.ok) throw new Error("pd state " + r.status);
  return r.json();
}
export function twilioPdStop(sessionId: string): Promise<{ ok: boolean }> {
  return postJSONOrThrow(`/api/twilio/pd/${encodeURIComponent(sessionId)}/stop`, {});
}
export function twilioPdLineVm(sessionId: string, callSid: string): Promise<{ ok: boolean }> {
  return postJSONOrThrow(`/api/twilio/pd/${encodeURIComponent(sessionId)}/line/vm`, { call_sid: callSid });
}
export function twilioPdLineHangup(sessionId: string, callSid: string): Promise<{ ok: boolean }> {
  return postJSONOrThrow(`/api/twilio/pd/${encodeURIComponent(sessionId)}/line/hangup`, { call_sid: callSid });
}

// Live state of the browser auto-dialer, surfaced in the desk HUD.
export type AutoPhase =
  | "dialing"
  | "ringing"
  | "connected"
  | "retrying"
  | "texting"
  | "blocked"
  | "done";
export interface AutoDialState {
  leadId: number;
  name: string;
  phase: AutoPhase;
  attempt: number;
  maxAttempts: number;
  note?: string;
}

export const AI_KINDS = [
  "Auto", "Probate", "Foreclosure", "Divorce", "Title Issue",
  "Bankruptcy", "Tax Delinquent", "Vacant / Inherited", "Tired Landlord",
] as const;
export type AiKind = (typeof AI_KINDS)[number];
export interface AiPrep {
  kind: string;
  content: string;
  model: string;
}
export async function postAi(id: number, kind: AiKind): Promise<AiPrep> {
  const r = await fetch(API_BASE + `/api/leads/${id}/ai`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `ai ${r.status}`);
  return r.json();
}

export interface SmsDropResult {
  agent: string | null;
  requested: number;
  sent: { id: number; to: string }[];
  skipped: { id: number; reasons: string[] }[];
  failed: { id: number; error: string }[];
}
export async function postSmsDrop(
  lead_ids: number[],
  template: string,
  from?: string,
): Promise<SmsDropResult> {
  const r = await fetch(API_BASE + "/api/sms/drop", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lead_ids, template, from }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `sms drop ${r.status}`);
  return r.json();
}

export function postLeadSlack(
  id: number,
  note?: string,
  tag_managers = true,
): Promise<{ ok: boolean; ts?: string; error?: string }> {
  return postJSON(`/api/leads/${id}/slack`, { note, tag_managers });
}
export function postDeskStatus(status: string, prev?: string) {
  return postJSON(`/api/desk/status`, { status, prev });
}

/* --------- power dialer: drive smrtPhone's server-side campaign engine (run3) ---------
   Scope the campaign to the selected CRM leads (tag → fieldsMapping → resync), then
   start/pause and read live session state. The 4-line concurrency + lead source are the
   smrtPhone campaign's own settings; these endpoints orchestrate it. */
export interface PdLead {
  podio_item_id: number;
  name?: string | null;
  phone?: string | null;
}
export interface PdBlocked {
  podio_item_id: number;
  name?: string | null;
  reasons: string[];
}
export interface PdRunResult {
  campaign_id: string;
  batch_value: string;
  requested: number;
  callable: PdLead[];
  blocked: PdBlocked[];
  tagged: number[];
  tag_errors: { podio_item_id: number; error: string }[];
  imported?: number | null;
  skipped?: number | null;
  session_id?: string | null;
  started: boolean;
  warning?: string;
}
export interface PdSessionStats {
  lastState?: string;
  idle?: number;
  break?: number;
  connected?: number;
  dialing?: number;
  total?: number;
}
export interface PdSessionState {
  sessionStats?: PdSessionStats | null;
  error?: boolean;
  message?: string;
}

export async function powerDialerRun(body: {
  podio_item_ids: number[];
  campaign_id?: string;
  batch_value?: string;
  start?: boolean;
  call_sid?: string;
}): Promise<PdRunResult> {
  const r = await fetch(API_BASE + "/api/powerdialer/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `run ${r.status}`);
  return r.json();
}
export async function powerDialerSessions(
  campaignId?: string,
): Promise<{ campaign_id: string; session_id: string | null; sessions: unknown }> {
  const q = campaignId ? `?campaign_id=${encodeURIComponent(campaignId)}` : "";
  const r = await fetch(API_BASE + "/api/powerdialer/sessions" + q);
  if (!r.ok) throw new Error(`sessions ${r.status}`);
  return r.json();
}
export async function powerDialerState(sessionId: string): Promise<PdSessionState> {
  const r = await fetch(API_BASE + `/api/powerdialer/session/${encodeURIComponent(sessionId)}/state`);
  if (!r.ok) throw new Error(`state ${r.status}`);
  return r.json();
}
export function powerDialerStart(
  body: { campaign_id?: string; call_sid?: string; session_id?: string } = {},
): Promise<{ ok: boolean; session_id?: string | null }> {
  return postJSON("/api/powerdialer/start", body) as Promise<{ ok: boolean; session_id?: string | null }>;
}
export function powerDialerPause(campaign_id?: string): Promise<{ ok: boolean }> {
  return postJSON("/api/powerdialer/pause", { campaign_id }) as Promise<{ ok: boolean }>;
}
export function powerDialerTerminate(campaign_id: string, lead_id: string): Promise<{ ok: boolean }> {
  return postJSON("/api/powerdialer/line/terminate", { campaign_id, lead_id }) as Promise<{ ok: boolean }>;
}
export function powerDialerLineVm(
  campaign_id: string,
  lead_id: string,
  recording_id?: string,
): Promise<{ ok: boolean }> {
  return postJSON("/api/powerdialer/line/vm", { campaign_id, lead_id, recording_id }) as Promise<{ ok: boolean }>;
}

// Orchestration: first answer bridges to the operator; machine / surplus-answer lines get a
// VM drop + hang-up. Event-driven — the runner is fed line events and exposes a snapshot.
export type PdPhase = "ringing" | "human" | "machine" | "connected" | "vm_dropped" | "dead";
export interface PdLine {
  lead_id: string;
  phase: PdPhase | null;
  vm_dropped: boolean;
}
export interface PdAction {
  action: string;
  lead_id: string;
  reason?: string;
  error?: string;
}
export interface PdOrchestrateSnapshot {
  campaign_id: string;
  session_id: string;
  connected_lead: string | null;
  lines: PdLine[];
  actions: PdAction[];
  vm_dropped: number;
}
export function powerDialerOrchestrateStart(body: {
  campaign_id: string;
  session_id: string;
  vm_recording_id?: string;
}): Promise<{ ok: boolean; session_id: string; campaign_id: string }> {
  return postJSON("/api/powerdialer/orchestrate/start", body) as Promise<{
    ok: boolean;
    session_id: string;
    campaign_id: string;
  }>;
}
export async function powerDialerOrchestrateState(sessionId: string): Promise<PdOrchestrateSnapshot | null> {
  const r = await fetch(API_BASE + `/api/powerdialer/orchestrate/${encodeURIComponent(sessionId)}/state`);
  return r.ok ? r.json() : null;
}
export function powerDialerOrchestrateEvent(
  session_id: string,
  event: Record<string, unknown>,
): Promise<{ ok: boolean; action?: PdAction | null }> {
  return postJSON("/api/powerdialer/orchestrate/event", { session_id, event }) as Promise<{
    ok: boolean;
    action?: PdAction | null;
  }>;
}
export function powerDialerOrchestrateStop(session_id: string): Promise<{ ok: boolean; stopped: boolean }> {
  return postJSON("/api/powerdialer/orchestrate/stop", { session_id }) as Promise<{
    ok: boolean;
    stopped: boolean;
  }>;
}

export interface Comm {
  comm_type?: string | null;
  inbound_status?: string | null;
  outbound_status?: string | null;
  duration?: number | null;
  call_owner_name?: string | null;
  contact_number?: string | null;
  call_notes?: string | null;
  transcription?: string | null;
  text_message?: string | null;
  voicemail?: string | null;
  ai_notes?: string | null;
  google_drive_recording_url?: string | null;
  podio_created?: string | null;
}
export interface InboundCall {
  podio_item_id: number;
  first_name?: string | null;
  last_name?: string | null;
  phone?: string | null;
  action_status?: string | null;
  lead_source?: string | null;
  follow_up_notes?: string | null;
  transcription?: string | null;
  acquisitions_manager_title?: string | null;
  seller_lead_podio_item_id?: number | null;
  podio_created?: string | null;
}

/* ----- lead comms: in-memory TTL cache so revisiting a lead is instant and the next
   leads in the queue can be warmed while the agent works the current one. Also dedupes
   concurrent loads of the same lead (no double-fetch on rapid navigation). */
const COMMS_TTL_MS = 60_000;
interface CommsEntry {
  at: number;
  comms: Comm[];
  inflight?: Promise<Comm[]>;
}
const commsCache = new Map<number, CommsEntry>();

async function loadComms(id: number): Promise<Comm[]> {
  const r = await fetch(API_BASE + `/api/leads/${id}/communications`);
  const comms = r.ok ? (await r.json()).communications : [];
  commsCache.set(id, { at: Date.now(), comms });
  return comms;
}

/** Lead comms, served from cache within TTL; in-flight loads are shared, not duplicated. */
export function fetchLeadComms(id: number): Promise<Comm[]> {
  const e = commsCache.get(id);
  if (e?.inflight) return e.inflight;
  if (e && Date.now() - e.at < COMMS_TTL_MS) return Promise.resolve(e.comms);
  const inflight = loadComms(id);
  commsCache.set(id, { at: e?.at ?? 0, comms: e?.comms ?? [], inflight });
  return inflight.finally(() => {
    const cur = commsCache.get(id);
    if (cur?.inflight === inflight) cur.inflight = undefined;
  });
}

/** Synchronous peek for instant first paint (skip the spinner) when already cached + fresh. */
export function cachedComms(id: number): Comm[] | null {
  const e = commsCache.get(id);
  return e && !e.inflight && Date.now() - e.at < COMMS_TTL_MS ? e.comms : null;
}

/** Warm the cache for a lead the agent is likely to open next (fire-and-forget). */
export function prefetchLeadComms(id: number): void {
  void fetchLeadComms(id).catch(() => {});
}

/** Drop a lead's cached comms (it changed upstream) so the next view reloads it. */
export function invalidateComms(id: number): void {
  commsCache.delete(id);
}

/** One agenda-projected lead, or null if it no longer belongs in the agenda (deleted /
 *  closed / not a seller lead). Used to patch a single SSE-changed row in place. */
export async function fetchAgendaItem(id: number): Promise<Lead | null> {
  const r = await fetch(API_BASE + `/api/agenda/item/${id}`);
  if (!r.ok) return null;
  return (await r.json()).lead ?? null;
}
export async function fetchInbound(): Promise<InboundCall[]> {
  const r = await fetch(API_BASE + "/api/inbound");
  return r.ok ? (await r.json()).inbound : [];
}

export interface User {
  name: string;
  email?: string | null;
  team?: string | null;
  role?: string | null;
  avatar?: string | null;
  podio_user_id?: number | null;
  employee_id?: string | null;
  is_manager: boolean;
  /** on CRM_ADMIN_EMAILS — may open /admin (phone system) and use coach controls */
  is_admin?: boolean;
}
export async function fetchMe(): Promise<User | null> {
  const r = await fetch(API_BASE + "/api/auth/me");
  return r.ok ? r.json() : null;
}
export async function logout() {
  await fetch(API_BASE + "/api/auth/logout", { method: "POST" });
}

export interface Reminder {
  podio_item_id: number;
  name?: string | null;
  phone?: string | null;
  follow_up: string;
  days_overdue: number;
  assigned_to?: string | null;
  lead_status?: string | null;
}
export async function fetchReminders(): Promise<{ count: number; has_more: boolean; reminders: Reminder[] }> {
  const r = await fetch(API_BASE + "/api/reminders");
  return r.ok ? r.json() : { count: 0, has_more: false, reminders: [] };
}

export interface StreamEvent {
  event: string; // "item.create" | "item.update" | "delete" | "passoff" | "ping"
  app_id?: number;
  item_id?: number;
  title?: string;
  lead_name?: string;
  assignee?: string;
  prev_assignee?: string;
  phone?: string;
  status?: string;
}

/** Live agenda with SSE refresh + graceful mock fallback. `onEvent` fires for every
 *  parsed stream event (e.g. pass-off alerts) without re-subscribing on each render. */
export function useAgenda(onEvent?: (e: StreamEvent) => void) {
  const [agenda, setAgenda] = useState<Agenda | null>(null);
  const [live, setLive] = useState(false);
  const [source, setSource] = useState<"live" | "demo">("demo");
  const esRef = useRef<EventSource | null>(null);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent; // always call the latest callback; keep the ES stable

  useEffect(() => {
    let alive = true;
    fetchAgenda()
      .then((a) => alive && (setAgenda(a), setSource("live")))
      .catch(() => alive && (setAgenda(MOCK), setSource("demo")));

    // Throttled authoritative refetch: a burst of upstream changes collapses to at most
    // one /api/agenda per RECONCILE_MS (kills the old refetch-per-event storm). The
    // single-row patch below keeps the UI instant in between; this fixes counts + order.
    const RECONCILE_MS = 1000;
    let lastRun = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const reconcile = () => {
      lastRun = Date.now();
      fetchAgenda().then((a) => alive && setAgenda(a)).catch(() => {});
    };
    const scheduleReconcile = () => {
      const since = Date.now() - lastRun;
      if (since >= RECONCILE_MS) return reconcile(); // leading edge — run now
      if (timer) return; // trailing run already queued
      timer = setTimeout(() => {
        timer = null;
        reconcile();
      }, RECONCILE_MS - since);
    };

    // Patch a single lead into the current agenda immediately (instant feel), no full
    // reload; null removes it (deleted / closed / reassigned out of view).
    const patchLead = (id: number, lead: Lead | null) =>
      setAgenda((cur) => {
        if (!cur) return cur;
        const leads = cur.leads.filter((l) => l.podio_item_id !== id);
        if (lead) leads.unshift(lead); // to the top; the reconcile refetch re-sorts
        return { ...cur, leads };
      });

    const noStream =
      typeof location !== "undefined" && new URLSearchParams(location.search).has("nostream");
    try {
      if (noStream) throw new Error("stream disabled");
      const es = new EventSource(API_BASE + "/api/stream");
      esRef.current = es;
      es.onopen = () => setLive(true);
      es.onerror = () => setLive(false);
      es.onmessage = (m) => {
        let parsed: StreamEvent | null = null;
        try {
          parsed = JSON.parse(m.data);
        } catch {
          return; // "ping"/connected lines aren't JSON — ignore
        }
        if (!parsed) return;
        onEventRef.current?.(parsed);
        const id = parsed.item_id;
        if (id != null) {
          invalidateComms(id); // its call/text history may have changed too
          if (parsed.event === "delete") {
            patchLead(id, null); // instant remove
          } else if (parsed.event === "item.create" || parsed.event === "item.update") {
            fetchAgendaItem(id).then((lead) => alive && patchLead(id, lead)).catch(() => {});
          }
        }
        scheduleReconcile(); // authoritative counts/order, throttled
      };
    } catch {
      /* no SSE in this environment */
    }
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      esRef.current?.close();
    };
  }, []);

  return { agenda, live, source };
}

/* ----------------------------- demo data ----------------------------- */
const mk = (
  id: number,
  first: string,
  last: string,
  status: string,
  temp: string,
  bucket: Bucket,
  city: string,
  state: string,
  phone: string,
  follow: string | null,
  note: string,
  source: string,
): Lead => ({
  podio_item_id: id,
  app_item_id: id,
  title: `${first} ${last}`,
  full_name: `${first} ${last}`,
  first_name: first,
  last_name: last,
  phones: [phone],
  lead_status: status,
  lead_temperature: temp,
  follow_up_date: follow,
  assigned_to: { title: "You" },
  property_address: { formatted: `${city}, ${state}`, city, state },
  market_state: state,
  lead_source: source,
  latest_conv_notes: note,
  bucket,
});

const MOCK: Agenda = {
  counts: { past_due: 4, today: 3, future: 2, none: 1 },
  returned: 10,
  leads: [
    mk(1001, "Marcus", "Delgado", "Follow-Up", "HOT", "past_due", "Bakersfield", "CA", "(661) 555-0142", "2026-06-19", "Wants to close before the foreclosure date. Asked for a firm number.", "PPC"),
    mk(1002, "Renata", "Okafor", "Offer Made", "HOT", "past_due", "Marietta", "GA", "(770) 555-0188", "2026-06-20", "Countered at 215k. Open to creative if we cover back taxes.", "Direct Mail"),
    mk(1003, "Walter", "Hsu", "Contacted", "WARM", "past_due", "Tulsa", "OK", "(918) 555-0119", "2026-06-21", "Probate — waiting on letters testamentary. Call the attorney.", "Probate List"),
    mk(1004, "Dolores", "Whitfield", "Follow-Up", "WARM", "past_due", "Akron", "OH", "(330) 555-0173", "2026-06-21", "Tenant occupied. Needs to talk to her son first.", "Cold Call"),
    mk(1005, "Theo", "Ramsey", "Qualified", "HOT", "today", "Cape Coral", "FL", "(239) 555-0150", "2026-06-22", "Inherited, vacant, motivated. Send the agreement today.", "PPC"),
    mk(1006, "Priya", "Anand", "New Lead", "WARM", "today", "Mesa", "AZ", "(480) 555-0166", "2026-06-22", "Filled out the web form 20 min ago. Strike while hot.", "Web Form"),
    mk(1007, "Garrett", "Boone", "Contacted", "COLD", "today", "Dayton", "OH", "(937) 555-0104", "2026-06-22", "Said maybe in the fall. Light touch.", "Driving for Dollars"),
    mk(1008, "Imani", "Foster", "Follow-Up", "WARM", "future", "Macon", "GA", "(478) 555-0127", "2026-06-25", "Comparing offers. Reconnect Thursday with comps.", "Direct Mail"),
    mk(1009, "Sol", "Berman", "Offer Made", "HOT", "future", "Reno", "NV", "(775) 555-0191", "2026-06-26", "Verbal yes pending spouse. Confirm DocuSign sent.", "Referral"),
    mk(1010, "Faye", "Nakamura", "New Lead", "COLD", "none", "Joliet", "IL", "(815) 555-0138", null, "No follow-up set. Needs triage.", "List Pull"),
  ],
};
