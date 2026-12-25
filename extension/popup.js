// The toolbar popup: Dialer, Recent, Inbox, Settings. The phone itself lives in the hidden phone
// page; this screen only asks it to do things and shows what the CRM returns.
const view = $("view");
const q = new URLSearchParams(location.search);
let S = null;                 // latest phone state
let tab = "dialer";
let draft = { text: "", hit: null };       // what's typed in the dialer, and the lead/teammate picked for it
let lightsSig = "", idsSig = "";
let openThread = null;        // { phone, name, leadId } while a conversation is open
if (q.get("win")) document.body.classList.add("win");

const TABS = { dialer: renderDialer, recent: renderRecent, inbox: renderInbox, settings: renderSettings };
function show(name) {
  tab = TABS[name] ? name : "dialer";
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
  view.replaceChildren();
  TABS[tab]();
}
for (const b of document.querySelectorAll(".tabs button")) b.addEventListener("click", () => { openThread = null; show(b.dataset.tab); });

// Signed out: one screen that says so and opens the CRM's sign-in, instead of a dialer that cannot dial.
let signinShown = false;
function signin(out) {
  const box = $("signin");
  document.body.classList.toggle("out", out);
  box.hidden = !out;
  if (out === signinShown) return;
  signinShown = out;
  if (!out) { box.replaceChildren(); show(tab); return; }
  const msg = h("div.small.mute", { text: "" });
  box.replaceChildren(
    h("img", { src: "icons/icon_128.png", alt: "", width: 72, height: 72 }),
    h("h1", { text: "Welcome back" }),
    h("div.mute", { text: "Sign in to the CRM and your phone line connects by itself." }),
    h("button.big.blue", { text: "Sign in to the CRM", onclick: () => chrome.tabs.create({ url: BASE + "/auth/signin" }) }),
    h("button.link", { text: "I've signed in. Check again", onclick: async () => { msg.textContent = "Checking…"; await phone("refresh"); setTimeout(() => { if (signinShown) msg.textContent = "Still signed out. Sign in on the CRM tab first."; }, 2500); } }),
    msg,
    h("div.small.mute.foot", { text: "CRM Phone v" + chrome.runtime.getManifest().version }));
}

function chrome_state(s) {
  if (!s || s.ok === false) return;
  S = s;
  signin(s.signedIn === false && s.online !== false);
  const c = s.call;
  $("callBanner").hidden = !c;
  if (c) { $("callBanner").className = "banner" + (c.status === "ringing" ? " ring" : "");
    $("callBanner").textContent = (c.status === "ringing" ? "Ringing: " : c.status === "dialing" ? "Calling: " : "On a call: ") + (c.name || fmtPhone(c.number) || "caller") + "  ›"; }
  const po = s.passoff;
  $("passoffBanner").hidden = !po;
  if (po) $("passoffBanner").textContent = "Pass-off notes: " + (po.seller || "seller") + (po.state === "not_connected" ? " (not connected)" : "") + "  ›";
  const n = s.notice && Date.now() - s.notice.at < 15000 ? s.notice.text : "";
  $("notice").hidden = !n; $("notice").textContent = n;
  const u = s.unread || {};
  const set = (id, v) => { $(id).hidden = !v; if (v) $(id).textContent = v > 99 ? "99+" : v; };
  set("nInbox", u.sms || 0); set("nRecent", (u.voicemail || 0) + (u.missed || 0));
  const fine = s.signedIn && s.registered && s.micOk && s.online && s.serverOk;
  $("nSettings").hidden = fine && !teamNew;
  $("nSettings").textContent = fine && teamNew ? (teamNew > 99 ? "99+" : teamNew) : "!";
  $("nSettings").title = fine && teamNew ? teamNew + " new problem report" + (teamNew === 1 ? "" : "s") + " from the team" : "";
  const sig = JSON.stringify([s.signedIn, s.registered, s.micOk, s.online, s.serverOk, s.available, s.error, s.lineError, s.name]);
  if (tab === "settings" && sig !== lightsSig) show("settings");      // only when a light actually changed, so the page doesn't jump
  lightsSig = sig;
  const ids = JSON.stringify([s.callerIds, s.callerId, s.signedIn]);
  if (tab === "dialer" && ids !== idsSig && idsSig !== "") show("dialer");      // the caller IDs arrived after the popup opened; what was typed is kept
  idsSig = ids;
  if (tab === "dialer") { const b = $("callBtn"); if (b) b.disabled = !!c; }
}
$("callBanner").addEventListener("click", () => worker("openCall"));
$("passoffBanner").addEventListener("click", () => { if (S && S.passoff) worker("openPassoff", { id: S.passoff.id }); });
chrome.runtime.onMessage.addListener((m) => { if (m && m.src === "phone" && m.type === "state") chrome_state(m.state); });

