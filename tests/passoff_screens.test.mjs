// The pass-off note page, rendered: the panel inside the CRM, the extension's own note window, the
// extension's call window, and the background worker that opens the note window.
//
// These load the real files into a simulated browser (jsdom) and look at what is on the screen.
// Run:  JSDOM_DIR=<folder with node_modules/jsdom> node --test tests/passoff_screens.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (p) => readFileSync(path.join(ROOT, p), "utf8");
let JSDOM;
try { JSDOM = createRequire(path.join(process.env.JSDOM_DIR || ROOT, "x.js"))("jsdom").JSDOM; } catch (e) { JSDOM = null; }
const skip = JSDOM ? false : "jsdom is not installed (set JSDOM_DIR)";
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));

const REC = () => ({
  id: "abc123def456", at: Date.now() / 1000 - 30, state: "joined", agent: "", to_phone: "…5089", hbs: "Ali", mine: true,
  card: { call: "abc123def456", seller: "Hassan", address: "412 Maple Street, Tampa, Florida", phone: "+17275550159", sale_date: "January 20th", agent: "Jake",
    answers: { decision_maker: "owner", on_title: "just me", condition_1_10: "7", total_owed: "148000", months_behind: "5", bankruptcy: "never", email: "", something_new: "a value" },
    decision: { band: "pass", note: "Deal check: PASS - owed + repairs + costs = 60% of sell price" } },
  steps: [{ at: 1, kind: "transfer_dialing", text: "Ringing the specialist", bad: false }, { at: 2, kind: "transfer_joined", text: "The seller joined the specialist", bad: false },
    { at: 3, kind: "transfer_intro_failed", text: "The introduction could not be played", bad: true, error: "Twilio said 401" }],
  notes: [{ at: 4, by: "Ali Hamza", text: "Wants to close before the sale date." }],
});

// A CRM that answers from a table of routes; every request is recorded.
function fakeCrm(routes) {
  const calls = [];
  const fetch = async (url, opts = {}) => {
    const u = String(url).replace(/^https?:\/\/[^/]+/, "");
    calls.push({ url: u, method: opts.method || "GET", body: opts.body ? JSON.parse(opts.body) : undefined });
    const key = Object.keys(routes).find((k) => (opts.method || "GET") + " " + u === k) || Object.keys(routes).find((k) => k === u);
    let out = key ? routes[key] : { status: 404, body: { detail: "not found" } };
    if (typeof out === "function") out = out(opts.body ? JSON.parse(opts.body) : undefined);
    if (out === "network") throw new TypeError("Failed to fetch");
    const status = out.status || 200;
    return { ok: status < 400, status, json: async () => out.body };
  };
  return { fetch, calls };
}

