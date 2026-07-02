// DEV-ONLY canned data for the ?adminui / ?inboxui / ?monitorui preview flags.
// Matched by URL prefix; keeps the phone-system surfaces screenshot-able with no
// backend, mirroring the ?devui mock-agenda trick. Never reached in prod builds
// (the PHONE_STUB gate compiles to false).

const NOW = Date.now();
const ago = (mins: number) => new Date(NOW - mins * 60_000).toISOString();

const STUBS: [string, unknown][] = [
  ["/api/admin/settings", {
    settings: {
      record_calls: false, outbound_ring_secs: 30, pd_lines: 4,
      pd_surplus_policy: "hangup", inbound_ring_secs: 20,
      inbound_ring_numbers: "+16624304416",
      inbound_vm_greeting: "We're sorry we missed your call. Please leave a message after the tone.",
      monitor_enabled: true, sms_stop_footer: true,
    },
    admins: ["dev@360homeoffers.com"],
  }],
  ["/api/admin/balance", { balance: "42.18", currency: "USD" }],
  ["/api/admin/numbers/available", {
    numbers: [
      { phone_number: "+16628901234", friendly_name: "(662) 890-1234", locality: "Greenville", region: "MS", capabilities: { voice: true, SMS: true, MMS: true } },
      { phone_number: "+16624567890", friendly_name: "(662) 456-7890", locality: "Tupelo", region: "MS", capabilities: { voice: true, SMS: true, MMS: true } },
      { phone_number: "+16623334455", friendly_name: "(662) 333-4455", locality: "Oxford", region: "MS", capabilities: { voice: true, SMS: true, MMS: false } },
    ],
    price_note: "$1.15/mo per local number (Twilio US list price)",
  }],
  ["/api/admin/numbers", {
    numbers: [
      { sid: "PN" + "a".repeat(32), phone_number: "+16624304416", friendly_name: "Main · Shehram", capabilities: { voice: true, sms: true, mms: true }, voice_url: "https://crm.example.com/api/twilio/hooks/inbound", sms_url: "https://crm.example.com/api/twilio/hooks/sms", date_created: ago(60 * 24 * 9), wired_to_crm: true, notes: "Primary acquisition line", assigned_agents: ["dev@360homeoffers.com"], is_default_caller_id: true },
      { sid: "PN" + "b".repeat(32), phone_number: "+16015550142", friendly_name: "Jackson MS pool", capabilities: { voice: true, sms: true, mms: true }, voice_url: null, sms_url: null, date_created: ago(60 * 24 * 3), wired_to_crm: false, notes: null, assigned_agents: [], is_default_caller_id: false },
    ],
  }],
  ["/api/admin/users", {
    users: [
      { name: "Shehram Baig", email: "dev@360homeoffers.com", identity: "agent_dev", caller_id: "+16624304416", inbound_ring: true, is_admin: true },
      { name: "Oscar Armando", email: "oscar@360homeoffers.com", identity: "agent_oscar", caller_id: null, inbound_ring: true, is_admin: false },
      { name: "Libet Wright", email: "libet@360homeoffers.com", identity: "agent_libet", caller_id: null, inbound_ring: false, is_admin: false },
    ],
  }],
  ["/api/admin/dnc", {
    total: 3,
    entries: [
      { phone: "6015550188", reason: "Inbound STOP (Twilio)", added_by: null, created_at: ago(90) },
      { phone: "9015550110", reason: "DNC disposition", added_by: "Oscar Armando", created_at: ago(60 * 26) },
      { phone: "6624445555", reason: "Added via admin", added_by: "dev@360homeoffers.com", created_at: ago(60 * 24 * 4) },
    ],
  }],
  ["/api/admin/sms-templates", {
    templates: [
      { id: 1, name: "Appt prep", body: "Hi {first_name}, confirming our call about your property in {city}. Talk soon! Reply STOP to opt out.", enabled: true, created_at: ago(60 * 24 * 12), updated_at: ago(60 * 24 * 2) },
      { id: 2, name: "No-answer follow-up", body: "Hi {first_name}, this is 360HomeOffers — tried reaching you about your property. Is text easier? Reply STOP to opt out.", enabled: true, created_at: ago(60 * 24 * 20), updated_at: ago(60 * 24 * 20) },
    ],
  }],
  ["/api/inbox/unread", { sms_threads: 2, voicemails: 1 }],
  ["/api/inbox/threads/", {
    phone10: "6624015190",
    suppressed: false,
    messages: [
      { id: 1, dir: "out", other: "+16624015190", body: "Hi Faizul, it's Gabriel with 360 Home Offers — just confirming you have my number saved before I call. Reply STOP to opt out.", at: ago(60 * 26), status: "delivered", agent: "Gabriel", read_at: ago(60 * 26) },
      { id: 2, dir: "in", other: "+16624015190", body: "Yes got it. Call me after 3pm.", at: ago(60 * 25), status: null, agent: null, read_at: null },
      { id: 3, dir: "out", other: "+16624015190", body: "Perfect — talk then! Reply STOP to opt out.", at: ago(60 * 24), status: "delivered", agent: "Gabriel", read_at: ago(60 * 24) },
      { id: 4, dir: "in", other: "+16624015190", body: "Actually can we do tomorrow morning instead?", at: ago(12), status: null, agent: null, read_at: null },
    ],
  }],
  ["/api/inbox/threads", {
    threads: [
      { phone10: "6624015190", phone: "+16624015190", last_body: "Actually can we do tomorrow morning instead?", last_dir: "in", last_at: ago(12), total: 4, unread: 2, lead: { podio_item_id: 9999999001, title: "Faizul Islam · 412 Maple St" } },
      { phone10: "9015550110", phone: "+19015550110", last_body: "Perfect — talk then! Reply STOP to opt out.", last_dir: "out", last_at: ago(60 * 3), total: 7, unread: 0, lead: { podio_item_id: 9999999002, title: "Erikson Donis · 88 Lakeview Dr" } },
      { phone10: "6015550188", phone: "+16015550188", last_body: "STOP", last_dir: "in", last_at: ago(60 * 30), total: 2, unread: 0, lead: null },
    ],
  }],
  ["/api/inbox/voicemails", {
    unread: 1,
    voicemails: [
      { id: 1, call_sid: "CAstub1", from_phone: "+16624015190", to_phone: "+16624304416", recording_url: "stub", duration_secs: 24, transcription: "Hey this is Faizul returning your call about the house on Maple Street, give me a call back when you get a chance.", created_at: ago(40), read_at: null, read_by: null },
      { id: 2, call_sid: "CAstub2", from_phone: "+19015550110", to_phone: "+16624304416", recording_url: "stub", duration_secs: 11, transcription: "Call me back please.", created_at: ago(60 * 22), read_at: ago(60 * 20), read_by: "Oscar Armando" },
    ],
  }],
  ["/api/monitor/live", {
    can_coach: true,
    calls: [
      { key: "call-CA1", kind: "manual", conference: "call-CA1", agent: "agent_oscar", agent_call_sid: "CA1", lead_call_sid: "CA2", lead_phone: "+16624015190", lead_name: "Faizul Islam", podio_item_id: 9999999001, direction: "outbound", caller_id: "+16624304416", status: "live", secs: 187, coachable: true },
      { key: "pd-abc-CA9", kind: "pd", conference: "pd-abc", agent: "agent_libet", agent_call_sid: "CA8", lead_call_sid: "CA9", lead_phone: "+19015550110", lead_name: "Erikson Donis", podio_item_id: null, direction: "outbound", caller_id: "+16624304416", status: "live", secs: 43, coachable: true },
      { key: "CAin1", kind: "inbound", conference: null, agent: null, agent_call_sid: null, lead_call_sid: null, lead_phone: "+16018820033", lead_name: null, podio_item_id: null, direction: "inbound", caller_id: "+16624304416", status: "ringing", secs: 9, coachable: false },
    ],
  }],
];

export function stubResponse<T>(url: string, method: string): Promise<T> {
  // Writes pretend to succeed so buttons feel real in previews. Resolution is
  // synchronous so headless screenshots can't race a fake loading delay.
  if (method !== "GET") return Promise.resolve({ ok: true } as T);
  const hit = STUBS.find(([prefix]) => url.startsWith(prefix));
  return Promise.resolve((hit ? hit[1] : {}) as T);
}