const empty = (text) => h("div.empty", { text });
const signedOut = () => h("div.empty", {}, "Sign in to the CRM to use the phone. ", h("button.blue", { text: "Sign in", onclick: () => chrome.tabs.create({ url: BASE + "/auth/signin" }) }));

async function call(to, extra = {}) {
  const out = await worker("dialRequest", { to, ...extra });
  if (out && out.ok) { if (!q.get("win")) window.close(); return; }
  $("notice").hidden = false; $("notice").textContent = (out && out.error) || "The call could not start.";
}
function text(to, name, leadId) { openThread = { phone: to, name: name || "", leadId: leadId || null }; show("inbox"); }

// ---- Dialer --------------------------------------------------------------------------------
let team = null;              // teammates with a direct number, loaded once
async function renderDialer() {
  const input = h("input", { type: "search", id: "dialTo", placeholder: "Name, phone number or teammate", value: draft.text, autocomplete: "off", "aria-label": "Who to call or text" });
  const hits = h("div.hits", { hidden: true });
  const keys = h("div.keys", {}, [..."123456789*0#"].map((k) => h("button", { text: k, "aria-label": "Key " + k, onclick: () => { input.value += k; draft = { text: input.value, hit: null }; input.focus(); } })));
  const ids = (S && S.callerIds) || {};
  const from = h("select", { id: "from", "aria-label": "Caller ID", onchange: (e) => worker("set", { key: "callerId", value: e.target.value }) },
    Object.keys(ids).length ? Object.entries(ids).map(([n, label]) => h("option", { value: n, selected: S && S.callerId === n, text: fmtPhone(n) + (label && digits10(label) !== digits10(n) ? "  " + label : "") }))
      : h("option", { value: "", text: S && S.signedIn ? "Default number" : "Sign in to choose" }));
  const target = () => {
    const hit = draft.hit;
    if (hit) return { to: hit.phone, name: hit.name, leadId: hit.leadId, address: hit.address };
    return isPhone(input.value) ? { to: input.value.trim(), name: "" } : null;
  };
  const need = () => { $("notice").hidden = false; $("notice").textContent = "Type a 10-digit phone number, or pick a lead or teammate from the list."; };
  view.append(h("div.pad", {},
    h("h1", { text: "Make a call" }), h("div", { style: "margin-top:8px" }, input), hits, keys,
    h("div.pair", {},
      h("button.go", { id: "callBtn", text: "Call", disabled: !!(S && S.call), onclick: () => { const t = target(); t ? call(t.to, { name: t.name, leadId: t.leadId, address: t.address, callerId: from.value || undefined }) : need(); } }),
      h("button.blue", { text: "Message", onclick: () => { const t = target(); t ? text(t.to, t.name, t.leadId) : need(); } })),
    h("div.field", { style: "margin-top:12px;border:0" }, h("label", { for: "from", text: "Caller ID" }), from)));
  let timer = null;
  input.addEventListener("input", () => {
    draft = { text: input.value, hit: null };
    clearTimeout(timer);
    timer = setTimeout(() => search(input.value.trim(), hits, input), 220);
  });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") $("callBtn").click(); });
  input.focus();
}
async function search(term, box, input) {
  if (term.length < 2 || (isPhone(term) && !/[a-z]/i.test(term))) { box.hidden = true; return; }
  if (!team) { const a = await crm("/api/dialer/agents"); team = a.ok ? a.agents || [] : []; }
  const leads = await crm("/api/leads/search?page_size=6&q=" + encodeURIComponent(term));
  if (input.value.trim() !== term) return;                // a newer search is on its way
  const rows = [];
  for (const m of team.filter((t) => (t.name || "").toLowerCase().includes(term.toLowerCase())).slice(0, 4))
    rows.push({ name: m.name, phone: m.number, sub: "Teammate · " + fmtPhone(m.number) });
  for (const l of (leads.ok ? leads.leads || [] : []))
    for (const p of (l.phones || []).slice(0, 3))
      rows.push({ name: l.full_name || l.title || "Lead", phone: p, leadId: l.podio_item_id, address: (l.property_address && l.property_address.formatted) || "",
        sub: fmtPhone(p) + ((l.property_address && l.property_address.formatted) ? " · " + l.property_address.formatted : "") });
  box.hidden = false;
  box.replaceChildren(rows.length ? h("ul.list", {}, rows.map((r) => h("li.click", { tabindex: 0, onclick: () => pick(r), onkeydown: (e) => { if (e.key === "Enter") pick(r); } },
    h("div.grow", {}, h("div.t", { text: r.name }), h("div.t.small.mute", { text: r.sub })))))
    : h("div.small.mute", { style: "padding:8px 10px", text: leads.ok ? "No lead or teammate matches." : leads.error }));
  function pick(r) { draft = { text: r.name + "  " + fmtPhone(r.phone), hit: r }; input.value = draft.text; box.hidden = true; }
}

