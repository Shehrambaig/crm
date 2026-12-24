// Background worker. Chrome stops it when idle, so it holds no phone line: it keeps the hidden
// phone page (offscreen.html) alive, shows the ringing call, stores the settings, and passes
// click-to-call requests from web pages to the phone page.
try { importScripts("report.js"); } catch (e) { /* problem reports are an extra: the phone works without them */ }
const DEFAULT_BASE = "https://crm.360homeoffers.com";
const DEFAULTS = { base: DEFAULT_BASE, available: true, callerId: "", mic: "", speaker: "", ringer: "", dark: false, everywhere: false };
// Chrome stops this worker after ~30 s idle, in the middle of a call too, and every variable here
// starts again from scratch. What must outlive that (the last call status, the call window) is kept
// in chrome.storage.session, and the call window is found by asking Chrome which windows exist.
let opening = null;                                         // one call window being opened at a time
let wasDown = false;
let lastUnread = null;

async function settings() {
  const s = await chrome.storage.local.get(DEFAULTS);
  return { ...s, base: s.base || DEFAULT_BASE, available: !!s.available };
}

async function ensurePhone() {
  if (await chrome.offscreen.hasDocument()) return;
  try {
    await chrome.offscreen.createDocument({
      url: "offscreen.html",
      reasons: ["WEB_RTC", "AUDIO_PLAYBACK", "USER_MEDIA"],
      justification: "Holds the phone connection so calls can ring, be answered and be placed with no tab open.",
    });
  } catch (e) {
    if (!String(e).includes("single offscreen")) console.warn("phone page:", e);
  }
}
const toPhone = async (m) => { await ensurePhone(); return chrome.runtime.sendMessage({ dst: "phone", ...m }).catch(() => ({ ok: false, error: "The phone line is starting. Try again in a moment." })); };

// Click-to-call on every website is opt-in (Settings): it needs Chrome's "all sites" permission.
async function syncEverywhere() {
  const { everywhere } = await settings();
  const has = everywhere && await chrome.permissions.contains({ origins: ["*://*/*"] });
  const cur = await chrome.scripting.getRegisteredContentScripts({ ids: ["everywhere"] }).catch(() => []);
  if (has && !cur.length) await chrome.scripting.registerContentScripts([{ id: "everywhere", matches: ["*://*/*"], excludeMatches: ["https://*.podio.com/*", "https://podio.com/*"],
    js: ["content.js"], css: ["content.css"], runAt: "document_idle" }]).catch((e) => console.warn("click-to-call:", e));
  if (!has && cur.length) await chrome.scripting.unregisterContentScripts({ ids: ["everywhere"] }).catch(() => {});
}

chrome.runtime.onInstalled.addListener(async (d) => {
  chrome.alarms.create("keep-phone", { periodInMinutes: 1 });
  await ensurePhone(); syncEverywhere();
  if (d.reason === "install") chrome.tabs.create({ url: chrome.runtime.getURL("setup.html") });
});
chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create("keep-phone", { periodInMinutes: 1 });
  ensurePhone(); syncEverywhere();
});
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "keep-phone") ensurePhone(); });

