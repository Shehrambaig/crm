// Background worker. Chrome stops it when idle, so it holds no phone line: it only keeps the
// hidden phone page (offscreen.html) alive, shows the ringing call, and remembers two settings.
const DEFAULT_BASE = "https://crm.360homeoffers.com";
let callWindowId = null;
let lastStatus = null;
let wasDown = false;

async function settings() {
  const s = await chrome.storage.local.get({ base: DEFAULT_BASE, available: true });
  return { base: s.base || DEFAULT_BASE, available: !!s.available };
}

async function ensurePhone() {
  if (await chrome.offscreen.hasDocument()) return;
  try {
    await chrome.offscreen.createDocument({
      url: "offscreen.html",
      reasons: ["WEB_RTC", "AUDIO_PLAYBACK", "USER_MEDIA"],
      justification: "Holds the phone connection so a passed-off call can ring and be answered with no tab open.",
    });
  } catch (e) {
    if (!String(e).includes("single offscreen")) console.warn("phone page:", e);
  }
}

chrome.runtime.onInstalled.addListener(async (d) => {
  chrome.alarms.create("keep-phone", { periodInMinutes: 1 });
  await ensurePhone();
  if (d.reason === "install") chrome.tabs.create({ url: chrome.runtime.getURL("setup.html") });
});
chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create("keep-phone", { periodInMinutes: 1 });
  ensurePhone();
});
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "keep-phone") ensurePhone(); });

function badge(state) {
  const call = state.call && state.call.status;
  const [text, color] = call === "ringing" ? ["RING", "#c0392b"] : call === "active" ? ["CALL", "#16794f"]
    : state.down || !state.online ? ["OFF", "#c0392b"] : !state.signedIn ? ["!", "#b9770e"] : !state.registered ? ["off", "#7f8c8d"] : !state.available ? ["away", "#7f8c8d"] : ["", "#16794f"];
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

async function openCallWindow() {
  if (callWindowId !== null) {
    try { await chrome.windows.update(callWindowId, { focused: true, drawAttention: true }); return; } catch (e) { callWindowId = null; }
  }
  const w = await chrome.windows.create({ url: "call.html", type: "popup", width: 380, height: 620, focused: true });
  callWindowId = w.id;
}
chrome.windows.onRemoved.addListener((id) => { if (id === callWindowId) callWindowId = null; });

function why(state) {
  return !state.online ? "No internet connection." : !state.signedIn ? "You're signed out of the CRM." : !state.micOk ? "The microphone isn't allowed."
    : !state.serverOk ? "The CRM can't be reached." : "The phone line is disconnected. Reconnecting…";
}

function onPhoneState(state) {
  badge(state);
  const down = !!state.down && !!state.available;          // only nag someone who means to be taking calls
  if (down && !wasDown) chrome.notifications.create("down", { type: "basic", iconUrl: "icons/icon_128.png", priority: 2, requireInteraction: true,
    title: "CRM Phone is offline", message: why(state) + " Calls passed to you won't ring until this is fixed." });
  if (!down && wasDown) { chrome.notifications.clear("down");
    if (state.available) chrome.notifications.create("up", { type: "basic", iconUrl: "icons/icon_128.png", title: "CRM Phone is back online", message: "Pass-offs can ring you again." }); }
  wasDown = down;
  const status = state.call ? state.call.status : null;
  if (status === lastStatus) return;
  if (status === "ringing") {
    const c = state.call.card;
    chrome.notifications.create("call", {
      type: "basic", iconUrl: "icons/icon_128.png", priority: 2, requireInteraction: true,
      title: c && c.seller ? `Pass-off: ${c.seller}` : "Incoming call",
      message: c && c.address ? c.address : (state.call.from || ""),
      buttons: [{ title: "Answer" }, { title: "Decline" }],
    });
    openCallWindow();
  } else {
    chrome.notifications.clear("call");
    if (status === "active") openCallWindow();
  }
  lastStatus = status;
}

chrome.notifications.onButtonClicked.addListener((id, i) => {
  if (id !== "call") return;
  chrome.runtime.sendMessage({ dst: "phone", type: i === 0 ? "answer" : "decline" }).catch(() => {});
  if (i === 0) openCallWindow();
});
chrome.notifications.onClicked.addListener((id) => { if (id === "call") openCallWindow(); });

chrome.runtime.onMessage.addListener((m, _sender, reply) => {
  if (!m || m.dst === "phone") return false;          // the phone page answers those
  if (m.src === "phone" && m.type === "state") { onPhoneState(m.state); return false; }
  if (m.dst !== "sw") return false;
  if (m.type === "boot") { settings().then(reply); return true; }
  if (m.type === "setAvailable") {
    chrome.storage.local.set({ available: !!m.available }).then(() => {
      chrome.runtime.sendMessage({ dst: "phone", type: "setAvailable", available: !!m.available }).catch(() => {});
      reply({ ok: true });
    });
    return true;
  }
  if (m.type === "setBase") {
    chrome.storage.local.set({ base: m.base || DEFAULT_BASE }).then(async () => {
      if (await chrome.offscreen.hasDocument()) await chrome.offscreen.closeDocument();
      await ensurePhone();
      reply({ ok: true });
    });
    return true;
  }
  if (m.type === "ensurePhone") { ensurePhone().then(() => reply({ ok: true })); return true; }
  return false;
});

ensurePhone();
