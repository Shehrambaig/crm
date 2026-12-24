// The hidden phone page. It holds the phone line (a Twilio Device registered as the signed-in
// agent), so calls ring and can be placed with no tab open. It can use only chrome.runtime here:
// every setting it needs comes from the background worker at start-up.
const state = { signedIn: false, registered: false, available: true, micOk: false, online: navigator.onLine, serverOk: true, down: false,
  identity: "", name: "", isAdmin: false, error: "", lineError: "", call: null, notice: null, passoff: null,
  callerId: "", callerIds: {}, unread: { sms: 0, voicemail: 0, missed: 0 } };
let base = "", device = null, call = null, tokenTimer = null, missedBeats = 0, notReadySince = 0, tries = 0, connecting = false;
let prefs = { callerId: "", mic: "", speaker: "", ringer: "" };

// "down" = this agent would miss a call: no internet, CRM unreachable, phone line off, signed out or no mic.
// It is only raised after 20 s, so a short blip (a Wi-Fi hop, a token refresh) doesn't cry wolf.
const ready = () => state.online && state.serverOk && state.signedIn && state.registered && state.micOk;
function checkDown() {
  if (ready()) notReadySince = 0; else notReadySince = notReadySince || Date.now();
  const down = !!notReadySince && Date.now() - notReadySince > 20000;
  if (down !== state.down) { state.down = down; send({ src: "phone", type: "state", state }); }
}
setInterval(checkDown, 5000);
window.addEventListener("offline", () => { state.online = false; publish(); });
window.addEventListener("online", () => { state.online = true; publish(); connect(); });

const send = (m) => chrome.runtime.sendMessage(m).catch(() => {});
const publish = () => { checkDown(); send({ src: "phone", type: "state", state }); };
const api = (path, opts = {}) => fetch(base + path, { credentials: "include", ...opts });
const post = (path, body, method = "POST") => api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
const digits10 = (p) => String(p || "").replace(/\D/g, "").slice(-10);
function notice(text, bad = true) { state.notice = { text, bad, at: Date.now() }; publish(); }

// A server reply as {ok, ...body} or {ok:false, error}: the screens show `error` as written.
async function ask(resp) {
  let r;
  try { r = await resp; } catch (e) { return { ok: false, error: "Can't reach the CRM." }; }
  const j = await r.json().catch(() => ({}));
  if (r.ok && j.ok !== false) return { ok: true, ...j };
  if (r.status >= 500 && self.crmReport) crmReport("CRM answered " + r.status, (typeof j.detail === "string" ? j.detail : "") || "server error", new URL(r.url).pathname.replace(/[0-9a-f]{8,}|CA[0-9a-f]+/gi, "…"));
  const why = j.blocked && j.reasons ? "Blocked: " + j.reasons.join("; ") : (typeof j.detail === "string" ? j.detail : j.error) || ("The CRM said " + r.status);
  return { ...j, ok: false, error: why, status: r.status };
}

// A pass-off that was passed to me, including one that rings my phone and not this extension. Asked
// every 5 s; the background worker opens the note page when a new one appears. An older CRM without
// this address answers 404 and nothing happens.
let passoffSig = "null";
async function passoffPoll() {
  if (!state.signedIn || !state.online) return;
  try {
    const r = await api("/api/voice-agent/passoffs/current");
    if (!r.ok) return;
    const p = (await r.json()).passoff;
    const next = p ? { id: p.id, seller: (p.card && p.card.seller) || "", address: (p.card && p.card.address) || "", state: p.state || "", viaPhone: !p.agent } : null;
    const sig = JSON.stringify(next);
    if (sig !== passoffSig) { passoffSig = sig; state.passoff = next; publish(); }
  } catch (e) { /* the next look is 5 s away */ }
}
setInterval(passoffPoll, 5000);

async function micAllowed() {
  try { return (await navigator.permissions.query({ name: "microphone" })).state === "granted"; } catch (e) { return false; }
}

let lastExpired = 0;
async function connect() {
  if (connecting) return;                       // one attempt at a time: overlapping ones only add load
  connecting = true;
  try { await connectOnce(); } finally { connecting = false; }
}