// ---- Recent: calls, missed, voicemail ---------------------------------------------------------
let recentKind = "calls";
function renderRecent() {
  const u = (S && S.unread) || {};
  const seg = h("div.seg", {}, [["calls", "Calls"], ["missed", "Missed" + (u.missed ? ` (${u.missed})` : "")], ["voicemail", "Voicemail" + (u.voicemail ? ` (${u.voicemail})` : "")]].map(([k, label]) =>
    h("button", { text: label, "aria-pressed": String(recentKind === k), onclick: () => { recentKind = k; show("recent"); } })));
  const body = h("div", {}, empty("Loading…"));
  view.append(seg, body);
  ({ calls: loadCalls, missed: loadMissed, voicemail: loadVoicemail })[recentKind](body);
}
const actions = (number, name, leadId) => [
  h("button.mini", { text: "Call", "aria-label": "Call " + (name || number), onclick: (e) => { e.stopPropagation(); call(number, { name, leadId }); } }),
  h("button.mini", { text: "Text", "aria-label": "Text " + (name || number), onclick: (e) => { e.stopPropagation(); text(number, name, leadId); } })];
async function loadCalls(body) {
  const r = await crm("/api/calls/history?limit=40");
  if (!r.ok) return body.replaceChildren(r.status === 401 ? signedOut() : empty(r.error));
  const rows = (r.rows || []).filter((x) => !x.type || x.type === "call" || x.type === "missed");
  if (!rows.length) return body.replaceChildren(empty("No calls yet."));
  body.replaceChildren(h("ul.list", {}, byDay(rows, (x) => x.at, (x) => {
    const inbound = String(x.direction || "").startsWith("in"), missed = x.type === "missed" || ["no-answer", "missed", "abandoned", "busy", "failed"].includes(x.outcome);
    const name = (x.lead && (x.lead.title || "").split("·")[0].trim()) || fmtPhone(x.other_number) || "Unknown";
    const leadId = x.lead && x.lead.podio_item_id;
    return h("li", {}, h("span.dir." + (missed ? "missed" : inbound ? "in" : "out"), { text: inbound ? "↙" : "↗", title: (inbound ? "Incoming" : "Outgoing") + (missed ? ", not answered" : "") }),
      h("div.grow", {}, h("div.t", { text: name }), h("div.t.small.mute", { text: [x.lead ? fmtPhone(x.other_number) : "", x.disposition || x.outcome || x.status || "", x.duration_secs ? clock(x.duration_secs) : "", ago(x.at)].filter(Boolean).join(" · ") })),
      x.other_number ? actions(x.other_number, x.lead ? name : "", leadId) : null,
      /^CA/.test(x.sid || "") ? h("button.mini", { text: x.notes ? "Note ✓" : "Note", "aria-label": "Add a note to this call", onclick: (e) => { e.stopPropagation(); noteBox(e.target.closest("li"), x); } }) : null,
      x.notes ? h("div.small.mute.wide", { text: "Note: " + x.notes }) : null);
  })));
}
// A note typed under a past call: saved on that call's log (and so on its Podio communication item).
function noteBox(li, x) {
  const old = li.querySelector(".notebox"); if (old) { old.remove(); return; }
  const ta = h("textarea", { rows: 2, placeholder: "Note for this call…", "aria-label": "Call note" }); ta.value = x.notes || "";
  const msg = h("span.small.mute", { text: "" });
  const save = h("button.mini.blue", { text: "Save", onclick: async () => {
    if (!ta.value.trim()) { msg.textContent = "The note is empty."; return; }
    save.disabled = true;
    const r = await crm("/api/calls/" + encodeURIComponent(x.sid) + "/log", { notes: ta.value.trim() });
    save.disabled = false;
    if (r.ok) { x.notes = ta.value.trim(); show("recent"); } else msg.textContent = r.error || "The note was not saved.";
  } });
  li.append(h("div.notebox.wide", {}, ta, h("div.row.tight", {}, msg, save)));
  ta.focus();
}
async function loadMissed(body) {
  const r = await crm("/api/inbox/missed");
  if (!r.ok) return body.replaceChildren(r.status === 401 ? signedOut() : empty(r.error));
  const rows = r.missed || [];
  if (!rows.length) return body.replaceChildren(empty("No missed calls. You're all caught up."));
  const WHY = { no_answer: "No answer", abandoned: "Caller hung up", after_hours: "After hours", nobody_available: "Nobody available", no_targets: "No one to ring", fallback: "System was restarting" };
  body.replaceChildren(h("ul.list", {}, byDay(rows, (x) => x.created_at, (x) => {
    const name = (x.lead && (x.lead.title || "").split("·")[0].trim()) || fmtPhone(x.from_phone);
    const li = h("li" + (x.handled_at ? "" : ".unread"), {}, h("div.grow", {}, h("div.t", { text: name }),
      h("div.t.small.mute", { text: [WHY[x.reason] || x.reason, x.voicemail ? "left a voicemail" : "", ago(x.created_at)].filter(Boolean).join(" · ") })),
      actions(x.from_phone, x.lead ? name : "", x.lead && x.lead.podio_item_id),
      h("button.mini", { text: x.handled_at ? "Reopen" : "Done", onclick: async () => { await crm(`/api/inbox/missed/${x.id}/handled`, { handled: !x.handled_at }); phone("refresh"); show("recent"); } }));
    return li;
  })));
}
async function loadVoicemail(body) {
  const r = await crm("/api/inbox/voicemails?unread_only=false");
  if (!r.ok) return body.replaceChildren(r.status === 401 ? signedOut() : empty(r.error));
  const rows = r.voicemails || [];
  if (!rows.length) return body.replaceChildren(empty("No voicemails."));
  body.replaceChildren(h("ul.list", {}, byDay(rows, (x) => x.created_at, (x) => {
    const player = h("div");
    const play = h("button.mini", { text: "Play", onclick: async () => {
      play.disabled = true; play.textContent = "Loading…";
      try {                                               // fetched with the CRM sign-in, then played from memory
        const a = await fetch(`${BASE}/api/inbox/voicemails/${x.id}/audio`, { credentials: "include" });
        if (!a.ok) throw new Error("The CRM said " + a.status);
        player.replaceChildren(h("audio", { controls: true, autoplay: true, src: URL.createObjectURL(await a.blob()), style: "width:100%;margin-top:6px" }));
        play.remove(); crm(`/api/inbox/voicemails/${x.id}/read`, {}); phone("refresh");
      } catch (e) { play.disabled = false; play.textContent = "Play"; player.textContent = "Could not load the recording: " + e.message; }
    } });
    return h("li" + (x.read_at ? "" : ".unread"), { style: "flex-wrap:wrap" }, h("div.grow", {}, h("div.t", { text: fmtPhone(x.from_phone) }),
      h("div.small.mute", { text: [x.duration_secs ? clock(x.duration_secs) : "", ago(x.created_at)].filter(Boolean).join(" · ") }),
      x.transcription ? h("div.small", { style: "margin-top:4px", text: x.transcription }) : null, player), play, actions(x.from_phone, "", null));
  })));
}