// ------------------------------------------------------------------ the panel inside the CRM
async function portal(routes, { page = false, search = "" } = {}) {
  const dom = new JSDOM(`<!doctype html><html><body><div id="root"></div></body></html>`, { url: "https://crm.test/" + search, runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window;
  const crm = fakeCrm(routes);
  w.fetch = crm.fetch;
  w.confirm = () => true;
  if (page) w.PASSOFF_PAGE = true;
  w.eval(read("app/voice_agent/passoff_widget.js"));
  await tick(20);
  const root = w.__passoffWidget.root;
  return { w, root, crm, panel: root.querySelector(".panel"), tab: root.querySelector(".tab"), text: () => root.querySelector(".panel").textContent, close: () => dom.window.close() };
}

test("CRM: a pass-off passed to me opens the note panel with everything on it", { skip }, async () => {
  const rec = REC();
  const p = await portal({ "/api/voice-agent/passoffs/current": { body: { passoff: rec } }, "/api/voice-agent/passoffs/abc123def456": { body: rec },
    "/api/voice-agent/passoffs": { body: { passoffs: [rec] } } });
  assert.equal(p.panel.hidden, false, "the panel opened by itself");
  const t = p.text();
  for (const piece of ["Pass-off from Jake", "Rang the phone ending 5089", "Hassan", "412 Maple Street, Tampa, Florida", "(727) 555-0159", "On with the specialist",
    "Qualifies", "60%", "Normal deal: under 90%", "How this was worked out", "Deal check: PASS", "Sale date (our record)", "January 20th", "The people", "Decision maker", "owner",
    "The house", "Condition", "7 out of 10", "The money", "Total owed", "$148,000", "Also noted", "Something new", "a value",
    "The transfer", "Ringing the specialist", "The introduction could not be played (Twilio said 401)", "Wants to close before the sale date.", "Ali Hamza", "Recent pass-offs", "passed to you"]) {
    assert.ok(t.includes(piece), "missing on the page: " + piece);
  }
  assert.equal(p.root.querySelectorAll(".tile").length, 4, "the four numbers at a glance");
  assert.equal(p.root.querySelector(".meter i").style.width, "48%", "60% drawn on a bar that runs to 125%");
  assert.ok(p.root.querySelector(".verdict.pass") && p.root.querySelector(".chip.ok"));
  assert.ok(!t.includes("Email"), "an empty answer is not listed");
  assert.equal(p.root.querySelectorAll("ol li.bad").length, 1, "the failed step is marked");
  assert.equal(p.panel.getAttribute("role"), "dialog");
  p.close();
});

test("CRM: nothing shows when there is no pass-off, when signed out, or on an older server", { skip }, async () => {
  for (const cur of [{ body: { passoff: null } }, { status: 401, body: { detail: "sign in" } }, { status: 404, body: {} }, "network"]) {
    const p = await portal({ "/api/voice-agent/passoffs/current": cur });
    assert.equal(p.panel.hidden, true); assert.equal(p.tab.hidden, true);
    assert.equal(p.w.document.querySelectorAll("#passoff-widget").length, 1);
    p.close();
  }
});

test("CRM: what the server sends is shown as text, never run as HTML", { skip }, async () => {
  const rec = REC();
  rec.card.seller = '<img src=x onerror="window.hacked=1">';
  rec.card.answers.on_title = "<script>window.hacked=2</script>";
  rec.notes[0].text = "<b>bold</b>";
  const p = await portal({ "/api/voice-agent/passoffs/current": { body: { passoff: rec } }, "/api/voice-agent/passoffs/abc123def456": { body: rec }, "/api/voice-agent/passoffs": { body: { passoffs: [] } } });
  assert.equal(p.root.querySelectorAll("img, script, .note b, .who *, dd *").length, 0);
  assert.ok(p.text().includes('<img src=x onerror="window.hacked=1">') && p.text().includes("<b>bold</b>"));
  assert.equal(p.w.hacked, undefined);
  p.close();
});

test("CRM: a note is saved, and a failed save keeps what was typed and says so", { skip }, async () => {
  const rec = REC();
  let fail = false;
  const p = await portal({ "/api/voice-agent/passoffs/current": { body: { passoff: rec } }, "/api/voice-agent/passoffs/abc123def456": { body: rec }, "/api/voice-agent/passoffs": { body: { passoffs: [rec] } },
    "POST /api/voice-agent/passoffs/abc123def456/note": (b) => fail ? { status: 503, body: { detail: "The note could not be saved. Try again." } }
      : { body: { ok: true, notes: [...rec.notes, { at: 5, by: "Ali Hamza", text: b.text }] } } });
  const type = (v) => { const ta = p.root.querySelector("textarea"); ta.value = v; ta.dispatchEvent(new p.w.Event("input")); };
  const save = () => [...p.root.querySelectorAll("button")].find((b) => b.textContent === "Save note").click();
  save(); await tick(5);
  assert.ok(p.text().includes("The note is empty."));
  assert.equal(p.crm.calls.filter((c) => c.method === "POST").length, 0, "an empty note is not sent");
  type("  Call back after 5pm.  "); save(); await tick(10);
  assert.deepEqual(p.crm.calls.find((c) => c.method === "POST").body, { text: "Call back after 5pm." });
  assert.ok(p.text().includes("Saved.") && p.text().includes("Call back after 5pm."));
  assert.equal(p.root.querySelector("textarea").value, "", "the box is cleared after a save");
  fail = true; type("second note"); save(); await tick(10);
  assert.ok(p.text().includes("The note could not be saved. Try again."));
  assert.equal(p.root.querySelector("textarea").value, "second note", "what was typed is still there");
  p.close();
});

test("CRM: the page refreshing itself does not wipe a note being typed", { skip }, async () => {
  const rec = REC();
  const p = await portal({ "/api/voice-agent/passoffs/current": { body: { passoff: rec } }, "/api/voice-agent/passoffs/abc123def456": { body: rec }, "/api/voice-agent/passoffs": { body: { passoffs: [rec] } } });
  const ta = p.root.querySelector("textarea"); ta.value = "half a sent"; ta.dispatchEvent(new p.w.Event("input"));
  rec.steps.push({ at: 9, kind: "transfer_intro_played", text: "Jake introduced them to each other and left the call", bad: false });
  p.w.__passoffWidget.open("abc123def456"); await tick(20);                  // the same thing the 3 s refresh does
  assert.ok(p.text().includes("Jake introduced them to each other and left the call"), "the new step arrived");
  assert.equal(p.root.querySelector("textarea").value, "half a sent");
  p.close();
});

test("CRM: closing hides the panel and leaves a tab to reopen it; a later pass-off opens again", { skip }, async () => {
  const rec = REC(); rec.state = "ringing";
  const routes = { "/api/voice-agent/passoffs/current": { body: { passoff: rec } }, "/api/voice-agent/passoffs/abc123def456": { body: rec }, "/api/voice-agent/passoffs": { body: { passoffs: [rec] } } };
  const p = await portal(routes);
  [...p.root.querySelectorAll("button")].find((b) => b.textContent === "Close").click();
  assert.equal(p.panel.hidden, true); assert.equal(p.tab.hidden, false);
  assert.equal(p.tab.textContent, "Pass-off: Hassan"); assert.ok(p.tab.className.includes("new"), "still ringing: the tab stands out");
  p.tab.click(); await tick(10);
  assert.equal(p.panel.hidden, false);
  p.close();
});

test("CRM: the full page lists the recent pass-offs and opens the newest", { skip }, async () => {
  const a = REC(), b = REC(); b.id = "zzz999zzz999"; b.card.seller = "Linda"; b.mine = false;
  const p = await portal({ "/api/voice-agent/passoffs": { body: { passoffs: [a, b] } }, "/api/voice-agent/passoffs/abc123def456": { body: a }, "/api/voice-agent/passoffs/zzz999zzz999": { body: b } }, { page: true });
  assert.equal(p.panel.hidden, false); assert.equal(p.panel.getAttribute("role"), "main");
  assert.equal(p.root.querySelectorAll(".list button").length, 2);
  assert.ok(p.text().includes("Hassan") && p.text().includes("Linda"));
  assert.equal([...p.root.querySelectorAll("button")].some((x) => x.textContent === "Close"), false, "a page has no Close button");
  p.root.querySelectorAll(".list button")[1].click(); await tick(10);
  assert.equal(p.root.querySelector(".who").textContent, "Linda");
  const empty = await portal({ "/api/voice-agent/passoffs": { body: { passoffs: [] } } }, { page: true });
  assert.ok(empty.text().includes("No pass-offs yet."));
  p.close(); empty.close();
});

test("CRM: a thin deal, a dead deal and a deal check without numbers each read correctly", { skip }, async () => {
  const shapes = [[{ band: "borderline", note: "Deal check: BORDERLINE - owed + repairs + costs = 114% of sell price (high confidence)" }, ["Thin deal", "114%"], "91.2%"],
    [{ band: "stop", note: "Deal check: STOP - owed + repairs + costs = 180% of sell price" }, ["No room", "180%"], "100%"],
    [{ band: "pass", note: "" }, ["Qualifies", "The numbers leave room for a deal."], null]];
  for (const [decision, texts, width] of shapes) {
    const rec = REC(); rec.card.decision = decision; rec.state = "ringing"; rec.steps = rec.steps.slice(0, 2);
    const p = await portal({ "/api/voice-agent/passoffs/current": { body: { passoff: rec } }, "/api/voice-agent/passoffs/abc123def456": { body: rec }, "/api/voice-agent/passoffs": { body: { passoffs: [] } } });
    for (const x of texts) assert.ok(p.text().includes(x), "missing: " + x);
    assert.ok(p.root.querySelector(".verdict." + decision.band));
    assert.equal(p.root.querySelector(".meter i") ? p.root.querySelector(".meter i").style.width : null, width);
    assert.equal(p.root.querySelectorAll("details").length, decision.note ? 1 : 0);
    assert.ok(p.root.querySelector(".chip.wait") && p.root.querySelector("ol li.now"), "still ringing: the last step is marked as the current one");
    p.close();
  }
  const bare = REC(); bare.card = { seller: "", answers: {}, decision: null }; bare.steps = []; bare.notes = [];
  const p = await portal({ "/api/voice-agent/passoffs/current": { body: { passoff: bare } }, "/api/voice-agent/passoffs/abc123def456": { body: bare }, "/api/voice-agent/passoffs": { body: { passoffs: [] } } });
  assert.ok(p.text().includes("Seller") && p.text().includes("No notes yet."));
  assert.equal(p.root.querySelectorAll(".verdict, .tile, ol").length, 0, "nothing is drawn for what was not collected");
  p.close();
});

// ------------------------------------------------------------------ the extension's screens
function extChrome(onMessage) {
  const heard = [], tabs = [];
  return { heard, tabs_: tabs, runtime: { sendMessage: async (m) => onMessage(m), onMessage: { addListener(f) { heard.push(f); } }, getURL: (p) => "chrome-extension://x/" + p, getManifest: () => ({ version: "9.9.9" }) },
    tabs: { create: async (o) => { tabs.push(o.url); } }, storage: { local: { get: async (d) => d, set: async () => {} } } };
}
async function extPage(html, scripts, { search = "", routes = {}, onMessage = () => null } = {}) {
  const dom = new JSDOM(read(html).replace(/<script[^>]*><\/script>/g, "").replace(/<link[^>]*>/g, ""), { url: "chrome-extension://x/" + html.split("/").pop() + search, runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window, crm = fakeCrm(routes), sent = [];
  w.fetch = crm.fetch; w.confirm = () => true; w.close = () => { w.closed_ = true; };
  w.chrome = extChrome((m) => { sent.push(m); return onMessage(m); });
  w.eval(scripts.map(read).join("\n;\n"));
  await tick(20);
  const push = async (state) => { for (const f of w.chrome.heard) f({ src: "phone", type: "state", state }); await tick(10); };
  return { w, crm, sent, push, tabs: w.chrome.tabs_, text: () => w.document.body.textContent, $: (id) => w.document.getElementById(id), close: () => dom.window.close() };
}
const boot = (m) => (m.dst === "sw" && m.type === "boot" ? { base: "https://crm.test", dark: false } : null);

test("extension: the note window is the same page as the CRM's, byte for byte", { skip: false }, () => {
  assert.equal(read("extension/passoff_widget.js"), read("app/voice_agent/passoff_widget.js"), "copy app/voice_agent/passoff_widget.js to extension/passoff_widget.js");
});

// The extension's note window, as Chrome loads it: lib.js, then passoff.js, which loads the shared page.
async function noteWindow(search, routes, { dark = false } = {}) {
  const dom = new JSDOM(read("extension/passoff.html").replace(/<script[^>]*><\/script>/g, ""), { url: "chrome-extension://x/passoff.html" + search, runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window, crm = fakeCrm(routes);
  w.fetch = crm.fetch; w.confirm = () => true; w.close = () => { w.closed_ = true; };
  w.chrome = extChrome((m) => (m.dst === "sw" && m.type === "boot" ? { base: "https://crm.test", dark } : null));
  w.chrome.windows = { getCurrent: async () => ({ id: 77 }), remove: async (id) => { w.removed_ = id; } };
  const real = w.document.body.appendChild.bind(w.document.body);
  w.document.body.appendChild = (n) => { if (n.tagName === "SCRIPT") { w.loaded_ = n.getAttribute("src"); w.eval(read("extension/" + n.getAttribute("src"))); return n; } return real(n); };
  w.eval(read("extension/lib.js") + "\n;\n" + read("extension/passoff.js"));
  await tick(30);
  const root = w.__passoffWidget.root;
  return { w, crm, root, text: () => root.querySelector(".panel").textContent, close: () => dom.window.close() };
}

test("extension: the note window shows the pass-off, saves a note, and closes its window", { skip }, async () => {
  const rec = REC();
  const p = await noteWindow("?id=abc123def456", { "https://crm.test/api/voice-agent/passoffs/abc123def456": { body: rec }, "/api/voice-agent/passoffs/abc123def456": { body: rec },
    "POST /api/voice-agent/passoffs/abc123def456/note": (b) => ({ body: { ok: true, notes: [{ at: 5, by: "Ali", text: b.text }] } }) });
  assert.equal(p.w.loaded_, "passoff_widget.js");
  const t = p.text();
  for (const piece of ["Pass-off from Jake", "Rang the phone ending 5089", "Hassan", "On with the specialist", "Qualifies", "Decision maker", "7 out of 10", "$148,000",
    "Ringing the specialist", "The introduction could not be played (Twilio said 401)", "Wants to close before the sale date."]) {
    assert.ok(t.includes(piece), "missing in the note window: " + piece);
  }
  assert.ok(!t.includes("Recent pass-offs"), "one pass-off only");
  assert.equal(p.crm.calls.some((c) => c.url.endsWith("/current") || c.url.endsWith("/passoffs")), false, "it asks only for its own pass-off");
  assert.equal(p.root.querySelector(".panel").className.includes("dark"), false);
  const ta = p.root.querySelector("textarea"); ta.value = "From the extension"; ta.dispatchEvent(new p.w.Event("input"));
  [...p.root.querySelectorAll("button")].find((b) => b.textContent === "Save note").click(); await tick(10);
  assert.deepEqual(p.crm.calls.find((c) => c.method === "POST").body, { text: "From the extension" });
  assert.ok(p.text().includes("Saved.") && p.text().includes("From the extension"));
  [...p.root.querySelectorAll("button")].find((b) => b.textContent === "Close").click(); await tick(10);
  assert.equal(p.w.removed_, 77, "Close removes the window by its id: window.close() is ignored by Chrome here");
  p.close();
});

test("extension: the note window says so when the pass-off is gone, keeps a note that failed to save, and follows the dark setting", { skip }, async () => {
  const gone = await noteWindow("?id=nosuch", {});
  assert.ok(gone.text().includes("This pass-off is no longer available."));
  const none = await noteWindow("", {});
  assert.ok(none.text().includes("This pass-off is no longer available."));
  const rec = REC();
  const fail = await noteWindow("?id=abc123def456", { "/api/voice-agent/passoffs/abc123def456": { body: rec },
    "POST /api/voice-agent/passoffs/abc123def456/note": { status: 503, body: { detail: "The note could not be saved. Try again." } } }, { dark: true });
  assert.ok(fail.root.querySelector(".panel").className.includes("dark"));
  const ta = fail.root.querySelector("textarea"); ta.value = "keep me"; ta.dispatchEvent(new fail.w.Event("input"));
  [...fail.root.querySelectorAll("button")].find((b) => b.textContent === "Save note").click(); await tick(10);
  assert.ok(fail.text().includes("The note could not be saved. Try again."));
  assert.equal(fail.root.querySelector("textarea").value, "keep me");
  gone.close(); none.close(); fail.close();
});

test("extension: the call window still shows the card on a pass-off call, with a link to the transfer steps", { skip }, async () => {
  const rec = REC();
  const state = { call: { status: "ringing", kind: "passoff", number: "+17275550159", name: "", card: rec.card, cardId: rec.id, sid: "CA1", since: Date.now(), muted: false, held: false, members: [] } };
  const p = await extPage("extension/call.html", ["extension/lib.js", "extension/call.js"], { onMessage: (m) => boot(m) || (m.dst === "phone" && m.type === "getState" ? state : { ok: true }) });
  const t = p.text();
  for (const piece of ["Pass-off from Jake", "Hassan", "Qualifies", "Owner / decision maker", "Condition (1-10)", "Sale date (our record)", "January 20th", "Something new", "Answer", "Decline"]) {
    assert.ok(t.includes(piece), "missing in the call window: " + piece);
  }
  const link = [...p.w.document.querySelectorAll("#links a")].find((a) => a.textContent === "Transfer steps and saved notes");
  assert.ok(link, "the link to the note page is there");
  link.click(); await tick(5);
  assert.equal(JSON.stringify(p.sent.find((m) => m.type === "openPassoff")), JSON.stringify({ dst: "sw", type: "openPassoff", id: "abc123def456" }));
  // an ordinary call has no such link
  const plain = await extPage("extension/call.html", ["extension/lib.js", "extension/call.js"],
    { onMessage: (m) => boot(m) || (m.dst === "phone" && m.type === "getState" ? { call: { ...state.call, kind: "inbound", card: null, cardId: "" } } : { ok: true }) });
  assert.equal(plain.w.document.querySelectorAll("#links a").length, 0);
  p.close(); plain.close();
});

// ------------------------------------------------------------------ the background worker
function worker() {
  const made = { windows: [], notes: [], focused: [], at: [], fixed: [], comesUp: null }, session = {}, local = {}, listeners = [];
  let openTabs = [];
  const store = (bag) => ({ get: async (d) => ({ ...(typeof d === "object" ? d : {}), ...bag }), set: async (v) => { Object.assign(bag, v); }, remove: async (k) => { delete bag[k]; } });
  const ev = () => ({ addListener() {} });
  const chrome = {
    runtime: { onInstalled: ev(), onStartup: ev(), onMessage: { addListener: (f) => listeners.push(f) }, sendMessage: async () => ({}), getURL: (p) => "chrome-extension://x/" + p,
      getContexts: async (q) => openTabs.filter((t) => (q.documentUrls || []).includes(t.documentUrl)) },
    storage: { session: store(session), local: store(local) }, alarms: { create() {}, onAlarm: ev() },
    offscreen: { hasDocument: async () => true, createDocument: async () => {} }, permissions: { contains: async () => false },
    scripting: { getRegisteredContentScripts: async () => [], registerContentScripts: async () => {}, unregisterContentScripts: async () => {} },
    action: { setBadgeText() {}, setBadgeBackgroundColor() {} }, tabs: { create() {} },
    notifications: { create: (id, o) => made.notes.push({ id, ...o }), clear() {}, onButtonClicked: ev(), onClicked: ev() },
    windows: { create: async (o) => { made.windows.push(o.url); made.at.push([o.left, o.top, o.width]); const id = made.windows.length; openTabs.push({ windowId: id, documentUrl: "chrome-extension://x/" + o.url }); return { id, ...(made.comesUp || {}) }; },
      update: async (id, o) => { if (o && (o.state || o.width)) made.fixed.push([id, o]); else made.focused.push(id); }, get: async () => ({}), onRemoved: ev() },
  };
  const ctx = vm.createContext({ chrome, console, setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {}, URL, Promise, self: {} });
  vm.runInContext(read("extension/sw.js"), ctx);
  const send = async (m) => { for (const f of listeners) f(m, {}, () => {}); await tick(15); };
  const phoneState = (extra) => send({ src: "phone", type: "state", state: { online: true, signedIn: true, registered: true, available: true, call: null, unread: { sms: 0, voicemail: 0, missed: 0 }, ...extra } });
  return { made, send, phoneState, closeAll: () => { openTabs = []; } };
}
const PO = (extra = {}) => ({ id: "abc123def456", seller: "Hassan", address: "412 Maple Street", state: "ringing", viaPhone: true, ...extra });

test("worker: a pass-off that rings my phone opens the note window once, with a notification", { skip: false }, async () => {
  const w = worker();
  await w.phoneState({ passoff: PO() });
  assert.deepEqual(w.made.windows, ["passoff.html?id=abc123def456"]);
  assert.equal(w.made.notes.length, 1); assert.equal(w.made.notes[0].title, "Pass-off: Hassan");
  await w.phoneState({ passoff: PO({ state: "briefing" }) });
  await w.phoneState({ passoff: PO({ state: "joined" }) });
  assert.equal(w.made.windows.length, 1, "the same pass-off does not open a second window");
  assert.equal(w.made.notes.length, 1, "nor a second notification");
  assert.equal(w.made.focused.length, 0, "nor pull the window in front of what the person is doing");
  await w.phoneState({ passoff: PO({ id: "second000000", seller: "Linda" }) });
  assert.deepEqual(w.made.windows, ["passoff.html?id=abc123def456", "passoff.html?id=second000000"]);
});

test("worker: a pass-off that rings this extension is left to the call window, and a failed one opens nothing", { skip: false }, async () => {
  const w = worker();
  await w.phoneState({ passoff: PO({ viaPhone: false }) });
  assert.equal(w.made.windows.filter((u) => u.startsWith("passoff.html")).length, 0);
  const x = worker();
  await x.phoneState({ passoff: PO({ state: "not_connected" }) });
  assert.equal(x.made.windows.length, 0); assert.equal(x.made.notes.length, 0);
  const none = worker();
  await none.phoneState({ passoff: null });
  await none.phoneState({});                                  // an older phone page that sends no pass-off field at all
  assert.equal(none.made.windows.length, 0);
});

test("worker: asking for an open note window brings it forward instead of opening another", { skip: false }, async () => {
  const w = worker();
  await w.send({ dst: "sw", type: "openPassoff", id: "abc123def456" });
  await w.send({ dst: "sw", type: "openPassoff", id: "abc123def456" });
  assert.deepEqual(w.made.windows, ["passoff.html?id=abc123def456"]); assert.deepEqual(w.made.focused, [1]);
  w.closeAll();
  await w.send({ dst: "sw", type: "openPassoff", id: "abc123def456" });
  assert.equal(w.made.windows.length, 2, "after it was closed, a new one opens");
  await w.send({ dst: "sw", type: "openPassoff", id: "" });
  assert.equal(w.made.windows.length, 2);
});

test("worker: the call window and the note window open side by side, never one on the other", { skip: false }, async () => {
  const w = worker();
  await w.send({ dst: "sw", type: "openCall" });
  await w.send({ dst: "sw", type: "openPassoff", id: "abc123def456" });
  assert.deepEqual(w.made.windows, ["call.html", "passoff.html?id=abc123def456"]);
  const [call, notes] = w.made.at;
  assert.ok(call[0] + call[2] <= notes[0], `the notes (left ${notes[0]}) start after the call window ends (${call[0] + call[2]})`);
  assert.equal(call[1], notes[1], "level with each other");
});

test("CRM: a closed panel is really not drawn (the hidden rule beats the panel's own display)", { skip: false }, () => {
  const css = read("app/voice_agent/passoff_widget.js");
  assert.ok(css.includes('"[hidden]{display:none !important}"'), "without this rule Close does nothing and an empty panel covers the CRM for everyone");
});

test("worker: a window Chrome opens full screen is put back to a normal small window", { skip: false }, async () => {
  const w = worker();
  await w.send({ dst: "sw", type: "openPassoff", id: "abc123def456" });
  assert.deepEqual(w.made.fixed, [], "a window that came up normally is left alone");
  const full = worker();
  full.made.comesUp = { state: "fullscreen", width: 2192, height: 1410 };      // Hassan's Mac, call 45
  await full.send({ dst: "sw", type: "openCall" });
  assert.deepEqual(JSON.parse(JSON.stringify(full.made.fixed)), [[1, { state: "normal" }], [1, { width: 400, height: 700, left: 60, top: 60 }]]);
});

// ------------------------------------------------------------------ the extension's problem reports
function reporter({ failSend = false } = {}) {
  const store = { base: "https://crm.test" }, sent = [], listeners = {};
  const ctx = vm.createContext({ console, Date, Map, JSON, URL, setTimeout,
    chrome: { runtime: { getManifest: () => ({ version: "0.2.7" }) },
      storage: { local: { get: async (d) => ({ ...d, ...Object.fromEntries(Object.keys(d).filter((k) => k in store).map((k) => [k, store[k]])) }), set: async (o) => Object.assign(store, o) } } },
    fetch: async (url, o) => { if (failSend) throw new Error("offline"); sent.push({ url, body: JSON.parse(o.body), credentials: o.credentials }); return { ok: true }; },
    location: { pathname: "/popup.html" }, addEventListener: (k, f) => { listeners[k] = f; } });
  ctx.self = ctx;
  vm.runInContext(read("extension/report.js"), ctx);
  return { ctx, store, sent, listeners };
}

test("extension: a problem is sent to the CRM once, with page and version, and without numbers or emails", { skip: false }, async () => {
  const r = reporter();
  assert.equal(await r.ctx.crmReport("call failed", new Error("31005 to +1 (727) 555-0199 for ali@example.com")), true);
  assert.equal(r.sent.length, 1);
  const { url, body, credentials } = r.sent[0];
  assert.equal(url, "https://crm.test/api/voice-agent/ext/log"); assert.equal(credentials, "include");
  assert.equal(body.page, "popup.html"); assert.equal(body.version, "0.2.7"); assert.equal(body.where, "call failed");
  assert.equal(body.message, "31005 to [number] for [email]");
  assert.ok(!JSON.stringify(body).includes("555-0199") && !JSON.stringify(body).includes("ali@example.com"));
  assert.equal(await r.ctx.crmReport("call failed", new Error("31005 to +1 (727) 555-0199 for ali@example.com")), false, "the same problem is not sent twice in a minute");
  assert.equal(r.sent.length, 1);
  assert.equal(r.store.problems.length, 1, "and it is kept for the Settings tab");
});

test("extension: uncaught errors are reported, a loop cannot flood the CRM, and a failed send never throws", { skip: false }, async () => {
  const r = reporter();
  r.listeners.error({ message: "x is not defined", filename: "chrome-extension://abc/popup.js", lineno: 12 });
  r.listeners.unhandledrejection({ reason: new Error("boom") });
  await tick(20);
  assert.deepEqual(r.sent.map((s) => s.body.where), ["uncaught error", "unhandled promise"]);
  assert.equal(r.sent[0].body.extra, "popup.js:12");
  for (let i = 0; i < 40; i++) await r.ctx.crmReport("loop", "problem " + i);
  assert.equal(r.sent.length, 20, "20 in ten minutes at most");
  const off = reporter({ failSend: true });
  assert.equal(await off.ctx.crmReport("call failed", "x"), false);
  assert.equal(off.store.problems.length, 1, "still kept on this computer when the CRM cannot be reached");
});

test("extension: every page and the background worker load the reporter first", { skip: false }, () => {
  for (const f of ["popup.html", "call.html", "passoff.html", "offscreen.html", "setup.html"]) {
    const scripts = [...read("extension/" + f).matchAll(/<script src="([^"]+)"/g)].map((m) => m[1]);
    assert.equal(scripts[0], "report.js", f + ": the reporter is the first script, so it also catches errors in the page's own code");
  }
  const sw = read("extension/sw.js");
  assert.ok(sw.includes('importScripts("report.js")') && sw.indexOf("importScripts") < sw.indexOf("const DEFAULT_BASE"));
});

// ------------------------------------------------------------------ 0.2.8: signed out, after the call, a note on a past call
const POPUP = ["extension/lib.js", "extension/popup.js"];
const phoneState = (extra = {}) => ({ signedIn: true, registered: true, micOk: true, online: true, serverOk: true, available: true, callerIds: {}, unread: {}, call: null, ...extra });
const popupMsg = (state) => (m) => boot(m) || (m.dst === "phone" && m.type === "getState" ? state : m.dst === "phone" && m.type === "devices" ? { mics: [], speakers: [], chosen: {} } : { ok: true });

test("popup: signed out shows one sign-in screen, not a dialer; signing in brings the dialer back", { skip }, async () => {
  const p = await extPage("extension/popup.html", POPUP, { onMessage: popupMsg(phoneState({ signedIn: false, registered: false })) });
  const box = p.$("signin");
  assert.equal(box.hidden, false);
  assert.ok(p.w.document.body.classList.contains("out"), "the tabs and the dialer are hidden by the signed-out class");
  for (const piece of ["Welcome back", "Sign in to the CRM", "CRM Phone v9.9.9"]) assert.ok(box.textContent.includes(piece), piece);
  [...box.querySelectorAll("button")].find((b) => b.textContent === "Sign in to the CRM").click(); await tick(5);
  assert.deepEqual(p.tabs, ["https://crm.test/auth/signin"]);
  [...box.querySelectorAll("button")].find((b) => b.textContent.startsWith("I've signed in")).click(); await tick(5);
  assert.ok(p.sent.some((m) => m.dst === "phone" && m.type === "refresh"), "check again asks the phone to look");
  await p.push(phoneState());
  assert.equal(box.hidden, true); assert.ok(!p.w.document.body.classList.contains("out"));
  assert.ok(p.$("dialTo"), "the dialer is drawn again");
  // offline is not signed out: no sign-in screen
  const off = await extPage("extension/popup.html", POPUP, { onMessage: popupMsg(phoneState({ signedIn: false, online: false })) });
  assert.equal(off.$("signin").hidden, true);
  // the style really hides the tabs when signed out, and really hides the sign-in box when signed in
  const css = read("extension/style.css");
  assert.ok(css.includes("body.popup.out .tabs") && css.includes(".signin[hidden] { display:none; }"));
  p.close(); off.close();
});

test("call window: after the call it asks how it went, saves the status on that call, and offers call again and text", { skip }, async () => {
  const live = { status: "active", kind: "outbound", number: "+17275550159", name: "Hassan", card: null, cardId: "", sid: "CA77", since: Date.now() - 65000, muted: false, held: false, members: [], lead: { id: 42 } };
  let reply = { ok: true };
  const p = await extPage("extension/call.html", ["extension/lib.js", "extension/call.js"], { onMessage: (m) => boot(m) || (m.dst === "phone" && m.type === "getState" ? { call: live } : m.type === "callStatus" ? reply : { ok: true }) });
  assert.equal(p.$("after").hidden, true, "nothing about 'how did it go' while the call is live");
  await p.push({ call: null });
  const box = p.$("after");
  assert.equal(box.hidden, false);
  assert.ok(box.textContent.includes("Talked for 01:0"), box.textContent);
  const chip = (t) => [...box.querySelectorAll(".chips button")].find((b) => b.textContent === t);
  chip("Left VM").click(); await tick(10);
  const sent = p.sent.find((m) => m.type === "callStatus");
  assert.equal(sent.status, "Left VM"); assert.equal(sent.call.sid, "CA77");
  assert.equal(chip("Left VM").getAttribute("aria-pressed"), "true"); assert.ok(box.textContent.includes("Saved: Left VM"));
  await p.push({ call: null });                                         // a later update must not wipe the pick
  assert.equal(chip("Left VM").getAttribute("aria-pressed"), "true");
  reply = { ok: false, error: "The CRM said 500" };
  chip("Callback").click(); await tick(10);
  assert.equal(chip("Callback").getAttribute("aria-pressed"), "false"); assert.ok(box.textContent.includes("The CRM said 500"), "a failed save says so and is not shown as saved");
  [...box.querySelectorAll("button")].find((b) => b.textContent === "Call again").click(); await tick(5);
  assert.equal(JSON.stringify(p.sent.find((m) => m.type === "dialRequest")), JSON.stringify({ dst: "sw", type: "dialRequest", to: "+17275550159", name: "Hassan", leadId: 42 }));
  [...box.querySelectorAll("button")].find((b) => b.textContent === "Text").click(); await tick(5);
  assert.ok(p.sent.some((m) => m.type === "textRequest" && m.to === "+17275550159"));
  // a new call hides it again
  await p.push({ call: { ...live, sid: "CA78", since: Date.now() } });
  assert.equal(box.hidden, true);
  p.close();
});

test("popup: a past call takes a note, saved on that call; a text row has no note button", { skip }, async () => {
  const rows = [{ type: "call", direction: "outbound", other_number: "+17275550159", sid: "CA9", at: new Date().toISOString(), disposition: "Left VM", notes: "" },
    { type: "call", direction: "inbound", other_number: "+17275550160", sid: "", at: new Date().toISOString() }];
  const p = await extPage("extension/popup.html", POPUP, { search: "#recent", onMessage: popupMsg(phoneState()),
    routes: { "GET /api/calls/history?limit=40": { body: { rows } }, "POST /api/calls/CA9/log": { body: { ok: true, saved: { notes: true } } } } });
  await tick(30);
  const notes = [...p.w.document.querySelectorAll("button")].filter((b) => b.textContent === "Note");
  assert.equal(notes.length, 1, "only the call with a log gets a Note button");
  assert.ok(p.text().includes("Left VM"), "the status picked after the call shows in the list");
  notes[0].click(); await tick(5);
  const ta = p.w.document.querySelector(".notebox textarea");
  [...p.w.document.querySelectorAll(".notebox button")].find((b) => b.textContent === "Save").click(); await tick(10);
  assert.ok(p.text().includes("The note is empty."));
  ta.value = "Call back after 5"; [...p.w.document.querySelectorAll(".notebox button")].find((b) => b.textContent === "Save").click(); await tick(30);
  const call = p.crm.calls.find((c) => c.url === "/api/calls/CA9/log");
  assert.ok(call && JSON.stringify(call.body) === JSON.stringify({ notes: "Call back after 5" }), JSON.stringify(p.crm.calls));
  assert.ok(p.text().includes("Note: Call back after 5"));
  p.close();
});

test("phone line: an expired pass is renewed at once and quietly; other line errors are still reported", { skip: false }, () => {
  const src = read("extension/offscreen.js");
  const i = src.indexOf('device.on("error"'), block = src.slice(i, src.indexOf('device.on("tokenWillExpire"'));
  assert.ok(/e\.code === 20104[^\n]*setTimeout\(connect, 0\)[^\n]*return;/.test(block), "20104 reconnects and returns before the report");
  assert.ok(block.indexOf("return;") < block.indexOf('crmReport("phone line"'));
});

// ------------------------------------------------------------------ 0.2.9: the phone line light after signing out and back in
function phonePage({ deviceState }) {
  const events = {}, calls = [], posted = [];
  let cfgStatus = 200;
  class Device { constructor() { this.state = deviceState.value; calls.push("new"); } on(k, f) { events[k] = f; } updateToken() { calls.push("updateToken"); }
    async register() { calls.push("register"); this.state = "registered"; events.registered(); } get audio() { return null; } }
  const ctx = vm.createContext({ console, Date, JSON, Math, URL, String, Promise, setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, navigator: { onLine: true, permissions: { query: async () => ({ state: "granted" }) } },
    Twilio: { Device }, chrome: { runtime: { sendMessage: async (m) => { posted.push(m); }, onMessage: { addListener() {} } }, storage: { local: { get: async (d) => d, set: async () => {} } } },
    fetch: async (url) => String(url).includes("/api/dialer/config") ? { ok: cfgStatus === 200, status: cfgStatus, json: async () => ({ identity: "agent_ali", twilio_token: "t", caller_ids: {} }) } : { ok: true, status: 200, json: async () => ({}) } });
  ctx.self = ctx; ctx.window = ctx; ctx.addEventListener = () => {};
  vm.runInContext(read("extension/offscreen.js") + "\n;globalThis.__t = { state, connect };", ctx);
  return { t: ctx.__t, calls, setCfg: (s) => { cfgStatus = s; } };
}

test("phone line: signing out of the CRM and back in turns the line light green again", { skip: false }, async () => {
  const deviceState = { value: "unregistered" };
  const p = phonePage({ deviceState });
  await tick(30); await p.t.connect(); await tick(10);
  assert.equal(p.t.state.registered, true, "first connection");
  p.setCfg(401); await p.t.connect(); await tick(10);
  assert.equal(p.t.state.signedIn, false); assert.equal(p.t.state.registered, false);
  p.setCfg(200); await p.t.connect(); await tick(10);
  assert.equal(p.t.state.signedIn, true);
  assert.equal(p.t.state.registered, true, "the line never dropped, so the light must come back without a new 'registered' event");
  assert.equal(p.calls.filter((c) => c === "register").length, 1, "and it does not register a second time");
});

// ------------------------------------------------------------------ Recent, Inbox, team problems, in-call buttons
const daysAgo = (n, h = 12) => { const d = new Date(); d.setDate(d.getDate() - n); d.setHours(h, 0, 0, 0); return d.toISOString(); };

test("popup: Recent groups calls, missed calls and voicemails under Today, Yesterday and the date", { skip }, async () => {
  const rows = [{ type: "call", direction: "outbound", other_number: "+17275550101", sid: "CA1", at: new Date().toISOString() },
    { type: "call", direction: "inbound", other_number: "+17275550102", sid: "CA2", at: new Date().toISOString() },
    { type: "call", direction: "inbound", other_number: "+17275550103", sid: "CA3", at: daysAgo(1) },
    { type: "call", direction: "inbound", other_number: "+17275550104", sid: "CA4", at: daysAgo(40) }];
  const p = await extPage("extension/popup.html", POPUP, { search: "#recent", onMessage: popupMsg(phoneState()),
    routes: { "GET /api/calls/history?limit=40": { body: { rows } },
      "/api/inbox/missed": { body: { missed: [{ id: 1, from_phone: "+17275550105", reason: "no_answer", created_at: daysAgo(1) }] } },
      "/api/inbox/voicemails?unread_only=false": { body: { voicemails: [{ id: 2, from_phone: "+17275550106", created_at: new Date().toISOString() }] } } } });
  await tick(30);
  const list = () => [...p.w.document.querySelectorAll("#view .list > li")].map((li) => (li.classList.contains("day") ? "# " + li.textContent : "row"));
  const got = list();
  assert.deepEqual(got.slice(0, 5), ["# Today", "row", "row", "# Yesterday", "row"], JSON.stringify(got));
  assert.equal(got.length, 7); assert.ok(/^# [A-Z][a-z]{2} \d+/.test(got[5]), "an older day shows its date: " + got[5]);
  const seg = (t) => [...p.w.document.querySelectorAll(".seg button")].find((b) => b.textContent.startsWith(t));
  seg("Missed").click(); await tick(30);
  assert.deepEqual(list(), ["# Yesterday", "row"]);
  seg("Voicemail").click(); await tick(30);
  assert.deepEqual(list(), ["# Today", "row"]);
  assert.ok(read("extension/style.css").includes(".list li.day"), "the day heading has a style");
  p.close();
});

test("popup: the Inbox filters by All, Unread, Needs reply and Leads, with counts, and works with the search box", { skip }, async () => {
  const at = new Date().toISOString();
  const threads = [{ phone: "+17275550111", last_body: "ok thanks", last_dir: "out", last_at: at, unread: 0, lead: { title: "Maple Street · x", podio_item_id: 5 } },
    { phone: "+17275550112", last_body: "call me", last_dir: "in", last_at: at, unread: 2, lead: null },
    { phone: "+17275550113", last_body: "what is the offer", last_dir: "in", last_at: at, unread: 0, lead: { title: "Oak Avenue · y", podio_item_id: 6 } }];
  const p = await extPage("extension/popup.html", POPUP, { search: "#inbox", onMessage: popupMsg(phoneState()), routes: { "/api/inbox/threads?limit=80": { body: { threads } } } });
  await tick(30);
  const seg = (t) => [...p.w.document.querySelectorAll(".seg button")].find((b) => b.textContent.startsWith(t));
  const names = () => [...p.w.document.querySelectorAll("#view .list > li .grow .t:first-child")].map((e) => e.textContent);
  assert.deepEqual([...p.w.document.querySelectorAll(".seg button")].map((b) => b.textContent), ["All", "Unread (1)", "Needs reply (2)", "Leads (2)"]);
  assert.equal(names().length, 3); assert.equal(seg("All").getAttribute("aria-pressed"), "true");
  seg("Unread").click(); await tick(5);
  assert.deepEqual(names(), ["(727) 555-0112"]); assert.equal(seg("Unread").getAttribute("aria-pressed"), "true");
  seg("Needs reply").click(); await tick(5);
  assert.deepEqual(names(), ["(727) 555-0112", "Oak Avenue"]);
  seg("Leads").click(); await tick(5);
  assert.deepEqual(names(), ["Maple Street", "Oak Avenue"]);
  const box = p.w.document.querySelector("#view input[type=search]");
  box.value = "oak"; box.dispatchEvent(new p.w.Event("input")); await tick(5);
  assert.deepEqual(names(), ["Oak Avenue"], "the search narrows inside the chosen filter");
  box.value = ""; box.dispatchEvent(new p.w.Event("input"));
  // a filter with nothing in it says so in plain words
  const none = await extPage("extension/popup.html", POPUP, { search: "#inbox", onMessage: popupMsg(phoneState()), routes: { "/api/inbox/threads?limit=80": { body: { threads: [threads[0]] } } } });
  await tick(30);
  [...none.w.document.querySelectorAll(".seg button")].find((b) => b.textContent.startsWith("Unread")).click(); await tick(5);
  assert.ok(none.text().includes("Nothing unread"));
  p.close(); none.close();
});

test("popup: an admin sees the team's problems in Settings and a count on the tab; everyone else sees nothing", { skip }, async () => {
  const now = Date.now() / 1000;
  const problems = [{ at: now - 60, who: "hassan@example.com", where: "phone line", message: "31005: connection error", page: "offscreen.html", version: "0.2.9", stack: "at a", extra: "" },
    { at: now - 120, who: "hassan@example.com", where: "phone line", message: "31005: connection error", page: "offscreen.html", version: "0.2.9", stack: "", extra: "" },
    { at: now - 3 * 86400, who: "ali@example.com", where: "uncaught error", message: "<b>x</b> is not a function", page: "popup.html", version: "0.2.1", stack: "", extra: "" }];
  const routes = { "/api/voice-agent/ext/problems": { body: { problems } }, "/api/voice-agent/ext/status": { body: { available: [], identity: "me" } } };
  const p = await extPage("extension/popup.html", POPUP, { onMessage: popupMsg(phoneState()), routes });
  await tick(40);
  assert.equal(p.$("nSettings").hidden, false, "new team problems light the Settings tab");
  assert.equal(p.$("nSettings").textContent, "3");
  [...p.w.document.querySelectorAll(".tabs button")].find((b) => b.dataset.tab === "settings").click(); await tick(60);
  const box = p.$("teamProblems");
  assert.equal(box.hidden, false);
  for (const piece of ["Team problems", "2 in the last 24 hours, 3 since the CRM last restarted", "hassan · v0.2.9 · phone line: 31005: connection error  ×2", "ali · v0.2.1 · uncaught error: <b>x</b> is not a function"])
    assert.ok(box.textContent.includes(piece), piece + " / " + box.textContent);
  assert.equal(box.querySelectorAll(".problem").length, 2, "the same problem from the same person is one row");
  assert.equal(box.querySelector("b x, .problem b b"), null, "a message is shown as text, never run as HTML");
  assert.equal(p.$("nSettings").hidden, true, "looking at the list clears the count");
  // not an admin: the CRM refuses, and nothing about the team is drawn
  const q = await extPage("extension/popup.html", POPUP, { search: "#settings", onMessage: popupMsg(phoneState()),
    routes: { "/api/voice-agent/ext/problems": { status: 403, body: { detail: "admins only" } }, "/api/voice-agent/ext/status": { body: { available: [], identity: "me" } } } });
  await tick(60);
  assert.equal(q.$("teamProblems").hidden, true); assert.ok(!q.text().includes("Team problems")); assert.equal(q.$("nSettings").hidden, true);
  p.close(); q.close();
});

const LIVE = (extra = {}) => ({ status: "active", kind: "outbound", number: "+17275550159", name: "Hassan", card: null, cardId: "", sid: "CA77", since: Date.now() - 5000, muted: false, held: false, members: [], lead: { id: 42 }, ...extra });
async function callWin(call, { routes = {}, replies = {} } = {}) {
  const p = await extPage("extension/call.html", ["extension/lib.js", "extension/call.js"], { routes,
    onMessage: (m) => boot(m) || (m.dst === "phone" && m.type === "getState" ? { call } : m.type in replies ? replies[m.type] : { ok: true }) });
  const btn = (t, root = p.w.document) => [...root.querySelectorAll("button")].find((b) => b.textContent === t);
  const last = (type) => p.sent.filter((m) => m.type === type).pop();
  return { ...p, btn, last };
}

test("call window: Mute, Hold, Keypad, DNC and Hang up each send the right command, and a refused one says why", { skip }, async () => {
  const p = await callWin(LIVE(), { replies: { hold: { ok: false, error: "Hold is not available on this call." } } });
  assert.deepEqual([...p.$("controls").children].map((b) => b.textContent), ["Mute", "Hold", "Keypad", "Transfer", "Add call", "DNC"]);
  p.btn("Mute").click(); await tick(5);
  assert.equal(JSON.stringify(p.last("mute")), JSON.stringify({ dst: "phone", type: "mute", on: true }));
  await p.push({ call: LIVE({ muted: true }) });
  assert.ok(p.btn("Unmute"), "a muted call offers Unmute"); assert.equal(p.btn("Unmute").getAttribute("aria-pressed"), "true");
  p.btn("Unmute").click(); await tick(5);
  assert.equal(p.last("mute").on, false);
  p.btn("Hold").click(); await tick(10);
  assert.equal(p.last("hold").on, true);
  assert.ok(p.$("notice").textContent.includes("Hold is not available on this call."), "a refused hold says why"); assert.equal(p.$("notice").hidden, false);
  await p.push({ call: LIVE({ held: true }) });
  assert.equal(p.$("kind").textContent, "On hold"); p.btn("Resume").click(); await tick(5);
  assert.equal(p.last("hold").on, false);
  await p.push({ call: LIVE() });
  p.btn("Keypad").click(); await tick(5);
  assert.equal(p.$("panel").hidden, false);
  for (const k of ["1", "#", "0"]) p.btn(k, p.$("panel")).click();
  await tick(5);
  assert.deepEqual(p.sent.filter((m) => m.type === "digits").map((m) => m.digits), ["1", "#", "0"]);
  assert.ok(p.$("panel").textContent.includes("1#0"), "the keys pressed are shown");
  p.btn("DNC").click(); await tick(10);
  assert.equal(JSON.stringify(p.last("dnc")), JSON.stringify({ dst: "phone", type: "dnc", phone: "+17275550159", reason: "Asked on a call" }));
  assert.ok(p.$("notice").textContent.includes("Added to the do-not-call list."));
  p.btn("Hang up").click(); await tick(5);
  assert.ok(p.last("hangup"));
  p.close();
});

test("call window: Transfer and Add call list the reachable team, send the pick, and take a typed number", { skip }, async () => {
  const targets = { departments: [{ department: "Acquisitions", available: 2 }, { department: "Dispo", available: 0 }],
    members: [{ email: "s@example.com", name: "Saleh", online: true, available: true }, { email: "g@example.com", name: "Gone", online: false, has_number: false },
      { email: "p@example.com", name: "Phone Only", online: false, has_number: true }] };
  const p = await callWin(LIVE(), { routes: { "/api/calls/handoff/targets": { body: targets } } });
  const rows = () => [...p.$("panel").querySelectorAll("li")].map((li) => li.textContent);
  p.btn("Transfer").click(); await tick(30);
  assert.deepEqual(rows(), ["Salehavailable", "Phone Onlyoffline, rings their phone"], "a cold transfer lists people, not teams, and skips the unreachable");
  [...p.$("panel").querySelectorAll("li")][0].click(); await tick(10);
  assert.equal(JSON.stringify(p.last("transfer")), JSON.stringify({ dst: "phone", type: "transfer", email: "s@example.com", name: "Saleh" }));
  assert.ok(p.$("notice").textContent.includes("Transferred to Saleh.")); assert.equal(p.$("panel").hidden, true);
  p.btn("Add call").click(); await tick(30);
  assert.deepEqual(rows().slice(0, 2), ["Acquisitions team2 available", "Salehavailable"], "adding a call can ring a whole team that has someone free");
  [...p.$("panel").querySelectorAll("li")][0].click(); await tick(10);
  assert.equal(JSON.stringify(p.last("add")), JSON.stringify({ dst: "phone", type: "add", department: "Acquisitions" }));
  p.btn("Transfer").click(); await tick(30);
  const num = p.$("panel").querySelector("input");
  num.value = "123"; p.btn("Transfer", p.$("panel")).click(); await tick(5);
  assert.ok(p.$("notice").textContent.includes("Type a 10-digit phone number."));
  num.value = "(727) 555-0188"; p.btn("Transfer", p.$("panel")).click(); await tick(10);
  assert.equal(p.last("transfer").number, "(727) 555-0188");
  p.close();
});

test("call window: a ringing call offers only Answer and Decline; controls are off until the call connects; a joined guest brings Leave call", { skip }, async () => {
  const p = await callWin(LIVE({ status: "ringing", kind: "inbound" }));
  assert.equal(p.$("controls").children.length, 0);
  p.btn("Answer").click(); p.btn("Decline").click(); await tick(5);
  assert.ok(p.last("answer") && p.last("decline"));
  await p.push({ call: LIVE({ status: "dialing" }) });
  assert.deepEqual([...p.$("controls").children].filter((b) => b.disabled).map((b) => b.textContent), ["Hold", "Keypad", "Transfer", "Add call"], "nothing to hold or transfer before the other side answers");
  assert.equal(p.btn("Leave call"), undefined);
  await p.push({ call: LIVE({ members: [{ name: "Saleh", phase: "joined" }] }) });
  p.btn("Leave call").click(); await tick(10);
  assert.ok(p.last("leave"));
  // on a pass-off, Transfer points to Add call instead of dropping the seller
  await p.push({ call: LIVE({ kind: "passoff" }) });
  p.btn("Transfer").click(); await tick(20);
  assert.ok(p.$("panel").textContent.includes("On a pass-off, use Add call, then Leave call.")); assert.equal(p.$("panel").querySelector("li"), null);
  p.close();
});
