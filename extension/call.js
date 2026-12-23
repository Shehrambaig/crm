// The call window: who is on the line, the in-call controls, and the note. It stays open for a
// moment after hang-up so a note can still be saved against the call that just ended.
const LABEL = { decision_maker: "Owner / decision maker", last_inside: "Last inside", importance_now: "How urgent", mortgage_status: "Mortgage",
  on_title: "On title", occupancy: "Occupied / vacant", condition_1_10: "Condition (1-10)", condition_why: "Why that number",
  big_problems: "Big problems", updates: "Updates", motivation: "Why selling", sale_date: "Sale date", total_owed: "Total owed",
  payoff_includes: "Owed includes", months_behind: "Months behind", bankruptcy: "Bankruptcy", email: "Email", property_details: "Beds / baths / size" };
const nice = (k) => LABEL[k] || k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
let cur = null, live = false, closing = null, panel = "", noteDirty = false;

const tell = (type, extra = {}) => phone(type, extra);
const say = (text, bad = true) => { $("notice").hidden = !text; $("notice").textContent = text || ""; $("notice").className = (bad ? "err" : "note") + " flush"; };
async function act(type, extra, okText) {
  const r = await tell(type, extra);
  say(r && r.ok ? (okText || "") : (r && r.error) || "That didn't work.", !(r && r.ok));
  return r && r.ok;
}

function render(s) {
  if (!s || s.ok === false) s = { call: null };
  const c = s.call;
  live = !!c;
  const bar = $("bar"); bar.replaceChildren();
  if (s.notice && Date.now() - s.notice.at < 15000) say(s.notice.text);
  if (!c) {
    $("kind").textContent = cur ? "Call ended" : "No call"; $("timer").textContent = "";
    $("controls").replaceChildren(); showPanel("");
    // stay open while a note is being written; otherwise close after 30 s
    if (cur && !closing) closing = setInterval(() => { if (!noteDirty && !$("note").value.trim()) window.close(); }, 30000);
    bar.append(h("button.big", { text: "Close", onclick: () => window.close() }));
    return;
  }
  clearInterval(closing); closing = null;
  if (!cur || cur.since !== c.since && cur.sid !== c.sid) { $("note").value = ""; $("noteMsg").textContent = ""; say(""); }
  cur = c;
  const card = c.card || {};
  $("kind").textContent = c.status === "ringing" ? (card.agent ? `Pass-off from ${card.agent}` : "Incoming call") : c.status === "dialing" ? "Calling…" : c.held ? "On hold" : "On the call";
  $("who").textContent = card.seller || c.name || fmtPhone(c.number) || "Caller";
  $("addr").textContent = [card.address || (c.lead && c.lead.address), fmtPhone(card.phone || c.number)].filter(Boolean).join(" · ");
  $("links").replaceChildren(...(c.lead && c.lead.link ? [h("a", { href: c.lead.link, target: "_blank", rel: "noopener", text: "View in Podio" })] : []));
  $("toLeadWrap").hidden = !(c.lead && c.lead.id);
  const d = card.decision;
  $("decision").replaceChildren(...(d ? [h("span.band." + d.band, { text: d.band === "pass" ? "Qualifies" : d.band === "borderline" ? "Thin deal" : "No room" }), h("div.small.mute", { style: "margin-top:6px", text: d.note || "" })] : []));
  const rows = Object.entries(card.answers || {}).filter(([, v]) => v !== "" && v != null);
  if (card.sale_date) rows.unshift(["sale_date", card.sale_date]);
  $("facts").replaceChildren(...rows.map(([k, v]) => h("div", {}, h("dt", { text: nice(k) }), h("dd", { text: String(v) }))));
  $("factsTitle").hidden = !rows.length;
  $("members").replaceChildren(...(c.members || []).map((m) => h("div.member", {}, h("span", { text: (m.name || "Added person") + (m.department ? " · " + m.department : "") }), h("span.mute", { text: m.phase || "" }))));

  const on = c.status === "active";
  const btn = (label, name, opts = {}) => h("button" + ((opts.on || panel === name) ? ".on" : ""), { text: label, disabled: !on && !opts.always, "aria-pressed": String(!!(opts.on || panel === name)), onclick: opts.click || (() => showPanel(panel === name ? "" : name)) });
  $("controls").replaceChildren(
    btn(c.muted ? "Unmute" : "Mute", "", { on: c.muted, always: c.status !== "ringing", click: () => tell("mute", { on: !c.muted }) }),
    btn(c.held ? "Resume" : "Hold", "", { on: c.held, click: () => act("hold", { on: !c.held }) }),
    btn("Keypad", "keypad"), btn("Transfer", "transfer"), btn("Add call", "add"),
    btn("DNC", "", { always: true, click: async () => { const n = card.phone || c.number; if (!n) return say("There is no outside number on this call.");
      if (confirm(`Add ${fmtPhone(n)} to the do-not-call list? Calls and texts to it will be blocked.`)) act("dnc", { phone: n, reason: "Asked on a call" }, "Added to the do-not-call list."); } }));
  if (c.status === "ringing") { $("controls").replaceChildren(); bar.append(h("button.big.go", { text: "Answer", onclick: () => tell("answer") }), h("button.big.stop", { text: "Decline", onclick: () => tell("decline") })); }
  else {
    const others = (c.members || []).some((m) => (m.phase || "") === "joined");
    if (others || c.kind === "passoff") bar.append(h("button.big", { text: "Leave call", title: "Leave the call to the people you added", disabled: !on, onclick: () => act("leave") }));
    bar.append(h("button.big.stop", { text: "Hang up", onclick: () => tell("hangup") }));
  }
}