// ---- Inbox: text conversations ----------------------------------------------------------------
let inboxKind = "all";
async function renderInbox() {
  if (openThread) return renderThread(openThread);
  const filter = h("input", { type: "search", placeholder: "Search conversations", "aria-label": "Search conversations" });
  const body = h("div", {}, empty("Loading…"));
  const seg = h("div.seg");
  view.append(h("div", { style: "padding:10px 14px 0" }, filter), seg, body);
  const r = await crm("/api/inbox/threads?limit=80");
  if (!r.ok) return body.replaceChildren(r.status === 401 ? signedOut() : empty(r.error));
  const threads = r.threads || [];
  // All; Unread = not opened yet; Needs reply = the last message is theirs; Leads = the number is on a lead
  const KINDS = { all: ["All", () => true], unread: ["Unread", (t) => !!t.unread], reply: ["Needs reply", (t) => t.last_dir !== "out"], leads: ["Leads", (t) => !!t.lead] };
  const draw = () => {
    if (!KINDS[inboxKind]) inboxKind = "all";
    seg.replaceChildren(...Object.entries(KINDS).map(([k, [label, keep]]) => { const n = k === "all" ? 0 : threads.filter(keep).length;
      return h("button", { text: label + (n ? ` (${n})` : ""), "aria-pressed": String(inboxKind === k), onclick: () => { inboxKind = k; draw(); } }); }));
    const term = filter.value.trim().toLowerCase();
    const rows = threads.filter(KINDS[inboxKind][1]).filter((t) => !term || [t.phone, t.last_body, t.lead && t.lead.title].some((v) => String(v || "").toLowerCase().includes(term)) || digits10(t.phone).includes(term.replace(/\D/g, "") || "x"));
    body.replaceChildren(rows.length ? h("ul.list", {}, rows.map((t) => {
      const name = (t.lead && (t.lead.title || "").split("·")[0].trim()) || fmtPhone(t.phone);
      return h("li.click" + (t.unread ? ".unread" : ""), { tabindex: 0, onclick: () => text(t.phone, t.lead ? name : "", t.lead && t.lead.podio_item_id), onkeydown: (e) => { if (e.key === "Enter") e.currentTarget.click(); } },
        h("div.grow", {}, h("div.t", { text: name }), h("div.t.small.mute", { text: (t.last_dir === "out" ? "You: " : "") + (t.last_body || "(no text)") })),
        h("div.small.mute", { text: ago(t.last_at) }), t.unread ? h("span.count", { text: t.unread }) : null);
    })) : empty(!threads.length ? "No conversations yet. Use Message on the Dialer tab to start one."
      : term ? "No conversations match." : { unread: "Nothing unread. You're all caught up.", reply: "Nobody is waiting on a reply.", leads: "No conversation is linked to a lead." }[inboxKind] || "No conversations match."));
  };
  filter.addEventListener("input", draw);
  draw();
}
async function renderThread(t) {
  const msgs = h("div.msgs", { "aria-live": "polite" }, empty("Loading…"));
  const box = h("textarea", { rows: 2, placeholder: "Type your message", "aria-label": "Message" });
  const status = h("div.small.mute");
  const tpl = h("select", { "aria-label": "Templates" }, h("option", { value: "", text: "Templates…" }));
  const sendBtn = h("button.blue", { text: "Send" });
  view.append(h("div.thread", {},
    h("header", {}, h("button.link", { text: "‹ Back", onclick: () => { openThread = null; show("inbox"); } }),
      h("div.grow", { style: "flex:1;min-width:0" }, h("div.t", { style: "font-weight:600", text: t.name || fmtPhone(t.phone) }), t.name ? h("div.small.mute", { text: fmtPhone(t.phone) }) : null),
      h("button.mini", { text: "Call", onclick: () => call(t.phone, { name: t.name, leadId: t.leadId }) }),
      h("button.mini", { text: "DNC", title: "Add this number to the do-not-call list", onclick: async (e) => {
        if (!confirm(`Add ${fmtPhone(t.phone)} to the do-not-call list? Calls and texts to it will be blocked.`)) return;
        const r = await phone("dnc", { phone: t.phone, reason: "Added from CRM Phone inbox" });
        status.textContent = r.ok ? "Added to the do-not-call list." : r.error; if (r.ok) e.target.disabled = true; } })),
    msgs, h("div.compose", {}, box, h("div.pair", {}, tpl, sendBtn), status)));
  let existing = false;         // a conversation that already exists is answered from the number it is on
  const load = async () => {
    const r = await crm("/api/inbox/threads/" + encodeURIComponent(t.phone) + "?limit=60");
    if (!r.ok) return msgs.replaceChildren(r.status === 401 ? signedOut() : empty(r.status === 404 ? "No messages yet." : r.error));
    const list = (r.messages || []).slice().sort((a, b) => new Date(a.at) - new Date(b.at));
    existing = list.length > 0;
    msgs.replaceChildren(...(list.length ? list.map((m) => h("div.msg." + (m.dir === "out" ? "out" : "in"), {},
      (m.media || []).filter((x) => String(x.content_type).startsWith("image/")).map((x) => h("img", { src: BASE + x.url, alt: "Picture attachment" })),
      m.body || "", h("small", { text: [m.dir === "out" ? m.agent : "", ago(m.at), m.dir === "out" && m.status && m.status !== "delivered" ? m.status : ""].filter(Boolean).join(" · ") })))
      : [empty("No messages yet.")]));
    if (r.suppressed) status.textContent = "This number is on the do-not-call list. Messages to it are blocked.";
    msgs.scrollTop = msgs.scrollHeight;
    crm("/api/inbox/read", { phone: t.phone }).then(() => phone("refresh"));
  };
  load();
  crm("/api/sms/templates").then((r) => { for (const x of (r.ok ? r.templates || [] : [])) tpl.append(h("option", { value: x.id, text: x.title, "data-preview": x.preview || "" })); });
  tpl.addEventListener("change", async () => {
    const opt = tpl.selectedOptions[0];
    if (!opt.value) return;
    if (t.leadId && confirm(`Send the "${opt.textContent}" template to ${t.name || fmtPhone(t.phone)} now?`)) {
      const r = await crm(`/api/leads/${t.leadId}/sms/template`, { template_id: Number(opt.value), to: t.phone });
      status.textContent = r.ok ? "Template sent." : r.error; if (r.ok) load();
    } else if (!t.leadId) { box.value = opt.dataset.preview; box.focus(); status.textContent = "Template text added. Check it before sending: long templates are shortened here."; }
    tpl.value = "";
  });
  const sendNow = async () => {
    const message = box.value.trim();
    if (!message) return;
    sendBtn.disabled = true; status.textContent = "Sending…";
    // an existing conversation is answered in place; a first text to a lead goes out through the lead, from your caller ID
    const viaLead = () => crm(`/api/leads/${t.leadId}/sms`, { message, to: t.phone, from: (S && S.callerId) || undefined });
    let r = (!existing && t.leadId) ? await viaLead() : await crm("/api/inbox/threads/" + encodeURIComponent(t.phone) + "/reply", { message });
    if (!r.ok && r.status === 403 && existing && t.leadId) r = await viaLead();
    sendBtn.disabled = false;
    if (!r.ok) { status.textContent = r.error; return; }
    box.value = ""; status.textContent = "Sent."; load();
  };
  sendBtn.addEventListener("click", sendNow);
  box.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) sendNow(); });
  box.focus();
}

