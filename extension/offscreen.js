// The hidden phone page. It holds the phone line (a Twilio Device registered as the signed-in
// agent), so a passed-off call rings with no tab open. It can use only chrome.runtime here.
const state = { signedIn: false, registered: false, available: true, micOk: false, online: navigator.onLine, serverOk: true, down: false,
  identity: "", name: "", error: "", lineError: "", call: null };
let base = "", device = null, call = null, tokenTimer = null, missedBeats = 0, notReadySince = 0, tries = 0, connecting = false;

// "down" = this agent would miss a pass-off: no internet, CRM unreachable, phone line off, signed out or no mic.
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

async function micAllowed() {
  try { return (await navigator.permissions.query({ name: "microphone" })).state === "granted"; } catch (e) { return false; }
}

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
  state.signedIn = true; state.identity = cfg.identity; state.error = state.lineError;
  try {
    if (device) { device.updateToken(cfg.twilio_token); if (device.state !== "registered") await device.register(); }
    else {
      device = new Twilio.Device(cfg.twilio_token, { closeProtection: false, codecPreferences: ["opus", "pcmu"] });
      device.on("registered", () => { state.registered = true; state.error = ""; state.lineError = ""; tries = 0; publish(); beat(); });
      device.on("unregistered", () => { state.registered = false; publish(); if (!call) retry(Math.min(120000, 10000 * 2 ** tries++)); });   // get the line back, backing off
      // the reason the line is down stays on screen until the line is back (a retry must not wipe it)
      device.on("error", (e) => { state.lineError = ((e && e.code) ? e.code + ": " : "") + ((e && e.message) || String(e)); state.error = state.lineError; publish(); });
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
    const r = await api("/api/voice-agent/ext/heartbeat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ available: state.available && !call, registered: state.registered && state.micOk,
        version: VERSION, line_error: state.registered ? "" : state.lineError }),
    });
    if (r.status === 401) { state.signedIn = false; publish(); retry(1000); return; }
    if (r.ok) { const j = await r.json(); state.name = j.name || state.name; }
    missedBeats = 0;
    if (!state.serverOk) { state.serverOk = true; publish(); }
  } catch (e) {
    if (++missedBeats >= 2 && state.serverOk) { state.serverOk = false; publish(); }    // two in a row: the CRM can't see us
  }
}
setInterval(async () => {
  const mic = await micAllowed();
  if (mic !== state.micOk) { state.micOk = mic; publish(); }
  if (state.online !== navigator.onLine) { state.online = navigator.onLine; publish(); }
  if (state.signedIn && !state.registered && !call && !tokenTimer) connect();   // dropped, and no retry is already waiting
  beat();
}, 30000);

async function onIncoming(c) {
  if (call) { c.reject(); return; }                    // one call at a time
  call = c;
  const p = c.customParameters || new Map();
  state.call = { status: "ringing", from: (c.parameters && c.parameters.From) || "", card: null, since: Date.now(), muted: false };
  publish();
  const end = () => { if (call === c) { call = null; state.call = null; publish(); beat(); } };
  c.on("accept", () => { state.call = { ...state.call, status: "active", since: Date.now() }; publish(); beat(); });
  c.on("disconnect", end); c.on("cancel", end); c.on("reject", end);
  c.on("error", (e) => { state.error = (e && e.message) || String(e); end(); });
  const id = p.get("card");
  if (id) {
    try {
      const r = await api("/api/voice-agent/ext/card/" + encodeURIComponent(id));
      if (r.ok && call === c && state.call) { state.call.card = await r.json(); publish(); }
    } catch (e) { /* the call still rings without the card */ }
  }
}

chrome.runtime.onMessage.addListener((m, _s, reply) => {
  if (!m || m.dst !== "phone") return false;
  if (m.type === "getState") { reply(state); return false; }
  if (m.type === "answer" && call && state.call.status === "ringing") call.accept({ rtcConstraints: { audio: true } });
  if (m.type === "decline" && call && state.call.status === "ringing") call.reject();
  if (m.type === "hangup" && call) call.disconnect();
  if (m.type === "mute" && call) { call.mute(!!m.on); state.call.muted = !!m.on; publish(); }
  if (m.type === "setAvailable") { state.available = !!m.available; publish(); beat(); }
  if (m.type === "refresh") { tries = 0; if (!state.registered) connect(); }      // nothing to do while the line is up
  return false;
});

(async () => {
  const boot = (await chrome.runtime.sendMessage({ dst: "sw", type: "boot" }).catch(() => null)) || {};
  base = boot.base || "https://crm.360homeoffers.com";
  state.available = boot.available !== false;
  connect();
})();
