// API client + types for the phone system: /admin pages, the Inbox, and Monitoring.
// Same conventions as api.ts (API_BASE prefix, JSON errors surfaced as Error.message).

import { API_BASE } from "./api";
import { stubResponse } from "./phoneStubs";

// DEV-ONLY: the ?adminui/?inboxui/?monitorui preview flags render these surfaces
// with canned data and no backend (compiled out of prod builds via import.meta.env.DEV).
export const PHONE_STUB =
  import.meta.env.DEV &&
  typeof location !== "undefined" &&
  ["adminui", "inboxui", "monitorui", "phonestub"].some((f) =>
    new URLSearchParams(location.search).has(f),
  );

async function j<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = `${res.status}`;
    try {
      const body = await res.json();
      msg = body.detail || body.error || msg;
    } catch {
      /* keep status */
    }
    throw new Error(msg);
  }
  return res.json();
}

const get = <T,>(url: string): Promise<T> => {
  if (PHONE_STUB) return stubResponse<T>(url, "GET");
  return fetch(API_BASE + url).then((r) => j<T>(r));
};
const send = <T,>(url: string, method: string, body?: unknown): Promise<T> => {
  if (PHONE_STUB) return stubResponse<T>(url, method);
  return fetch(API_BASE + url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  }).then((r) => j<T>(r));
};

// Voicemail audio is proxied through the CRM (Twilio recording URLs need account auth).
export const voicemailAudioUrl = (id: number) => `${API_BASE}/api/inbox/voicemails/${id}/audio`;

// ---------------------------------------------------------------- settings ---

export interface PhoneSettings {
  record_calls: boolean;
  outbound_ring_secs: number;
  pd_lines: number;
  pd_surplus_policy: "message";
  pd_amd_mode: "async" | "sync";
  company_name: string;
  recording_notice: boolean;
  recording_notice_text: string;
  inbound_screen_forwards: boolean;
  inbound_ring_secs: number;
  inbound_ring_numbers: string;
  inbound_vm_greeting: string;
  monitor_enabled: boolean;
  sms_stop_footer: boolean;
  coach_model: string;
}

export const fetchPhoneSettings = () =>
  get<{ settings: PhoneSettings; admins: string[] }>("/api/admin/settings");
export const savePhoneSettings = (updates: Partial<PhoneSettings>) =>
  send<{ ok: boolean; settings: PhoneSettings }>("/api/admin/settings", "PUT", { updates });

// ----------------------------------------------------------------- numbers ---

export interface OwnedNumber {
  sid: string;
  phone_number: string;
  friendly_name: string | null;
  capabilities: Record<string, boolean>;
  voice_url: string | null;
  sms_url: string | null;
  date_created: string | null;
  wired_to_crm: boolean;
  notes: string | null;
  assigned_agents: string[];
  is_default_caller_id: boolean;
}

export const fetchNumbers = () => get<{ numbers: OwnedNumber[] }>("/api/admin/numbers");
export const fetchBalance = () => get<{ balance: string; currency: string }>("/api/admin/balance");
export const patchNumber = (
  sid: string,
  body: { friendly_name?: string; notes?: string; wire_to_crm?: boolean },
) => send<{ ok: boolean }>(`/api/admin/numbers/${sid}`, "PATCH", body);

export interface AvailableNumber {
  phone_number: string;
  friendly_name: string | null;
  locality: string | null;
  region: string | null;
  capabilities: Record<string, boolean>;
}

export const searchAvailable = (q: {
  area_code?: string;
  contains?: string;
  number_type?: string;
  voice?: boolean;
  sms?: boolean;
  mms?: boolean;
  fax?: boolean;
}) => {
  const p = new URLSearchParams();
  if (q.area_code) p.set("area_code", q.area_code);
  if (q.contains) p.set("contains", q.contains);
  if (q.number_type) p.set("number_type", q.number_type);
  for (const k of ["voice", "sms", "mms", "fax"] as const) {
    if (q[k] !== undefined) p.set(k, String(q[k]));
  }
  return get<{ numbers: AvailableNumber[]; price_note: string }>(
    "/api/admin/numbers/available?" + p.toString(),
  );
};
export const buyNumber = (
  phone_number: string,
  friendly_name?: string,
  geo?: { locality?: string | null; region?: string | null },
) =>
  send<{ ok: boolean; sid: string; phone_number: string; wired_to_crm: boolean }>(
    "/api/admin/numbers/buy", "POST",
    { phone_number, friendly_name, locality: geo?.locality ?? null, region: geo?.region ?? null },
  );