async function connectOnce() {
  clearTimeout(tokenTimer);
  state.micOk = await micAllowed();
  let cfg;
  try {
    const r = await api("/api/dialer/config");
    if (r.status === 401) { state.signedIn = false; state.registered = false; state.error = ""; publish(); return retry(15000); }
    if (!r.ok) throw new Error("server said " + r.status);
    cfg = await r.json();
  } catch (e) {
    state.error = "Can't reach the CRM: " + (e.message || e); state.registered = false; publish(); return retry(15000);
  }
  state.signedIn = true; state.identity = cfg.identity; state.isAdmin = !!cfg.is_admin; state.error = state.lineError;
  state.callerIds = cfg.caller_ids || {};
  state.callerId = (prefs.callerId && state.callerIds[prefs.callerId] !== undefined) ? prefs.callerId : (cfg.caller_id || "");
  try {
    if (device) {
      device.updateToken(cfg.twilio_token);
      if (device.state !== "registered") await device.register();
      // Already connected (signed out of the CRM and back in: the line itself never dropped). No "registered"
      // event comes in that case, so the light is set here; without this it stayed amber for good.
      else if (!state.registered) { state.registered = true; state.error = ""; state.lineError = ""; tries = 0; publish(); beat(); }
    }
    else {
      device = new Twilio.Device(cfg.twilio_token, { closeProtection: false, codecPreferences: ["opus", "pcmu"], logLevel: "silent" });   // its problems reach us through the "error" event and are reported from there
      device.on("registered", () => { state.registered = true; state.error = ""; state.lineError = ""; tries = 0; publish(); beat(); applyAudio(); });
      device.on("unregistered", () => { state.registered = false; publish(); if (!call) retry(Math.min(120000, 10000 * 2 ** tries++)); });   // get the line back, backing off
      // the reason the line is down stays on screen until the line is back (a retry must not wipe it)
      device.on("error", (e) => {
        // 20104: the line's pass expired, which is what happens when the computer sleeps past its renewal.
        // Not a fault: fetch a new pass now and say nothing, unless it keeps happening.
        if (e && e.code === 20104 && Date.now() - lastExpired > 60000) { lastExpired = Date.now(); if (!call) { clearTimeout(tokenTimer); tokenTimer = null; setTimeout(connect, 0); } return; }
        state.lineError = ((e && e.code) ? e.code + ": " : "") + ((e && e.message) || String(e)); state.error = state.lineError; publish(); if (self.crmReport) crmReport("phone line", state.lineError);
      });
      device.on("tokenWillExpire", () => connect());
      device.on("incoming", onIncoming);
      await device.register();
    }
  } catch (e) {
    state.lineError = "Phone line failed: " + (e.message || e); state.error = state.lineError; state.registered = false; publish();
    return retry(Math.min(120000, 10000 * 2 ** tries++));        // 10 s, 20 s, 40 s ... up to 2 min
  }
  publish();
}
function retry(ms) { clearTimeout(tokenTimer); tokenTimer = setTimeout(() => { tokenTimer = null; connect(); }, ms); }

// This background page only has the messaging part of chrome.runtime (no getManifest), so the version is read from the file.
let VERSION = "";
fetch("manifest.json").then((r) => r.json()).then((m) => { VERSION = m.version || ""; }).catch(() => {});

async function beat() {
  if (!state.signedIn) return;
  try {
    const r = await post("/api/voice-agent/ext/heartbeat", { available: state.available && !call, registered: state.registered && state.micOk,
      version: VERSION, line_error: state.registered ? "" : state.lineError });
    if (r.status === 401) { state.signedIn = false; publish(); retry(1000); return; }
    if (r.ok) { const j = await r.json(); state.name = j.name || state.name; }
    missedBeats = 0;
    if (!state.serverOk) { state.serverOk = true; publish(); }
  } catch (e) {
    if (++missedBeats >= 2 && state.serverOk) { state.serverOk = false; publish(); }    // two in a row: the CRM can't see us
    return;
  }
  try {                                                  // new texts, voicemails and missed calls, for the badge
    const r = await api("/api/inbox/unread");
    if (r.ok) {
      const j = await r.json();
      const u = { sms: j.sms_threads || 0, voicemail: (j.voicemails || 0), missed: j.missed_calls || j.missed_without_voicemail || 0 };
      if (JSON.stringify(u) !== JSON.stringify(state.unread)) { state.unread = u; publish(); }
    }
  } catch (e) { /* the badge just keeps its last count */ }
}
setInterval(async () => {
  const mic = await micAllowed();
  if (mic !== state.micOk) { state.micOk = mic; publish(); }
  if (state.online !== navigator.onLine) { state.online = navigator.onLine; publish(); }
  if (state.signedIn && !state.registered && !call && !tokenTimer) connect();   // dropped, and no retry is already waiting
  beat();
}, 30000);

