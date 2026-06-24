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

export async function fetchLeadComms(id: number): Promise<Comm[]> {
  const r = await fetch(API_BASE + `/api/leads/${id}/communications`);
  return r.ok ? (await r.json()).communications : [];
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
        if (parsed) onEventRef.current?.(parsed);
        // any item change upstream — re-pull the agenda
        fetchAgenda().then((a) => alive && setAgenda(a)).catch(() => {});
      };
    } catch {
      /* no SSE in this environment */
    }
    return () => {
      alive = false;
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