export const releaseNumber = (sid: string, confirm: string) =>
  send<{ ok: boolean; released: string }>(
    `/api/admin/numbers/${sid}?confirm=${encodeURIComponent(confirm)}`, "DELETE",
  );

// ------------------------------------------------------------- numbers hub ---
// The Twilio Management module: overview + telemetry + assignment + insights.

export interface NumberAssignment {
  kind: "agent" | "department" | "campaign";
  target: string;
  assigned_by?: string | null;
  updated_at?: string | null;
}

export interface NumberTrust {
  shaken: string | null;
  cnam: string | null;
  voice_integrity: string | null;
  a2p_brand: string | null;
  a2p_campaign: string | null;
  spam_flagged: boolean;
  checked_at: string | null;
}

export interface HubNumber extends OwnedNumber {
  locality: string | null;
  region: string | null;
  emergency_status: string | null;
  emergency_address_sid: string | null;
  assignment: NumberAssignment | null;
  trust: NumberTrust | null;
  monthly_cost: number | null;
  usage_30d: number;
  calls_30d: number;
  sms_30d: number;
  voice_secs_30d: number;
  costs_synced_at: string | null;
}

export interface NumberTelemetry {
  dials: number;
  connected: number;
  human: number;
  screened: number;
  acd_secs: number;
  silent: number;
  inbound_calls: number;
  inbound_answered: number;
  sms_sent: number;
  sms_delivered: number;
  sms_failed: number;
  sms_filtered: number;
  sms_in: number;
  stops: number;
  answer_pct: number | null;
  human_pct: number | null;
  silent_pct: number | null;
  delivered_pct: number | null;
  stop_pct: number | null;
}

export interface AssignTargets {
  agents: { name: string; email: string; department: string | null }[];
  departments: string[];
  campaigns: string[];
}

export interface NumberInsights {
  sid: string;
  phone_number: string;
  days: number;
  series: { day: string; calls: number; sms: number; voice_secs: number; cost: number }[];
  sms_errors: { code: string; label: string; n: number }[];
  recent_calls: {
    direction: string;
    from_phone: string | null;
    to_phone: string | null;
    status: string | null;
    duration_secs: number | null;
    answered_by: string | null;
    agent: string | null;
    created_at: string;
  }[];
}

export const fetchNumbersOverview = () =>
  get<{ numbers: HubNumber[] }>("/api/admin/numbers/overview");
export const fetchNumbersTelemetry = (days = 30) =>
  get<{ days: number; telemetry: Record<string, NumberTelemetry> }>(
    `/api/admin/numbers/telemetry?days=${days}`,
  );
export const fetchNumberInsights = (sid: string) =>
  get<NumberInsights>(`/api/admin/numbers/${sid}/insights`);
export const fetchAssignTargets = () =>
  get<AssignTargets>("/api/admin/numbers/targets");
export const putAssignment = (
  sid: string,
  kind: NumberAssignment["kind"] | "none",
  target?: string,
) => send<{ ok: boolean }>(`/api/admin/numbers/${sid}/assignment`, "PUT", { kind, target: target ?? null });
export const putSpamFlag = (sid: string, flagged: boolean) =>
  send<{ ok: boolean; spam_flagged: boolean }>(`/api/admin/numbers/${sid}/spam-flag`, "PUT", { flagged });
export const refreshTrust = () =>
  send<{ ok: boolean; checked: number; a2p_brand: string | null; errors: string[] }>(
    "/api/admin/numbers/trust/refresh", "POST",
  );
export const syncNumberCosts = (days?: number) =>
  send<{ ok: boolean; since: string; calls: number; messages: number; rows: number }>(
    "/api/admin/numbers/costs/sync", "POST", { days: days ?? null },
  );

// ------------------------------------------------------------------- users ---

export interface PhoneUser {
  name: string;
  email: string;
  identity: string | null;
  caller_id: string | null;
  inbound_ring: boolean;
  is_admin: boolean;
}