// ---- audio devices ----------------------------------------------------------------------------
async function applyAudio() {
  if (!device || !device.audio) return;
  try { if (prefs.speaker) await device.audio.speakerDevices.set(prefs.speaker); } catch (e) { /* unplugged: Chrome's default is used */ }
  try { if (prefs.ringer) await device.audio.ringtoneDevices.set(prefs.ringer); } catch (e) { /* same */ }
  try { if (prefs.mic) await device.audio.setInputDevice(prefs.mic); } catch (e) { /* same */ }
}
async function listDevices() {
  let all = [];
  try { all = await navigator.mediaDevices.enumerateDevices(); } catch (e) { /* none */ }
  const pick = (kind) => all.filter((d) => d.kind === kind && d.deviceId).map((d) => ({ id: d.deviceId, label: d.label || "Unnamed device" }));
  return { ok: true, mics: pick("audioinput"), speakers: pick("audiooutput"), chosen: { mic: prefs.mic, speaker: prefs.speaker, ringer: prefs.ringer } };
}

// ---- calls ------------------------------------------------------------------------------------
// state.call: { status: ringing|dialing|active, kind: passoff|inbound|outbound, number, name, lead, card, cardId,
//               sid, since, muted, held, conference, members[] }
function wire(c, info) {
  call = c;
  state.call = { status: info.status, kind: info.kind, number: info.number || "", name: info.name || "", lead: info.lead || null,
    card: null, cardId: info.cardId || "", sid: (c.parameters && c.parameters.CallSid) || "", since: Date.now(), muted: false, held: false,
    conference: "", members: [], from: info.number || "" };
  state.notice = null;
  publish();
  const end = () => { if (call === c) { call = null; state.call = null; publish(); beat(); } };
  c.on("accept", () => { if (call !== c) return; state.call = { ...state.call, status: "active", since: Date.now(), sid: (c.parameters && c.parameters.CallSid) || state.call.sid }; publish(); beat(); });
  c.on("disconnect", end); c.on("cancel", end); c.on("reject", end);
  c.on("error", (e) => { notice((e && e.message) || String(e)); if (self.crmReport) crmReport("call failed", ((e && e.code) ? e.code + ": " : "") + ((e && e.message) || String(e))); end(); });
}

async function findLead(number) {
  const d = digits10(number);
  if (d.length !== 10) return null;
  try {
    const r = await api("/api/leads/search?page_size=1&q=" + d);
    if (!r.ok) return null;
    const hit = ((await r.json()).leads || [])[0];
    return hit ? { id: hit.podio_item_id, title: hit.full_name || hit.title || "", address: (hit.property_address && hit.property_address.formatted) || "" } : null;
  } catch (e) { return null; }
}

