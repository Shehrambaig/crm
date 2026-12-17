// DEV-ONLY canned data for the ?adminui / ?inboxui / ?monitorui preview flags.
// Matched by URL prefix; keeps the phone-system surfaces screenshot-able with no
// backend, mirroring the ?devui mock-agenda trick. Never reached in prod builds
// (the PHONE_STUB gate compiles to false).

const NOW = Date.now();
const ago = (mins: number) => new Date(NOW - mins * 60_000).toISOString();
const day = (daysBack: number) => new Date(NOW - daysBack * 86_400_000).toISOString().slice(0, 10);

// Deterministic 30-day activity/cost series (no Math.random — screenshots stay stable).
const SERIES = Array.from({ length: 30 }, (_, i) => {
  const d = 29 - i;
  const wave = 10 + Math.round(8 * Math.sin(i / 3)) + (i % 5);
  return { day: day(d), calls: wave, sms: Math.round(wave / 2), voice_secs: wave * 52, cost: +(wave * 0.045).toFixed(2) };
});

const hubNumber = (o: Record<string, unknown>) => ({
  capabilities: { voice: true, sms: true, mms: true },
  voice_url: "https://crm.360homeoffers.com/api/twilio/hooks/inbound",
  sms_url: "https://crm.360homeoffers.com/api/twilio/hooks/sms",
  wired_to_crm: true, notes: null, assigned_agents: [], is_default_caller_id: false,
  locality: null, region: "MS", emergency_status: "Active",
  emergency_address_sid: "AD" + "e".repeat(32), assignment: null,
  trust: {
    shaken: "twilio-approved", cnam: "twilio-approved", voice_integrity: "twilio-approved",
    a2p_brand: "APPROVED", a2p_campaign: "VERIFIED", spam_flagged: false, checked_at: ago(310),
  },
  monthly_cost: 1.15, usage_30d: 12.4, calls_30d: 310, sms_30d: 120, voice_secs_30d: 16_000,
  costs_synced_at: ago(140),
  ...o,
});