// ---- Settings -----------------------------------------------------------------------------
async function renderSettings() {
  const s = S || {};
  const b = (await worker("boot")) || {};
  const dot = (ok, warn) => h("span.dot." + (ok ? "ok" : warn ? "warn" : "bad"));
  const light = (ok, label, fix, warn) => h("div.row", {}, h("span", {}, dot(ok, warn), label), ok ? null : fix);
  const sw = (id, checked, onchange, label) => h("div.switch", {}, h("input", { type: "checkbox", id, checked, onchange, "aria-label": label }), h("span"));
  const why = s.error || (!s.registered && s.lineError) || "";
  const dev = await phone("devices");
  const pickDevice = (key, list, label) => h("div.field", {}, h("label", { for: "d_" + key, text: label }),
    h("select", { id: "d_" + key, onchange: (e) => worker("set", { key, value: e.target.value }) },
      h("option", { value: "", text: "Chrome's default" }), (list || []).map((d) => h("option", { value: d.id, text: d.label, selected: dev.chosen && dev.chosen[key] === d.id }))));
  const teamBox = h("div.small.mute", { text: "…" });
  const teamProblems = h("div", { id: "teamProblems", hidden: true });
  const problems = ((await chrome.storage.local.get({ problems: [] }).catch(() => ({}))).problems || []).slice(0, 5);
  view.replaceChildren(h("div.pad", {},
    h("h1", {}, "CRM Phone ", h("span.mute.small", { text: "v" + chrome.runtime.getManifest().version })),
    h("div.mute.small", { text: s.signedIn ? (s.name || s.identity || "Signed in") : "Not signed in" }),
    h("div.row", { style: "margin-top:10px" }, h("label", { for: "avail" }, h("b", { text: "Available" }), h("div.mute.small", { text: s.available ? "Calls and pass-offs can ring you." : "You're away. Nothing will ring." })),
      sw("avail", !!s.available, (e) => worker("setAvailable", { available: e.target.checked }), "Available")),
    light(s.signedIn, "Signed in to the CRM", h("button", { text: "Sign in", onclick: () => chrome.tabs.create({ url: BASE + "/auth/signin" }) })),
    light(s.online && s.serverOk, "Internet and CRM", null),
    light(s.registered, "Phone line", s.signedIn ? h("button", { text: "Retry", onclick: () => phone("refresh") }) : null, s.signedIn),
    light(s.micOk, "Microphone", h("button", { text: "Allow", onclick: () => chrome.tabs.create({ url: chrome.runtime.getURL("setup.html") }) })),
    why ? h("div.err", { text: why }) : null,
    h("h2", { text: "Sound" }),
    pickDevice("mic", dev.mics, "Microphone"), pickDevice("speaker", dev.speakers, "Call sound plays on"), pickDevice("ringer", dev.speakers, "Ringing plays on"),
    h("h2", { text: "Click to call" }),
    h("div.row", {}, h("label", { for: "every" }, h("b", { text: "On every website" }), h("div.mute.small", { text: "A call button next to phone numbers. Always on in Podio and the CRM; Chrome asks for permission for other sites." })),
      sw("every", !!b.everywhere, async (e) => {
        const on = e.target.checked;
        if (on && !(await chrome.permissions.request({ origins: ["*://*/*"] }).catch(() => false))) { e.target.checked = false; return; }
        if (!on) chrome.permissions.remove({ origins: ["*://*/*"] }).catch(() => {});
        worker("set", { key: "everywhere", value: on });
      }, "Click to call on every website")),
    h("h2", { text: "Problems" }),
    problems.length
      ? h("div", {}, h("div.mute.small", { text: "Sent to the CRM team automatically. Nothing for you to do." }),
          problems.map((x) => h("div.row.small", {}, h("span", { text: x.where + ": " + x.message }), h("span.mute", { text: ago(x.at) }))),
          h("button", { text: "Clear the list", onclick: async () => { await chrome.storage.local.set({ problems: [] }); show("settings"); } }))
      : h("div.mute.small", { text: "None. If something goes wrong it is reported to the CRM team automatically." }),
    teamProblems,
    h("h2", { text: "Display" }),
    h("div.row", {}, h("label", { for: "dark" }, h("b", { text: "Dark theme" })), sw("dark", !!b.dark, (e) => { worker("set", { key: "dark", value: e.target.checked }); document.documentElement.classList.toggle("dark", e.target.checked); }, "Dark theme")),
    h("h2", { text: "Team online" }), teamBox,
    h("div.pair", { style: "margin-top:16px" }, h("button", { text: "Open the CRM", onclick: () => chrome.tabs.create({ url: BASE }) }),
      s.signedIn ? h("button", { text: "Sign out", onclick: async () => { await crm("/api/auth/logout", {}); phone("refresh"); window.close(); } }) : null)));
  drawTeamProblems(teamProblems);
  const st = await crm("/api/voice-agent/ext/status");
  const others = st.ok ? st.available.filter((a) => a.identity !== st.identity).map((a) => a.name) : null;
  teamBox.textContent = others ? (others.length ? others.join(", ") : "Nobody else right now.") : st.status === 401 ? "Sign in to see the team." : "Can't reach the CRM.";
}