// The lead's Podio address, when the CRM has it: the call window links to it ("View in Podio").
async function addLink(c) {
  const lead = state.call && state.call.lead;
  if (!lead || !lead.id || lead.link !== undefined) return;
  lead.link = "";
  try { const r = await api("/api/leads/" + lead.id); if (r.ok) { const j = await r.json(); const u = String(j.link || ""); if (call === c && state.call && state.call.lead === lead && /^https:\/\/[a-z0-9.-]*podio\.com\//i.test(u)) { lead.link = u; publish(); } } } catch (e) { /* no link */ }
}

async function onIncoming(c) {
  if (call) { c.reject(); return; }                    // one call at a time
  const p = c.customParameters || new Map();
  const id = p.get("card") || "";
  const from = (c.parameters && c.parameters.From) || "";
  wire(c, { status: "ringing", kind: id ? "passoff" : "inbound", number: from.startsWith("client:") ? "" : from, cardId: id });
  if (id) {
    try {
      const r = await api("/api/voice-agent/ext/card/" + encodeURIComponent(id));
      if (r.ok && call === c && state.call) { const card = await r.json(); state.call.card = card; state.call.number = card.phone || state.call.number; state.call.name = card.seller || ""; publish(); }
    } catch (e) { /* the call still rings without the card */ }
  }
  const lead = await findLead(state.call && state.call.number);
  if (lead && call === c && state.call) { state.call.lead = lead; state.call.name = state.call.name || lead.title; publish(); addLink(c); }
}

async function dial(m) {
  if (call) return { ok: false, error: "You're already on a call." };
  if (!state.registered) return { ok: false, error: "The phone line is not connected." };
  if (!state.micOk) return { ok: false, error: "The microphone isn't allowed. Open the setup page from Settings." };
  const out = await ask(post("/api/dialer/token", { to: m.to, callerid: m.callerId || state.callerId || undefined, podio_item_id: m.leadId || undefined }));
  if (!out.ok) { notice(out.error); return out; }
  const params = {};
  for (const [k, v] of Object.entries(out.params || {})) if (v != null) params[k] = String(v);
  try {
    const c = await device.connect({ params });
    wire(c, { status: "dialing", kind: "outbound", number: params.To || m.to, name: m.name || "", lead: m.leadId ? { id: m.leadId, title: m.name || "", address: m.address || "" } : null });
    if (!m.leadId) findLead(params.To || m.to).then((lead) => { if (lead && call === c && state.call) { state.call.lead = lead; state.call.name = state.call.name || lead.title; publish(); addLink(c); } });
    else addLink(c);
    return { ok: true };
  } catch (e) { const error = "The call could not start: " + (e.message || e); notice(error); if (self.crmReport) crmReport("call could not start", e); return { ok: false, error }; }
}

// Normal CRM calls run in a conference the hand-off engine tracks; it has to be told about this one once.
async function conference() {
  const c = state.call;
  if (c.conference) return { ok: true, conference: c.conference };
  const sid = (call.parameters && call.parameters.CallSid) || c.sid;
  const out = await ask(post("/api/calls/handoff/begin", { kind: c.kind === "outbound" ? "manual" : "inbound", call_sid: sid,
    seller_name: c.name || undefined, podio_item_id: (c.lead && c.lead.id) || undefined }));
  if (out.ok && state.call) { state.call.conference = out.state.conference; state.call.members = out.state.members || []; }
  return out.ok ? { ok: true, conference: out.state.conference } : out;
}
async function syncMembers() {
  const c = state.call;
  if (!c || !c.conference) return;
  const out = await ask(api("/api/calls/handoff/state?conference=" + encodeURIComponent(c.conference)));
  const st = out.state || out;
  if (!out.ok || !state.call || !st.members) return;
  const held = st.seller ? !!st.seller.held : state.call.held;
  if (JSON.stringify(st.members) === JSON.stringify(state.call.members) && held === state.call.held) return;      // nothing new: don't redraw the screens
  state.call.members = st.members; state.call.held = held; publish();
}
setInterval(() => { if (state.call && state.call.conference) syncMembers(); }, 4000);

async function hold(on) {
  const c = state.call;
  if (!c || c.status !== "active") return { ok: false, error: "No live call." };
  let out;
  if (c.kind === "passoff") out = await ask(post("/api/voice-agent/ext/hold", { card: c.cardId, hold: on }));
  else { const conf = await conference(); if (!conf.ok) return conf; out = await ask(post("/api/calls/handoff/hold", { conference: conf.conference, hold: on })); }
  if (out.ok && state.call) { state.call.held = on; publish(); }
  return out;
}

// Warm: ring someone into this call and stay on it.
async function addPerson(m) {
  const c = state.call;
  if (!c || c.status !== "active") return { ok: false, error: "No live call." };
  if (c.kind === "passoff") {
    if (!m.identity) return { ok: false, error: "On a pass-off you can add a teammate whose extension is online." };
    return ask(post("/api/voice-agent/ext/add", { card: c.cardId, identity: m.identity }));
  }
  const conf = await conference(); if (!conf.ok) return conf;
  const out = await ask(post("/api/calls/handoff/add", { conference: conf.conference, email: m.email || undefined, number: m.number || undefined, department: m.department || undefined, name: m.name || undefined }));
  if (out.ok) syncMembers();
  return out;
}

// Leave the call to the people you added (they keep talking to the seller).
async function leave() {
  const c = state.call;
  if (!c) return { ok: false, error: "No live call." };
  const sid = (call.parameters && call.parameters.CallSid) || c.sid;
  const out = c.kind === "passoff" ? await ask(post("/api/voice-agent/ext/leave", { card: c.cardId, call_sid: sid }))
    : c.conference ? await ask(post("/api/calls/handoff/leave", { conference: c.conference })) : { ok: false, error: "Add someone to the call first." };
  if (out.ok && call) call.disconnect();
  return out;
}

// Cold: hand the caller to a teammate or a number and drop off.
async function transfer(m) {
  const c = state.call;
  if (!c || c.status !== "active") return { ok: false, error: "No live call." };
  if (c.kind === "passoff") return { ok: false, error: "On a pass-off, add a teammate and then leave the call." };
  const sid = (call.parameters && call.parameters.CallSid) || c.sid;
  return ask(post("/api/calls/transfer", { call_sid: sid, to_number: m.number || undefined, to_email: m.email || undefined, in_call_number: c.number || undefined }));
}

// The call status picked after a call ("No Answer", "Left VM" ...): saved on the call's log, which the CRM
// copies to the Podio communication item.
async function saveStatus(m) {
  const sid = (m.call && m.call.sid) || m.sid || (state.call && state.call.sid);
  const text = String(m.status || "").trim().slice(0, 40);
  if (!sid) return { ok: false, error: "This call has no log to save the status on." };
  if (!text) return { ok: false, error: "Pick a status." };
  return ask(post("/api/calls/" + encodeURIComponent(sid) + "/log", { status_text: text }));
}

async function saveNote(m) {
  const c = m.call || state.call;                      // the call window passes the ended call, so a note can be saved after hang-up
  if (!c) return { ok: false, error: "No call to add the note to." };
  const text = String(m.text || "").trim();
  if (!text) return { ok: false, error: "The note is empty." };
  const done = [];
  let error = "";
  if (c.sid) { const a = await ask(post("/api/calls/" + encodeURIComponent(c.sid) + "/log", { notes: text })); if (a.ok) done.push("call log"); else error = a.error; }
  if (c.cardId) {                                      // a pass-off: the note also goes on its page, which the CRM shows too
    const p = await ask(post("/api/voice-agent/passoffs/" + encodeURIComponent(c.cardId) + "/note", { text }));
    if (p.ok) done.push("pass-off page"); else if (p.status !== 404) error = error || p.error;
  }
  if (m.toLead && c.lead && c.lead.id) {
    const b = await ask(post("/api/leads/" + c.lead.id + "/comment", { text, prefix: m.prefix || undefined, agent: state.name || undefined }));
    if (b.ok) done.push("lead in Podio"); else error = b.error;
  }
  return done.length ? { ok: true, saved: done, error } : { ok: false, error: error || "Nothing to save the note to." };
}

async function handle(m) {
  switch (m.type) {
    case "getState": return state;
    case "answer": if (call && state.call.status === "ringing") call.accept({ rtcConstraints: { audio: prefs.mic ? { deviceId: { exact: prefs.mic } } : true } }); return { ok: true };
    case "decline": if (call && state.call.status === "ringing") call.reject(); return { ok: true };
    case "hangup": if (call) call.disconnect(); return { ok: true };
    case "mute": if (call) { call.mute(!!m.on); state.call.muted = !!m.on; publish(); } return { ok: true };
    case "digits": if (call && /^[0-9*#w]+$/.test(m.digits || "")) call.sendDigits(m.digits); return { ok: true };
    case "dial": return dial(m);
    case "hold": return hold(!!m.on);
    case "add": return addPerson(m);
    case "leave": return leave();
    case "transfer": return transfer(m);
    case "note": return saveNote(m);
    case "callStatus": return saveStatus(m);
    case "dnc": return ask(post("/api/voice-agent/ext/dnc", { phone: m.phone, reason: m.reason || "" }));
    case "clearNotice": state.notice = null; publish(); return { ok: true };
    case "devices": return listDevices();
    case "setPrefs": prefs = { ...prefs, ...(m.prefs || {}) };
      if (m.prefs && m.prefs.callerId !== undefined && state.callerIds[m.prefs.callerId] !== undefined) state.callerId = m.prefs.callerId;
      await applyAudio(); publish(); return { ok: true };
    case "setAvailable": state.available = !!m.available; publish(); beat();
      post("/api/inbox/availability", { away: !m.available }, "PUT").catch(() => {});      // the CRM's own "away" switch follows it
      return { ok: true };
    case "refresh": tries = 0; if (!state.registered) connect(); else beat(); return { ok: true };
    default: return { ok: false, error: "unknown request" };
  }
}
chrome.runtime.onMessage.addListener((m, _s, reply) => {
  if (!m || m.dst !== "phone") return false;
  handle(m).then(reply, (e) => reply({ ok: false, error: String((e && e.message) || e) }));
  return true;
});

(async () => {
  const boot = (await chrome.runtime.sendMessage({ dst: "sw", type: "boot" }).catch(() => null)) || {};
  base = boot.base || "https://crm.360homeoffers.com";
  state.available = boot.available !== false;
  prefs = { callerId: boot.callerId || "", mic: boot.mic || "", speaker: boot.speaker || "", ringer: boot.ringer || "" };
  connect();
})();