// ---- the panels under the control buttons ---------------------------------------------------
async function showPanel(name) {
  panel = name;
  const p = $("panel"); p.hidden = !name; p.replaceChildren();
  for (const b of $("controls").children) { const mine = { keypad: "Keypad", transfer: "Transfer", add: "Add call" }[name] === b.textContent; if (["Keypad", "Transfer", "Add call"].includes(b.textContent)) b.classList.toggle("on", mine); }
  if (!name || !cur) return;
  if (name === "keypad") {
    const sent = h("div.small.mute", { text: "Tones are sent to the other side as you press." });
    p.append(h("div.keys", {}, [..."123456789*0#"].map((k) => h("button", { text: k, "aria-label": "Key " + k, onclick: () => { tell("digits", { digits: k }); sent.textContent = (sent.dataset.d = (sent.dataset.d || "") + k); } }))), sent);
    return;
  }
  const passoff = cur.kind === "passoff", warm = name === "add";
  p.append(h("div.small.mute", { style: "margin-bottom:8px", text: warm ? "Rings them into this call. You stay on; press Leave call when you're ready to hand over."
    : passoff ? "On a pass-off, use Add call, then Leave call." : "Hands the caller over and takes you off the call. If they don't answer, the caller rings back to you." }));
  if (!warm && passoff) return;
  const list = h("ul.list", {}, h("li", {}, h("span.mute", { text: "Loading the team…" })));
  p.append(list);
  const go = async (target, label) => { if (await act(warm ? "add" : "transfer", target, warm ? `Ringing ${label}…` : `Transferred to ${label}.`)) showPanel(""); };
  const rows = [];
  if (passoff) {
    const st = await crm("/api/voice-agent/ext/status");
    for (const a of (st.ok ? st.available : [])) if (a.identity !== st.identity) rows.push([a.name, "extension online", { identity: a.identity }]);
  } else {
    const t = await crm("/api/calls/handoff/targets");
    if (warm) for (const d of (t.ok ? t.departments || [] : [])) if (d.available) rows.push([d.department + " team", `${d.available} available`, { department: d.department }]);
    for (const m of (t.ok ? t.members || [] : [])) if (m.email && (m.online || m.has_number)) rows.push([m.name || m.email, m.available ? "available" : m.online ? "busy" : "offline, rings their phone", { email: m.email, name: m.name }]);
  }
  list.replaceChildren(...(rows.length ? rows.map(([label, sub, target]) => h("li.click", { tabindex: 0, onclick: () => go(target, label), onkeydown: (e) => { if (e.key === "Enter") go(target, label); } },
    h("div.grow", {}, h("div.t", { text: label }), h("div.t.small.mute", { text: sub })))) : [h("li", {}, h("span.mute", { text: "No teammate is reachable right now." }))]));
  if (!passoff) {
    const num = h("input", { type: "text", placeholder: "Or a phone number", "aria-label": "Phone number", inputmode: "tel" });
    p.append(h("div.pair", { style: "margin-top:8px" }, num, h("button", { text: warm ? "Add" : "Transfer", onclick: () => isPhone(num.value) ? go({ number: num.value.trim() }, fmtPhone(num.value)) : say("Type a 10-digit phone number.") })));
  }
}

// ---- the note -------------------------------------------------------------------------------
$("note").addEventListener("input", () => { noteDirty = true; });
$("saveNote").addEventListener("click", async () => {
  if (!cur) return;
  $("saveNote").disabled = true;
  const r = await tell("note", { text: $("note").value, toLead: $("toLead").checked && !$("toLeadWrap").hidden, prefix: $("prefix").value, call: live ? undefined : cur });
  $("saveNote").disabled = false;
  $("noteMsg").textContent = r && r.ok ? "Saved to the " + r.saved.join(" and the ") + "." + (r.error ? " " + r.error : "") : (r && r.error) || "The note was not saved.";
  if (r && r.ok) noteDirty = false;
});

setInterval(() => {
  if (!cur || !live) return;
  const s = Math.max(0, (Date.now() - cur.since) / 1000);
  $("timer").textContent = (cur.status === "ringing" ? "Ringing " : cur.status === "dialing" ? "Calling " : "") + clock(s);
}, 500);

chrome.runtime.onMessage.addListener((m) => { if (m && m.src === "phone" && m.type === "state") render(m.state); });
boot().then(() => tell("getState")).then(render);
