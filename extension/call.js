const $ = (id) => document.getElementById(id);
const LABEL = { decision_maker: "Owner / decision maker", last_inside: "Last inside", importance_now: "How urgent", mortgage_status: "Mortgage",
  on_title: "On title", occupancy: "Occupied / vacant", condition_1_10: "Condition (1-10)", condition_why: "Why that number",
  big_problems: "Big problems", updates: "Updates", motivation: "Why selling", sale_date: "Sale date", total_owed: "Total owed",
  payoff_includes: "Owed includes", months_behind: "Months behind", bankruptcy: "Bankruptcy", email: "Email", property_details: "Beds / baths / size" };
const nice = (k) => LABEL[k] || k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
let cur = null, closing = null;

function button(text, cls, fn) { const b = document.createElement("button"); b.textContent = text; b.className = "big " + cls; b.addEventListener("click", fn); return b; }
const tell = (type, extra = {}) => chrome.runtime.sendMessage({ dst: "phone", type, ...extra }).catch(() => {});

function render(s) {
  const c = s && s.call;
  const bar = $("bar"); bar.replaceChildren();
  if (!c) {
    $("kind").textContent = "Call ended"; $("timer").textContent = "";
    if (cur && !closing) closing = setTimeout(() => window.close(), 20000);      // leave the details up for a moment
    bar.append(button("Close", "", () => window.close()));
    return;
  }
  clearTimeout(closing); closing = null; cur = c;
  const card = c.card || {};
  $("kind").textContent = c.status === "ringing" ? (card.agent ? `Pass-off from ${card.agent}` : "Incoming call") : "On the call";
  $("who").textContent = card.seller || c.from || "Caller";
  $("addr").textContent = [card.address, card.phone].filter(Boolean).join(" · ");
  const d = card.decision;
  $("decision").replaceChildren();
  if (d) { const b = document.createElement("span"); b.className = "band " + d.band; b.textContent = d.band === "pass" ? "Qualifies" : d.band === "borderline" ? "Thin deal" : "No room";
    const n = document.createElement("div"); n.className = "small mute"; n.style.marginTop = "6px"; n.textContent = d.note || ""; $("decision").append(b, n); }
  const facts = $("facts"); facts.replaceChildren();
  const rows = Object.entries(card.answers || {}).filter(([, v]) => v !== "" && v != null);
  if (card.sale_date) rows.unshift(["sale_date", card.sale_date]);
  for (const [k, v] of rows) { const w = document.createElement("div"), dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = nice(k); dd.textContent = String(v); w.append(dt, dd); facts.append(w); }
  $("factsTitle").hidden = !rows.length; $("none").hidden = rows.length > 0;
  if (c.status === "ringing") bar.append(button("Answer", "go", () => tell("answer")), button("Decline", "stop", () => tell("decline")));
  else bar.append(button(c.muted ? "Unmute" : "Mute", "", () => tell("mute", { on: !c.muted })), button("Hang up", "stop", () => tell("hangup")));
}

setInterval(() => {
  if (!cur || closing) return;
  const s = Math.max(0, Math.floor((Date.now() - cur.since) / 1000));
  $("timer").textContent = (cur.status === "ringing" ? "Ringing " : "") + String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
}, 500);

chrome.runtime.onMessage.addListener((m) => { if (m && m.src === "phone" && m.type === "state") render(m.state); });
chrome.runtime.sendMessage({ dst: "phone", type: "getState" }).then(render).catch(() => render(null));