export const fetchPhoneUsers = () => get<{ users: PhoneUser[] }>("/api/admin/users");
export const savePhoneUser = (email: string, body: { caller_id?: string; inbound_ring?: boolean }) =>
  send<{ ok: boolean }>(`/api/admin/users/${encodeURIComponent(email)}`, "PUT", body);

// --------------------------------------------------------------------- dnc ---

export interface DncEntry {
  phone: string;
  reason: string | null;
  added_by: string | null;
  created_at: string;
}

export const fetchDnc = (q: string, offset = 0) =>
  get<{ total: number; entries: DncEntry[] }>(
    `/api/admin/dnc?q=${encodeURIComponent(q)}&offset=${offset}`,
  );
export const addDnc = (phone: string, reason: string) =>
  send<{ ok: boolean; phone: string }>("/api/admin/dnc", "POST", { phone, reason });
export const removeDnc = (phone: string) =>
  send<{ ok: boolean }>(`/api/admin/dnc/${encodeURIComponent(phone)}`, "DELETE");

// SMS templates moved to the Strategy page (api.ts /api/sms/templates/manage);
// the old admin-area template CRUD (/api/admin/sms-templates) was removed here.

// ------------------------------------------------------------------- inbox ---

export interface Thread {
  phone10: string;
  phone: string;
  last_body: string | null;
  last_dir: "in" | "out";
  last_at: string;
  total: number;
  unread: number;
  lead: { podio_item_id: number; title: string | null } | null;
}

export interface ThreadMessage {
  id: number;
  dir: "in" | "out";
  other: string | null;
  body: string | null;
  at: string;
  status: string | null;
  agent: string | null;
  read_at: string | null;
}

// scope: null/absent = admin (whole company inbox); otherwise only the caller's
// assigned numbers are visible — an empty list means nothing is assigned to them.
export const fetchThreads = () =>
  get<{ threads: Thread[]; scope?: { numbers: string[] } | null }>("/api/inbox/threads");
export const fetchThread = (phone: string) =>
  get<{ phone10: string; suppressed: boolean; messages: ThreadMessage[] }>(
    `/api/inbox/threads/${encodeURIComponent(phone)}`,
  );
export const replyThread = (phone: string, message: string) =>
  send<{ ok: boolean }>(`/api/inbox/threads/${encodeURIComponent(phone)}/reply`, "POST", { message });
export const markThreadRead = (phone: string) =>
  send<{ ok: boolean }>("/api/inbox/read", "POST", { phone });

export interface Voicemail {
  id: number;
  call_sid: string | null;
  from_phone: string | null;
  to_phone: string | null;
  recording_url: string | null;
  duration_secs: number | null;
  transcription: string | null;
  created_at: string;
  read_at: string | null;
  read_by: string | null;
}

export const fetchVoicemails = (unreadOnly = false) =>
  get<{ voicemails: Voicemail[]; unread: number }>(
    `/api/inbox/voicemails?unread_only=${unreadOnly}`,
  );
export const markVoicemailRead = (id: number) =>
  send<{ ok: boolean }>(`/api/inbox/voicemails/${id}/read`, "POST");
export const fetchInboxUnread = () =>
  get<{ sms_threads: number; voicemails: number }>("/api/inbox/unread");

// ----------------------------------------------------------------- monitor ---

export interface LiveCallRow {
  key: string;
  kind: "manual" | "pd" | "inbound";
  conference: string | null;
  agent: string | null;
  agent_call_sid: string | null;
  lead_call_sid: string | null;
  lead_phone: string | null;
  lead_name: string | null;
  podio_item_id: number | null;
  direction: string;
  caller_id: string | null;
  status: string;
  secs: number;
  coachable: boolean;
}

export const fetchLiveCalls = () =>
  get<{ calls: LiveCallRow[]; can_coach: boolean }>("/api/monitor/live");
export const mintCoachParams = (conference: string, role: "listen" | "whisper" | "barge", coachCallSid?: string | null) =>
  send<{ ok: boolean; connect_params: Record<string, string> }>("/api/monitor/coach", "POST", {
    conference, role, coach_call_sid: coachCallSid ?? null,
  });
