// Shared by the popup and the call window: small DOM helpers, phone formatting, messaging.
const $ = (id) => document.getElementById(id);

// h("button.go", {onclick}, "Call") -> element. Text is always set as text, never as HTML.
function h(spec, attrs, ...kids) {
  const [tag, ...cls] = spec.split(".");
  const e = document.createElement(tag || "div");
  if (cls.length) e.className = cls.join(" ");
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "text") e.textContent = v;
    else if (k in e && k !== "list") e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) e.append(kid);
  return e;
}

const digits10 = (p) => String(p || "").replace(/\D/g, "").slice(-10);
function fmtPhone(p) {
  const d = digits10(p);
  return d.length === 10 ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : String(p || "");
}
const isPhone = (s) => { const d = String(s || "").replace(/\D/g, ""); return d.length === 10 || (d.length === 11 && d[0] === "1"); };

function ago(iso) {
  const t = new Date(iso).getTime();
  if (!t) return "";
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return "now";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  if (s < 7 * 86400) return Math.floor(s / 86400) + "d";
  return new Date(t).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
// "Today", "Yesterday", or the date: the heading over a day's rows in a list.
function dayLabel(iso) {
  const t = new Date(iso);
  if (!t.getTime()) return "Earlier";
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const n = Math.round((day(new Date()) - day(t)) / 86400000);
  if (n <= 0) return "Today";
  if (n === 1) return "Yesterday";
  return t.toLocaleDateString(undefined, n < 7 ? { weekday: "long", month: "short", day: "numeric" } : { month: "short", day: "numeric", year: t.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}
// List rows with a heading row wherever the day changes. `at` gives a row's time, `row` draws it.
function byDay(items, at, row) {
  const out = []; let last = null;
  for (const x of items) {
    const label = dayLabel(at(x));
    if (label !== last) { out.push(h("li.day", { role: "separator", text: label })); last = label; }
    out.push(row(x));
  }
  return out;
}
// What each answer the voice agent collected is called on the screen (call window and note page).
const LABEL = { decision_maker: "Owner / decision maker", last_inside: "Last inside", importance_now: "How urgent", mortgage_status: "Mortgage",
  on_title: "On title", occupancy: "Occupied / vacant", condition_1_10: "Condition (1-10)", condition_why: "Why that number",
  big_problems: "Big problems", updates: "Updates", motivation: "Why selling", sale_date: "Sale date", total_owed: "Total owed",
  payoff_includes: "Owed includes", months_behind: "Months behind", bankruptcy: "Bankruptcy", email: "Email", property_details: "Beds / baths / size",
  sale_date_record: "Sale date (our record)" };
const nice = (k) => LABEL[k] || k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
// The rows of a pass-off card: the sale date on our record first, then every answer that has a value.
function factRows(card) {
  const rows = Object.entries((card && card.answers) || {}).filter(([, v]) => v !== "" && v != null);
  if (card && card.sale_date) rows.unshift(["sale_date_record", card.sale_date]);   // the seller's own answer is listed as "Sale date"
  return rows;
}
const clock = (secs) => String(Math.floor(secs / 60)).padStart(2, "0") + ":" + String(Math.floor(secs) % 60).padStart(2, "0");

const phone = (type, extra = {}) => chrome.runtime.sendMessage({ dst: "phone", type, ...extra }).catch(() => ({ ok: false, error: "The phone line is starting. Try again in a moment." }));
const worker = (type, extra = {}) => chrome.runtime.sendMessage({ dst: "sw", type, ...extra }).catch(() => null);

let BASE = "https://crm.360homeoffers.com";
// A CRM request from a screen, as {ok, ...body} or {ok:false, error, status}.
async function crm(path, body, method) {
  let r;
  try {
    r = await fetch(BASE + path, body === undefined ? { credentials: "include" }
      : { credentials: "include", method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch (e) { return { ok: false, error: "Can't reach the CRM." }; }
  const j = await r.json().catch(() => ({}));
  if (r.ok && j.ok !== false) return { ok: true, ...j };
  const why = r.status === 401 ? "Sign in to the CRM first." : j.blocked && j.reasons ? "Blocked: " + j.reasons.join("; ") : (typeof j.detail === "string" ? j.detail : j.error) || ("The CRM said " + r.status);
  return { ...j, ok: false, error: why, status: r.status };
}

async function boot() {
  const b = (await worker("boot")) || {};
  BASE = b.base || BASE;
  document.documentElement.classList.toggle("dark", !!b.dark);
  return b;
}
