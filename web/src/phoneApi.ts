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
  pd_surplus_policy: "hangup" | "message";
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

export const searchAvailable = (q: { area_code?: string; contains?: string; number_type?: string }) => {
  const p = new URLSearchParams();
  if (q.area_code) p.set("area_code", q.area_code);
  if (q.contains) p.set("contains", q.contains);
  if (q.number_type) p.set("number_type", q.number_type);
  return get<{ numbers: AvailableNumber[]; price_note: string }>(
    "/api/admin/numbers/available?" + p.toString(),
  );
};
export const buyNumber = (phone_number: string, friendly_name?: string) =>
  send<{ ok: boolean; sid: string; phone_number: string; wired_to_crm: boolean }>(
    "/api/admin/numbers/buy", "POST", { phone_number, friendly_name },
  );
export const releaseNumber = (sid: string, confirm: string) =>
  send<{ ok: boolean; released: string }>(
    `/api/admin/numbers/${sid}?confirm=${encodeURIComponent(confirm)}`, "DELETE",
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

// --------------------------------------------------------------- templates ---

export interface SmsTemplate {
  id: number;
  name: string;
  body: string;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export const fetchSmsTemplates = () =>
  get<{ templates: SmsTemplate[] }>("/api/admin/sms-templates");
export const createSmsTemplate = (t: { name: string; body: string; enabled: boolean }) =>
  send<{ ok: boolean; id: number }>("/api/admin/sms-templates", "POST", t);
export const updateSmsTemplate = (id: number, t: { name: string; body: string; enabled: boolean }) =>
  send<{ ok: boolean }>(`/api/admin/sms-templates/${id}`, "PUT", t);
export const deleteSmsTemplate = (id: number) =>
  send<{ ok: boolean }>(`/api/admin/sms-templates/${id}`, "DELETE");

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

export const fetchThreads = () => get<{ threads: Thread[] }>("/api/inbox/threads");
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