const STUBS: [string, unknown][] = [
  ["/api/admin/numbers/overview", {
    numbers: [
      hubNumber({
        sid: "PN" + "a".repeat(32), phone_number: "+16624304416", friendly_name: "Main · Shehram",
        date_created: ago(60 * 24 * 240), notes: "Primary acquisition line", locality: "Greenville",
        assigned_agents: ["dev@360homeoffers.com"], is_default_caller_id: true,
        assignment: { kind: "agent", target: "dev@360homeoffers.com", assigned_by: "dev@360homeoffers.com", updated_at: ago(60 * 24 * 3) },
        usage_30d: 21.87, calls_30d: 456, sms_30d: 166, voice_secs_30d: 39_480,
      }),
      hubNumber({
        sid: "PN" + "b".repeat(32), phone_number: "+17275550123", friendly_name: "Tampa acquisitions",
        date_created: ago(60 * 24 * 21), locality: "St Petersburg", region: "FL",
        assignment: { kind: "department", target: "Acquisitions", assigned_by: "dev@360homeoffers.com", updated_at: ago(60 * 24 * 2) },
        trust: { shaken: "in-review", cnam: "in-review", voice_integrity: null, a2p_brand: "PENDING", a2p_campaign: null, spam_flagged: false, checked_at: ago(310) },
        usage_30d: 9.12, calls_30d: 240, sms_30d: 88, voice_secs_30d: 12_400,
      }),
      hubNumber({
        sid: "PN" + "c".repeat(32), phone_number: "+17275550188", friendly_name: "July mailer",
        date_created: ago(60 * 24 * 34), locality: "Clearwater", region: "FL",
        assignment: { kind: "campaign", target: "July 2026 Mailer", assigned_by: "dev@360homeoffers.com", updated_at: ago(60 * 24 * 12) },
        trust: { shaken: "twilio-approved", cnam: null, voice_integrity: null, a2p_brand: "APPROVED", a2p_campaign: "VERIFIED", spam_flagged: true, checked_at: ago(310) },
        usage_30d: 38.61, calls_30d: 690, sms_30d: 520, voice_secs_30d: 21_000,
      }),
      hubNumber({
        sid: "PN" + "d".repeat(32), phone_number: "+18885550166", friendly_name: "Toll-free dispo",
        date_created: ago(60 * 24 * 60), region: null,
        assignment: { kind: "department", target: "Disposition", assigned_by: "dev@360homeoffers.com", updated_at: ago(60 * 24 * 9) },
        monthly_cost: 2.15, usage_30d: 4.05, calls_30d: 66, sms_30d: 12, voice_secs_30d: 5_900,
      }),
      hubNumber({
        sid: "PN" + "f".repeat(32), phone_number: "+16015550142", friendly_name: "Jackson MS pool",
        date_created: ago(60 * 24 * 4), voice_url: null, sms_url: null, wired_to_crm: false,
        emergency_status: "Inactive", emergency_address_sid: null, trust: null,
        usage_30d: 0.42, calls_30d: 12, sms_30d: 3, voice_secs_30d: 260, costs_synced_at: ago(140),
      }),
    ],
  }],
  ["/api/admin/numbers/telemetry", {
    days: 30,
    telemetry: {
      "6624304416": { dials: 420, connected: 168, human: 96, screened: 210, acd_secs: 174, silent: 5, inbound_calls: 36, inbound_answered: 30, sms_sent: 130, sms_delivered: 121, sms_failed: 6, sms_filtered: 2, sms_in: 64, stops: 1, answer_pct: 40, human_pct: 46, silent_pct: 3, delivered_pct: 93, stop_pct: 0.8 },
      "7275550123": { dials: 214, connected: 71, human: 38, screened: 102, acd_secs: 121, silent: 6, inbound_calls: 18, inbound_answered: 14, sms_sent: 74, sms_delivered: 66, sms_failed: 4, sms_filtered: 1, sms_in: 22, stops: 1, answer_pct: 33, human_pct: 37, silent_pct: 8, delivered_pct: 89, stop_pct: 1.4 },
      "7275550188": { dials: 300, connected: 36, human: 9, screened: 180, acd_secs: 47, silent: 11, inbound_calls: 4, inbound_answered: 1, sms_sent: 500, sms_delivered: 350, sms_failed: 118, sms_filtered: 88, sms_in: 40, stops: 12, answer_pct: 12, human_pct: 5, silent_pct: 31, delivered_pct: 70, stop_pct: 2.4 },
      "8885550166": { dials: 40, connected: 21, human: 12, screened: 18, acd_secs: 208, silent: 0, inbound_calls: 26, inbound_answered: 22, sms_sent: 10, sms_delivered: 10, sms_failed: 0, sms_filtered: 0, sms_in: 2, stops: 0, answer_pct: 52, human_pct: 67, silent_pct: 0, delivered_pct: 100, stop_pct: 0 },
      "6015550142": { dials: 12, connected: 3, human: 1, screened: 4, acd_secs: 84, silent: 1, inbound_calls: 0, inbound_answered: 0, sms_sent: 3, sms_delivered: 2, sms_failed: 1, sms_filtered: 1, sms_in: 0, stops: 0, answer_pct: 25, human_pct: null, silent_pct: 33, delivered_pct: 67, stop_pct: 0 },
    },
  }],
  ["/api/admin/numbers/targets", {
    agents: [
      { name: "Shehram Baig", email: "dev@360homeoffers.com", department: "Acquisitions" },
      { name: "Oscar Armando", email: "oscar@360homeoffers.com", department: "Acquisitions" },
      { name: "Libet Wright", email: "libet@360homeoffers.com", department: "Disposition" },
      { name: "Tess Nguyen", email: "tess@360homeoffers.com", department: "Transaction Coordinator" },
    ],
    departments: ["Acquisitions", "Disposition", "Transaction Coordinator"],
    campaigns: ["July 2026 Mailer", "Cold list — Tampa"],
  }],
  ["/api/admin/numbers/PN", {  // GET /api/admin/numbers/{sid}/insights (writes short-circuit)
    sid: "PN" + "a".repeat(32),
    phone_number: "+16624304416",
    days: 30,
    series: SERIES,
    sms_errors: [
      { code: "30007", label: "Carrier filtered (spam)", n: 88 },
      { code: "30003", label: "Handset unreachable / off", n: 12 },
      { code: "21610", label: "Recipient opted out (STOP)", n: 6 },
      { code: "30006", label: "Landline or unreachable carrier", n: 4 },
    ],
    recent_calls: [
      { direction: "outbound-pd", from_phone: "+16624304416", to_phone: "+16015550123", status: "completed", duration_secs: 312, answered_by: "human", agent: "Oscar Armando", created_at: ago(65) },
      { direction: "outbound-pd", from_phone: "+16624304416", to_phone: "+19015550110", status: "completed", duration_secs: 4, answered_by: "machine_start", agent: "Oscar Armando", created_at: ago(80) },
      { direction: "inbound", from_phone: "+16624015190", to_phone: "+16624304416", status: "completed", duration_secs: 128, answered_by: null, agent: null, created_at: ago(60 * 5) },
      { direction: "outbound-client", from_phone: "+16624304416", to_phone: "+16624015190", status: "no-answer", duration_secs: 0, answered_by: null, agent: "Shehram Baig", created_at: ago(60 * 7) },
    ],
  }],
  ["/api/admin/settings", {
    settings: {
      record_calls: false, outbound_ring_secs: 30, pd_lines: 4,
      pd_surplus_policy: "message", pd_amd_mode: "async", company_name: "360 Home Offers",
      recording_notice: true, recording_notice_text: "This call may be recorded for quality and training purposes.",
      inbound_screen_forwards: true, inbound_ring_secs: 20,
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