// The whole team's problem reports, for admins only (everyone else gets a 403 and sees nothing).
// Newest first, the same problem from the same person folded into one row with a count.
let teamNew = 0;              // team problems newer than the last time an admin looked: lights the Settings tab
async function teamProblemList() {
  const r = await crm("/api/voice-agent/ext/problems");
  return r.ok ? (r.problems || []) : null;
}
async function drawTeamProblems(box) {
  const list = await teamProblemList();
  if (!list) return;
  const day = list.filter((x) => Date.now() / 1000 - x.at < 86400);
  const groups = new Map();
  for (const x of list) {
    const key = [x.who, x.where, x.message].join("|");
    const g = groups.get(key) || groups.set(key, { ...x, n: 0 }).get(key);
    g.n += 1;
  }
  const rows = [...groups.values()].slice(0, 12);
  box.hidden = false;
  box.replaceChildren(h("h2", { text: "Team problems" }),
    h("div.mute.small", { text: list.length ? `${day.length} in the last 24 hours, ${list.length} since the CRM last restarted. Newest first.` : "None reported since the CRM last restarted." }),
    ...rows.map((x) => h("div.row.small.problem", { title: x.stack || "" },
      h("span", {}, h("b", { text: (x.who || "someone").split("@")[0] }), ` · v${x.version || "?"} · ${x.where}: ${x.message}` + (x.n > 1 ? `  ×${x.n}` : "")),
      h("span.mute", { text: ago(new Date(x.at * 1000).toISOString()) }))),
    list.length ? h("button", { text: "Copy all for the developer", onclick: async (e) => {
      const text = list.map((x) => [new Date(x.at * 1000).toISOString(), x.who, "v" + x.version, x.page, x.where, x.message, x.extra, (x.stack || "").replace(/\n/g, " < ")].join(" | ")).join("\n");
      try { await navigator.clipboard.writeText(text); e.target.textContent = "Copied"; } catch (err) { e.target.textContent = "Could not copy"; }
    } }) : "");
  teamNew = 0;
  if (list.length) chrome.storage.local.set({ problemsSeen: list[0].at }).catch(() => {});
  if (S) chrome_state(S);
}
async function checkTeamProblems() {
  const list = await teamProblemList();
  if (!list || !list.length) return;
  const seen = ((await chrome.storage.local.get({ problemsSeen: 0 }).catch(() => ({}))).problemsSeen) || 0;
  teamNew = list.filter((x) => x.at > seen).length;
  if (S) chrome_state(S);
}

(async () => {
  await boot();
  await worker("ensurePhone");
  chrome_state(await phone("getState"));
  if (q.get("to")) openThread = { phone: q.get("to"), name: "", leadId: null };
  show(location.hash.slice(1) || "dialer");
  if (tab !== "settings") checkTeamProblems();
})();
