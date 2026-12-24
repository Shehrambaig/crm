// The pass-off note page inside the CRM. One plain script, loaded by the CRM's index.html, so it
// works with whichever build of the CRM screens is live. It asks the CRM every 5 seconds whether
// a pass-off from the voice agent was passed to the signed-in person, and opens a panel on the
// right with what the voice agent collected, how the transfer is going, and the notes.
//
// It lives in its own shadow root: the CRM's styles cannot change it and it cannot change theirs.
// Everything the server sends is written as text, never as HTML.
(function () {
  "use strict";
  if (window.__passoffWidget) return;                 // loaded twice: keep the first
  var BASE = (window.PASSOFF_API_BASE || "").replace(/\/$/, "");
  var PAGE = !!window.PASSOFF_PAGE;                   // the full-page version (history), not the side panel
  var LABEL = { decision_maker: "Owner / decision maker", last_inside: "Last inside", importance_now: "How urgent", mortgage_status: "Mortgage",
    on_title: "On title", occupancy: "Occupied / vacant", condition_1_10: "Condition (1-10)", condition_why: "Why that number",
    big_problems: "Big problems", updates: "Updates", motivation: "Why selling", sale_date: "Sale date", total_owed: "Total owed",
    payoff_includes: "Owed includes", months_behind: "Months behind", bankruptcy: "Bankruptcy", email: "Email", property_details: "Beds / baths / size",
    sale_date_record: "Sale date (our record)" };
  var STATE = { ringing: "Ringing the specialist…", briefing: "The voice agent is giving the summary…",
    joined: "The seller is on with the specialist.", not_connected: "The specialist was not reached. The voice agent stayed with the seller." };
  var BAND = { pass: "Qualifies", borderline: "Thin deal", stop: "No room" };
  var CSS = [
    ":host{all:initial}",
    "*{box-sizing:border-box;font-family:Geist,system-ui,-apple-system,'Segoe UI',sans-serif}",
    ".tab{position:fixed;right:0;top:40%;z-index:2147483000;background:#1c2630;color:#fff;border:0;border-radius:10px 0 0 10px;padding:12px 10px;",
    "  font-size:13px;font-weight:600;cursor:pointer;writing-mode:vertical-rl;box-shadow:0 2px 10px rgba(0,0,0,.25)}",
    ".tab.new{background:#0b7a53}",
    ".tab:focus-visible,button:focus-visible,textarea:focus-visible,a:focus-visible{outline:2px solid #2563eb;outline-offset:2px}",
    ".panel{position:fixed;right:0;top:0;bottom:0;width:400px;max-width:100vw;z-index:2147483001;background:#fff;color:#111827;",
    "  box-shadow:-6px 0 24px rgba(0,0,0,.18);display:flex;flex-direction:column;font-size:14px;line-height:1.4}",
    ".panel.page{position:static;width:auto;max-width:760px;margin:0 auto;box-shadow:none;min-height:100vh}",
    ".head{background:#1c2630;color:#fff;padding:16px;position:relative}.head .k{padding-right:70px}",
    ".head .k{font-size:12px;color:#aab4bf}.head .who{font-size:20px;font-weight:700;margin-top:2px}.head .addr{color:#cbd5e1;margin-top:2px}",
    ".head .st{margin-top:8px;font-size:13px}",
    ".x{position:absolute;right:10px;top:10px;background:transparent;border:1px solid #475569;color:#fff;border-radius:8px;padding:4px 10px;cursor:pointer;font-size:13px}",
    ".body{flex:1;overflow:auto;padding:14px 16px}",
    "h2{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#6b7280;margin:16px 0 6px;font-weight:600}",
    ".band{display:inline-block;border-radius:6px;padding:2px 8px;font-size:12px;font-weight:600}",
    ".band.pass{background:#e3f4ec;color:#11613f}.band.borderline{background:#fff3d6;color:#8a5a00}.band.stop{background:#fdecea;color:#a3281c}",
    ".small{font-size:12px;color:#6b7280}",
    "dl{margin:0}.f{display:grid;grid-template-columns:42% 58%;padding:6px 0;border-bottom:1px solid #e5e7eb}dt{color:#6b7280;padding-right:10px}dd{margin:0;overflow-wrap:anywhere}",
    "ol{list-style:none;margin:0;padding:0}ol li{display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-bottom:1px solid #e5e7eb;font-size:13px}",
    "ol li.bad span:first-child{color:#a3281c;font-weight:600}ol li span:last-child{flex:none}",
    ".note{padding:6px 0;border-bottom:1px solid #e5e7eb;white-space:pre-wrap;overflow-wrap:anywhere}",
    "textarea{width:100%;margin-top:8px;border:1px solid #d1d5db;border-radius:8px;padding:8px;font-size:14px;resize:vertical;color:#111827;background:#fff}",
    ".row{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:6px}",
    ".btn{background:#1c2630;color:#fff;border:0;border-radius:8px;padding:8px 14px;font-size:13px;font-weight:600;cursor:pointer}.btn:disabled{opacity:.5;cursor:default}",
    ".err{background:#fdecea;color:#a3281c;padding:8px 16px;font-size:13px}",
    ".list button{display:block;width:100%;text-align:left;background:#fff;border:0;border-bottom:1px solid #e5e7eb;padding:8px 0;cursor:pointer;font-size:13px;color:#111827}",
    ".list button.cur{font-weight:700}.empty{color:#6b7280;padding:20px 0}",
  ].join("\n");

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function when(secs) {
    if (!secs) return "";
    var d = new Date(secs * 1000), today = new Date().toDateString() === d.toDateString();
    return (today ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + ", ") + d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  }
  function nice(k) { return LABEL[k] || k.replace(/_/g, " ").replace(/^./, function (c) { return c.toUpperCase(); }); }
  function phone(p) { var d = String(p || "").replace(/\D/g, "").slice(-10); return d.length === 10 ? "(" + d.slice(0, 3) + ") " + d.slice(3, 6) + "-" + d.slice(6) : String(p || ""); }

  // {ok, ...body} or {ok:false, status, error}. Never throws.
  function api(path, body) {
    var opts = { credentials: "include" };
    if (body !== undefined) { opts.method = "POST"; opts.headers = { "Content-Type": "application/json" }; opts.body = JSON.stringify(body); }
    return fetch(BASE + path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (r.ok) { j.ok = true; return j; }
        return { ok: false, status: r.status, error: r.status === 401 ? "Sign in to the CRM first." : (typeof j.detail === "string" ? j.detail : "The CRM said " + r.status + ".") };
      });
    }).catch(function () { return { ok: false, status: 0, error: "Can't reach the CRM." }; });
  }

  var host = el("div");
  host.id = "passoff-widget";
  var root = host.attachShadow({ mode: "open" });
  root.appendChild(el("style", null, CSS));
  var tab = el("button", "tab", "Pass-off notes");
  tab.type = "button"; tab.hidden = true;
  var panel = el("div", "panel" + (PAGE ? " page" : ""));
  panel.setAttribute("role", PAGE ? "main" : "dialog"); panel.setAttribute("aria-label", "Pass-off notes"); panel.hidden = !PAGE;
  root.appendChild(tab); root.appendChild(panel);

  var S = { current: null, openId: "", rec: null, draft: "", msg: "", err: "", misses: 0, saving: false, list: null, pollTimer: null, recTimer: null, stopped: 0 };
  var seenKey = "passoffSeen";
  function seen() { try { return sessionStorage.getItem(seenKey) || ""; } catch (e) { return ""; } }
  function markSeen(id) { try { sessionStorage.setItem(seenKey, id); } catch (e) { /* private mode: it just opens again */ } }

  function draw() {
    tab.hidden = PAGE || !S.current || !panel.hidden;
    if (S.current) { tab.textContent = "Pass-off: " + ((S.current.card && S.current.card.seller) || "notes"); tab.className = "tab" + (S.current.state === "joined" || S.current.state === "not_connected" ? "" : " new"); }
    if (panel.hidden) return;
    var keepFocus = root.activeElement && root.activeElement.tagName === "TEXTAREA";
    var p = S.rec, kids = [];
    var head = el("div", "head");
    if (!PAGE) { var x = el("button", "x", "Close"); x.type = "button"; x.addEventListener("click", close); head.appendChild(x); }
    if (p) {
      var card = p.card || {};
      head.appendChild(el("div", "k", "Pass-off from " + (card.agent || "the voice agent") + (p.to_phone ? " to the phone ending " + p.to_phone.replace("…", "") : "") + (p.at ? " · " + when(p.at) : "")));
      head.appendChild(el("div", "who", card.seller || "Seller"));
      head.appendChild(el("div", "addr", [card.address, phone(card.phone)].filter(Boolean).join(" · ")));
      head.appendChild(el("div", "st", STATE[p.state] || ""));
    } else {
      head.appendChild(el("div", "k", "Voice agent"));
      head.appendChild(el("div", "who", "Pass-offs"));
    }
    kids.push(head);
    if (S.err) kids.push(el("div", "err", S.err));
    var body = el("div", "body");
    if (p) {
      var c = p.card || {}, d = c.decision;
      if (d) { body.appendChild(el("span", "band " + d.band, BAND[d.band] || d.band)); body.appendChild(el("div", "small", d.note || "")); }
      var rows = Object.keys(c.answers || {}).filter(function (k) { return c.answers[k] !== "" && c.answers[k] != null; }).map(function (k) { return [k, c.answers[k]]; });
      if (c.sale_date) rows.unshift(["sale_date_record", c.sale_date]);
      if (rows.length) {
        body.appendChild(el("h2", null, "What the voice agent collected"));
        var dl = el("dl");
        rows.forEach(function (r) { var f = el("div", "f"); f.appendChild(el("dt", null, nice(r[0]))); f.appendChild(el("dd", null, r[1])); dl.appendChild(f); });
        body.appendChild(dl);
      }
      if ((p.steps || []).length) {
        body.appendChild(el("h2", null, "The transfer"));
        var ol = el("ol");
        p.steps.forEach(function (s) { var li = el("li", s.bad ? "bad" : ""); li.appendChild(el("span", null, s.text + (s.error ? " (" + s.error + ")" : ""))); li.appendChild(el("span", "small", when(s.at))); ol.appendChild(li); });
        body.appendChild(ol);
      }
      body.appendChild(el("h2", null, "Notes"));
      if ((p.notes || []).length) p.notes.forEach(function (n) { var b = el("div", "note"); b.appendChild(el("div", null, n.text)); b.appendChild(el("div", "small", [n.by, when(n.at)].filter(Boolean).join(" · "))); body.appendChild(b); });
      else body.appendChild(el("div", "small", "No notes yet."));
      var ta = el("textarea"); ta.rows = 3; ta.placeholder = "Add a note…"; ta.setAttribute("aria-label", "Add a note"); ta.value = S.draft;
      ta.addEventListener("input", function () { S.draft = ta.value; });
      body.appendChild(ta);
      var row = el("div", "row"); row.appendChild(el("span", "small", S.msg));
      var save = el("button", "btn", S.saving ? "Saving…" : "Save note"); save.type = "button"; save.disabled = S.saving; save.addEventListener("click", saveNote);
      row.appendChild(save); body.appendChild(row);
    } else if (S.openId) {
      body.appendChild(el("div", "empty", S.err ? "" : "Loading…"));
    }
    if (S.list) {
      body.appendChild(el("h2", null, "Recent pass-offs"));
      var list = el("div", "list");
      if (!S.list.length) list.appendChild(el("div", "empty", "No pass-offs yet. When the voice agent passes a seller to a specialist, the notes appear here."));
      S.list.forEach(function (r) {
        var b = el("button", r.id === S.openId ? "cur" : "", ((r.card && r.card.seller) || "Seller") + " · " + ((r.card && r.card.address) || "") + " · " + when(r.at) + (r.mine ? " · passed to you" : ""));
        b.type = "button"; b.addEventListener("click", function () { open(r.id); });
        list.appendChild(b);
      });
      body.appendChild(list);
    }
    kids.push(body);
    panel.replaceChildren.apply(panel, kids);
    if (keepFocus) { var t = panel.querySelector("textarea"); if (t) { t.focus(); t.setSelectionRange(t.value.length, t.value.length); } }
  }

  function loadRec() {
    if (!S.openId) return Promise.resolve();
    var id = S.openId;
    return api("/api/voice-agent/passoffs/" + encodeURIComponent(id)).then(function (r) {
      if (id !== S.openId) return;                     // another one was opened meanwhile
      if (r.ok) { S.misses = 0; S.err = ""; S.rec = r; }
      else if (r.status === 404) { S.err = "This pass-off is no longer available."; S.rec = null; }
      else if (++S.misses >= 2) S.err = r.error + (S.rec ? " Showing the last copy." : "");
      draw();
    });
  }
  function loadList() {
    return api("/api/voice-agent/passoffs").then(function (r) { if (r.ok) { S.list = r.passoffs || []; draw(); } });
  }
  function open(id) {
    if (id !== S.openId) { S.rec = (S.current && S.current.id === id) ? S.current : null; S.draft = ""; S.msg = ""; S.err = ""; S.misses = 0; }
    S.openId = id; panel.hidden = false;
    clearInterval(S.recTimer); S.recTimer = setInterval(loadRec, 3000);
    draw(); loadRec(); loadList();
  }
  function close() {
    if (S.draft.trim() && !window.confirm("The note you typed is not saved. Close anyway?")) return;
    panel.hidden = true; S.draft = ""; clearInterval(S.recTimer); draw(); tab.focus();
  }
  function saveNote() {
    var text = S.draft.trim();
    if (!text) { S.msg = "The note is empty."; return draw(); }
    if (S.saving) return;
    S.saving = true; S.msg = ""; draw();
    api("/api/voice-agent/passoffs/" + encodeURIComponent(S.openId) + "/note", { text: text }).then(function (r) {
      S.saving = false;
      if (r.ok) { S.draft = ""; S.msg = "Saved."; if (S.rec) S.rec.notes = r.notes || S.rec.notes; }
      else S.msg = r.error || "The note was not saved.";          // what was typed stays in the box
      draw();
    });
  }
  function poll() {
    if (document.visibilityState === "hidden" || Date.now() < S.stopped) return;
    api("/api/voice-agent/passoffs/current").then(function (r) {
      if (!r.ok) { if (r.status === 401 || r.status === 404) S.stopped = Date.now() + 60000; return; }   // signed out, or an older CRM: look again in a minute
      S.current = r.passoff || null;
      if (S.current && S.current.id !== seen()) { markSeen(S.current.id); if (panel.hidden || !S.draft.trim()) open(S.current.id); }
      draw();
    });
  }

  tab.addEventListener("click", function () { if (S.current) open(S.current.id); });
  function start() {
    (document.body || document.documentElement).appendChild(host);
    if (PAGE) {
      var id = new URLSearchParams(location.search).get("id") || "";
      loadList().then(function () { if (id) open(id); else if (S.list && S.list.length) open(S.list[0].id); else draw(); });
      draw();
    } else {
      poll(); S.pollTimer = setInterval(poll, 5000);
      document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") poll(); });
    }
  }
  window.__passoffWidget = { open: open, close: close, state: S, root: root };
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