function badge(state) {
  const call = state.call && state.call.status;
  const u = state.unread || {}, n = (u.sms || 0) + (u.voicemail || 0) + (u.missed || 0);
  const [text, color] = call === "ringing" ? ["RING", "#c0392b"] : call ? ["CALL", "#16794f"]
    : state.down || !state.online ? ["OFF", "#c0392b"] : !state.signedIn ? ["!", "#b9770e"] : !state.registered ? ["off", "#7f8c8d"]
    : n ? [n > 99 ? "99+" : String(n), "#2f6fed"] : !state.available ? ["away", "#7f8c8d"] : ["", "#16794f"];
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

// The call window sits at the top left and the pass-off notes right beside it, so one never covers the other.
const CALL_AT = { left: 60, top: 60, width: 400, height: 700 }, NOTES_AT = { left: 60 + 400 + 16, top: 60, width: 460, height: 760 };
async function openWindow(url, width, height, at) {
  const where = at ? { left: at.left, top: at.top } : {};
  let w;
  try { w = await chrome.windows.create({ url, type: "popup", width, height, focused: true, ...where }); }
  catch (e) { w = await chrome.windows.create({ url, type: "popup", width, height, focused: true }); }      // a position off this screen: let Chrome place it
  // When Chrome itself is full screen or maximised (seen on Hassan's Mac), the new window comes up the
  // same way: the whole screen, with the page cut off at the left. Put it back to a normal small window.
  if (w && (w.state && w.state !== "normal" || (w.width || width) > width + 80 || (w.height || height) > height + 80)) {
    try {
      await chrome.windows.update(w.id, { state: "normal" });
      await chrome.windows.update(w.id, { width, height, ...where });
    } catch (e) { /* it stays as Chrome made it */ }
  }
  return w;
}
async function callWindows() {                              // every open call window, whoever opened it
  const found = await chrome.runtime.getContexts({ contextTypes: ["TAB"], documentUrls: [chrome.runtime.getURL("call.html")] }).catch(() => []);
  const ids = [...new Set(found.map((c) => c.windowId).filter((id) => id !== undefined && id >= 0))];
  const { callWindowId } = await chrome.storage.session.get({ callWindowId: null });
  if (callWindowId !== null && !ids.includes(callWindowId)) {
    try { await chrome.windows.get(callWindowId); ids.unshift(callWindowId); } catch (e) { await chrome.storage.session.remove("callWindowId"); }
  }
  return ids;
}
function openCallWindow(focus = true) {
  if (!opening) opening = (async () => {
    const [keep, ...extra] = await callWindows();
    for (const id of extra) chrome.windows.remove(id).catch(() => {});   // never more than one
    if (keep !== undefined) {
      if (focus) await chrome.windows.update(keep, { focused: true, drawAttention: true }).catch(() => {});
      return;
    }
    await chrome.storage.session.set({ callWindowId: (await openWindow("call.html", CALL_AT.width, CALL_AT.height, CALL_AT)).id });
  })().catch(() => {}).finally(() => { opening = null; });
  return opening;
}

// The pass-off note page. One window per pass-off: asking again brings the open one forward.
async function openPassoff(id) {
  if (!id) return;
  const url = chrome.runtime.getURL("passoff.html?id=" + encodeURIComponent(id));
  const open = await chrome.runtime.getContexts({ contextTypes: ["TAB"], documentUrls: [url] }).catch(() => []);
  const win = open.map((c) => c.windowId).find((w) => w !== undefined && w >= 0);
  if (win !== undefined) { try { await chrome.windows.update(win, { focused: true }); return; } catch (e) { /* it was closed: open a new one */ } }
  await openWindow("passoff.html?id=" + encodeURIComponent(id), NOTES_AT.width, NOTES_AT.height, NOTES_AT);
}

function why(state) {
  return !state.online ? "No internet connection." : !state.signedIn ? "You're signed out of the CRM." : !state.micOk ? "The microphone isn't allowed."
    : !state.serverOk ? "The CRM can't be reached." : "The phone line is disconnected. Reconnecting…";
}
const note = (id, title, message, extra = {}) => chrome.notifications.create(id, { type: "basic", iconUrl: "icons/icon_128.png", title, message, ...extra });

async function onPhoneState(state) {
  badge(state);
  const c = state.call;
  // what the call bar inside web pages shows (pages can't hear the phone page directly)
  chrome.storage.local.set({ ui: c ? { status: c.status, who: c.name || c.number || "Caller", since: c.since, muted: !!c.muted, held: !!c.held } : null });
  const down = !!state.down && !!state.available;          // only nag someone who means to be taking calls
  if (down && !wasDown) note("down", "CRM Phone is offline", why(state) + " Calls won't ring until this is fixed.", { priority: 2, requireInteraction: true });
  if (!down && wasDown) { chrome.notifications.clear("down"); if (state.available) note("up", "CRM Phone is back online", "Calls can ring you again."); }
  wasDown = down;
  const u = state.unread;
  if (u && lastUnread && !c) {
    if (u.sms > lastUnread.sms) note("sms", "New text message", "Open CRM Phone to read and reply.");
    if (u.voicemail > lastUnread.voicemail) note("vm", "New voicemail", "Open CRM Phone to listen.");
    else if (u.missed > lastUnread.missed) note("missed", "Missed call", "Open CRM Phone to call back.");
  }
  if (u && state.signedIn) lastUnread = { ...u };
  // A pass-off that rings my phone has no call in this extension, so its notes are opened here.
  // (One that rings this extension shows its notes in the call window.) Once per pass-off.
  const p = state.passoff;
  if (p && p.id) {
    const { seenPassoff } = await chrome.storage.session.get({ seenPassoff: "" });
    if (p.id !== seenPassoff) {
      await chrome.storage.session.set({ seenPassoff: p.id });
      await chrome.storage.local.set({ lastPassoff: p.id });
      if (p.viaPhone && p.state !== "not_connected" && !(c && c.cardId === p.id)) {
        note("passoff", `Pass-off: ${p.seller || "a seller"}`, (p.address ? p.address + ". " : "") + "It is ringing your phone. The notes are open.", { priority: 2 });
        openPassoff(p.id).catch(() => {});
      }
    }
  }
  const status = c ? c.status : null;
  const { lastStatus } = await chrome.storage.session.get({ lastStatus: null });
  if (status === lastStatus) return;
  await chrome.storage.session.set({ lastStatus: status });
  if (status === "ringing") {
    const card = c.card;
    note("call", card && card.seller ? `Pass-off: ${card.seller}` : `Incoming call${c.name ? ": " + c.name : ""}`, card && card.address ? card.address : (c.number || ""),
      { priority: 2, requireInteraction: true, buttons: [{ title: "Answer" }, { title: "Decline" }] });
    openCallWindow();
  } else {
    chrome.notifications.clear("call");
    if (status === "active" || status === "dialing") openCallWindow();
  }
}

chrome.notifications.onButtonClicked.addListener((id, i) => {
  if (id !== "call") return;
  chrome.runtime.sendMessage({ dst: "phone", type: i === 0 ? "answer" : "decline" }).catch(() => {});
  if (i === 0) openCallWindow();
});
chrome.notifications.onClicked.addListener((id) => {
  if (id === "call") openCallWindow();
  if (id === "passoff") chrome.storage.local.get({ lastPassoff: "" }).then((v) => openPassoff(v.lastPassoff));
  if (id === "sms") openWindow("popup.html?win=1#inbox", 400, 640);
  if (id === "vm" || id === "missed") openWindow("popup.html?win=1#recent", 400, 640);
  chrome.notifications.clear(id);
});

const PREF_KEYS = ["callerId", "mic", "speaker", "ringer"];
async function handle(m) {
  switch (m.type) {
    case "boot": return settings();
    case "ensurePhone": await ensurePhone(); return { ok: true };
    case "openPassoff": await openPassoff(m.id); return { ok: true };
    case "setAvailable": await chrome.storage.local.set({ available: !!m.available });
      chrome.runtime.sendMessage({ dst: "phone", type: "setAvailable", available: !!m.available }).catch(() => {}); return { ok: true };
    case "set": {                                           // one setting from the Settings tab
      await chrome.storage.local.set({ [m.key]: m.value });
      if (PREF_KEYS.includes(m.key)) chrome.runtime.sendMessage({ dst: "phone", type: "setPrefs", prefs: { [m.key]: m.value } }).catch(() => {});
      if (m.key === "everywhere") await syncEverywhere();
      return { ok: true };
    }
    case "setBase": await chrome.storage.local.set({ base: m.base || DEFAULT_BASE });
      if (await chrome.offscreen.hasDocument()) await chrome.offscreen.closeDocument();
      await ensurePhone(); return { ok: true };
    case "dialRequest": {                                    // from a web page's click-to-call, or the popup
      const out = await toPhone({ type: "dial", to: m.to, name: m.name || "", leadId: m.leadId || undefined, address: m.address || "", callerId: m.callerId || undefined });
      if (out && out.ok) openCallWindow();
      return out;
    }
    case "textRequest": await openWindow("popup.html?win=1&to=" + encodeURIComponent(m.to || "") + "#inbox", 400, 640); return { ok: true };
    case "openCall": await openCallWindow(); return { ok: true };
    default: return null;
  }
}

chrome.runtime.onMessage.addListener((m, _sender, reply) => {
  if (!m || m.dst === "phone") return false;          // the phone page answers those
  if (m.src === "phone" && m.type === "state") { onPhoneState(m.state); return false; }
  if (m.dst !== "sw") return false;
  handle(m).then(reply, (e) => reply({ ok: false, error: String((e && e.message) || e) }));
  return true;
});

ensurePhone();
