// The pass-off note page. One plain script, used in three places with the same look:
//   - inside the CRM (loaded by index.html): a panel on the right that opens when the voice agent
//     passes a seller to the signed-in person
//   - the CRM's history page (window.PASSOFF_PAGE): every recent pass-off
//   - the Chrome extension's note window (window.PASSOFF_ONLY = "<call id>"): one pass-off
// extension/passoff_widget.js is a copy of this file; a test keeps the two identical.
//
// It lives in its own shadow root: the host page's styles cannot change it and it cannot change
// theirs. Everything the server sends is written as text, never as HTML.
(function () {
  "use strict";
  if (window.__passoffWidget) return;                 // loaded twice: keep the first
  var BASE = (window.PASSOFF_API_BASE || "").replace(/\/$/, "");
  var ONLY = window.PASSOFF_ONLY || "";               // the extension: this one pass-off, nothing else
  var PAGE = !!window.PASSOFF_PAGE || !!ONLY;         // fills the window (history page, extension), not a side panel
  var LABEL = { decision_maker: "Decision maker", last_inside: "Last inside", importance_now: "How urgent", mortgage_status: "Mortgage",
    on_title: "On title", occupancy: "Occupancy", condition_1_10: "Condition", condition_why: "Why that number",
    big_problems: "Big problems", updates: "Updates", motivation: "Why selling", sale_date: "Sale date (seller said)", total_owed: "Total owed",
    payoff_includes: "Owed includes", months_behind: "Months behind", bankruptcy: "Bankruptcy", email: "Email", property_details: "Beds / baths / size",
    sale_date_record: "Sale date (our record)", monthly_payment: "Monthly payment" };
  // The answers, grouped the way a specialist reads them. Anything new the voice agent starts collecting lands in "Also noted".
  var GROUPS = [
    ["The people", ["decision_maker", "on_title", "occupancy", "last_inside", "email"]],
    ["The house", ["property_details", "condition_1_10", "condition_why", "big_problems", "updates"]],
    ["The money", ["mortgage_status", "total_owed", "payoff_includes", "monthly_payment", "months_behind", "bankruptcy", "sale_date_record", "sale_date"]],
    ["Why they are selling", ["motivation", "importance_now"]],
  ];
  var STATE = { ringing: ["Ringing the specialist", "wait"], briefing: ["Giving the specialist the summary", "wait"],
    joined: ["On with the specialist", "ok"], not_connected: ["Specialist not reached", "bad"] };
  var BAND = { pass: ["Qualifies", "The numbers leave room for a deal."], borderline: ["Thin deal", "There is little room. Go carefully on price."],
    stop: ["No room", "What is owed leaves no room for an offer."] };
  var CSS = [
    ":host{all:initial}",
    "[hidden]{display:none !important}",              // the panel sets display:flex, which would otherwise beat the hidden attribute: Close did nothing
    "*{box-sizing:border-box;font-family:Geist,system-ui,-apple-system,'Segoe UI',sans-serif}",
    ".panel{--ink:#131a22;--paper:#fff;--soft:#f5f6f8;--line:#e6e8ec;--text:#18212b;--mute:#667085;--ok:#0b7a53;--okbg:#e7f5ee;--warn:#96610a;--warnbg:#fdf2d8;--bad:#b3261e;--badbg:#fdeceb;--blue:#2457d6}",
    ".panel.dark{--paper:#161c24;--soft:#1e2630;--line:#2b3440;--text:#e8ecf1;--mute:#9aa6b4;--okbg:#12392b;--ok:#5ad3a3;--warnbg:#3d2f10;--warn:#f0c264;--badbg:#431b18;--bad:#ff8a80;--blue:#8fb0ff}",
    ".tab{position:fixed;right:0;top:38%;z-index:2147483000;background:#131a22;color:#fff;border:0;border-radius:12px 0 0 12px;padding:14px 10px;",
    "  font-size:13px;font-weight:600;letter-spacing:.01em;cursor:pointer;writing-mode:vertical-rl;box-shadow:0 4px 16px rgba(0,0,0,.28)}",
    ".tab.new{background:#0b7a53}",
    ".tab:focus-visible,button:focus-visible,textarea:focus-visible{outline:2px solid #2457d6;outline-offset:2px}",
    ".panel{position:fixed;right:0;top:0;bottom:0;width:440px;max-width:100vw;z-index:2147483001;background:var(--soft);color:var(--text);",
    "  box-shadow:-10px 0 40px rgba(16,24,40,.22);display:flex;flex-direction:column;font-size:14px;line-height:1.45}",
    ".panel.page{position:static;width:auto;max-width:720px;margin:0 auto;box-shadow:none;min-height:100vh}",
    ".panel.only{max-width:none}",
    // header
    ".head{background:var(--ink);color:#fff;padding:18px 20px 20px;position:relative}",
    ".eyebrow{font-size:11px;font-weight:600;letter-spacing:.09em;text-transform:uppercase;color:#93a1b3;padding-right:76px}",
    ".who{font-size:26px;font-weight:700;letter-spacing:-.01em;margin-top:6px;line-height:1.15;overflow-wrap:anywhere}",
    ".addr{color:#c9d2dd;margin-top:4px;font-size:14px}",
    ".chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}",
    ".chip{display:inline-flex;align-items:center;gap:7px;border-radius:999px;padding:5px 11px;font-size:12.5px;font-weight:600;background:rgba(255,255,255,.1);color:#fff}",
    ".chip .dot{width:8px;height:8px;border-radius:50%;background:#93a1b3;flex:none}",
    ".chip.ok{background:rgba(52,199,140,.18)}.chip.ok .dot{background:#34c78c}",
    ".chip.wait{background:rgba(245,190,80,.18)}.chip.wait .dot{background:#f5be50;animation:pulse 1.2s ease-in-out infinite}",
    ".chip.bad{background:rgba(255,120,110,.2)}.chip.bad .dot{background:#ff786e}",
    "@keyframes pulse{0%,100%{opacity:1}50%{opacity:.25}}",
    "@media (prefers-reduced-motion:reduce){.chip.wait .dot{animation:none}}",
    ".x{position:absolute;right:14px;top:14px;background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.22);color:#fff;border-radius:8px;padding:5px 11px;cursor:pointer;font-size:12.5px;font-weight:600}",
    ".x:hover{background:rgba(255,255,255,.16)}",
    ".err{background:var(--badbg);color:var(--bad);padding:10px 20px;font-size:13px;font-weight:500}",
    ".body{flex:1;overflow:auto;padding:16px 16px 28px;display:flex;flex-direction:column;gap:12px}",
    ".card{background:var(--paper);border:1px solid var(--line);border-radius:14px;padding:14px 16px}",
    "h2{font-size:11px;letter-spacing:.09em;text-transform:uppercase;color:var(--mute);margin:0 0 10px;font-weight:600}",
    // the deal check
    ".verdict{border-radius:14px;padding:16px;border:1px solid transparent}",
    ".verdict.pass{background:var(--okbg);color:var(--ok);border-color:rgba(11,122,83,.18)}",
    ".verdict.borderline{background:var(--warnbg);color:var(--warn);border-color:rgba(150,97,10,.2)}",
    ".verdict.stop{background:var(--badbg);color:var(--bad);border-color:rgba(179,38,30,.18)}",
    ".verdict .vt{display:flex;align-items:baseline;justify-content:space-between;gap:10px}",
    ".verdict .big{font-size:22px;font-weight:700;letter-spacing:-.01em}",
    ".verdict .pct{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}",
    ".verdict .sub{font-size:13px;margin-top:2px;opacity:.9}",
    ".meter{position:relative;height:8px;border-radius:999px;background:rgba(0,0,0,.1);margin:14px 0 6px}",
    ".panel.dark .meter{background:rgba(255,255,255,.14)}",
    ".meter i{position:absolute;left:0;top:0;bottom:0;border-radius:999px;background:currentColor}",
    ".meter b{position:absolute;top:-4px;bottom:-4px;width:2px;background:currentColor;opacity:.55}",
    ".scale{display:flex;justify-content:space-between;font-size:11.5px;opacity:.85}",
    ".offer{margin-top:12px;padding-top:12px;border-top:1px solid rgba(0,0,0,.09);display:flex;justify-content:space-between;gap:10px;font-size:13px}",
    ".panel.dark .offer{border-top-color:rgba(255,255,255,.14)}",
    ".offer strong{font-size:15px;font-variant-numeric:tabular-nums}",
    "details{margin-top:10px;font-size:12.5px}summary{cursor:pointer;font-weight:600}details div{margin-top:6px;opacity:.9;overflow-wrap:anywhere}",
    // the numbers at a glance
    ".tiles{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}",
    ".tile{background:var(--paper);border:1px solid var(--line);border-radius:14px;padding:12px 14px;min-width:0}",
    ".tile .l{font-size:11px;letter-spacing:.07em;text-transform:uppercase;color:var(--mute);font-weight:600}",
    ".tile .v{font-size:20px;font-weight:700;margin-top:4px;letter-spacing:-.01em;font-variant-numeric:tabular-nums;overflow-wrap:anywhere;line-height:1.2}",
    ".tile .v small{font-size:13px;font-weight:500;color:var(--mute)}",
    // grouped answers
    ".f{display:grid;grid-template-columns:38% 62%;padding:8px 0;border-top:1px solid var(--line)}.f:first-of-type{border-top:0;padding-top:0}.f:last-child{padding-bottom:0}",
    "dl{margin:0}dt{color:var(--mute);padding-right:12px;font-size:13px}dd{margin:0;overflow-wrap:anywhere;font-weight:500}",
    // the transfer, as a timeline
    "ol{list-style:none;margin:0;padding:0}",
    "ol li{position:relative;padding:0 0 14px 24px;display:flex;justify-content:space-between;gap:12px;font-size:13.5px}",
    "ol li:last-child{padding-bottom:0}",
    "ol li::before{content:'';position:absolute;left:3px;top:4px;width:10px;height:10px;border-radius:50%;background:var(--ok)}",
    "ol li::after{content:'';position:absolute;left:7.5px;top:17px;bottom:-1px;width:1.5px;background:var(--line)}",
    "ol li:last-child::after{display:none}",
    "ol li.bad::before{background:var(--bad)}ol li.bad .t{color:var(--bad);font-weight:600}",
    "ol li.now::before{background:#f5be50;box-shadow:0 0 0 4px rgba(245,190,80,.25)}",
    "ol li .time{flex:none;color:var(--mute);font-size:12px;font-variant-numeric:tabular-nums}",
    // notes
    ".note{background:var(--soft);border-radius:12px;padding:10px 12px;margin-bottom:8px;white-space:pre-wrap;overflow-wrap:anywhere}",
    ".note .by{font-size:12px;color:var(--mute);margin-top:4px;white-space:normal}",
    ".small{font-size:12.5px;color:var(--mute)}",
    "textarea{width:100%;border:1px solid var(--line);border-radius:12px;padding:10px 12px;font-size:14px;line-height:1.4;resize:vertical;color:var(--text);background:var(--paper);min-height:76px}",
    "textarea:focus{border-color:var(--blue)}",
    ".row{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:8px}",
    ".btn{background:var(--ink);color:#fff;border:0;border-radius:10px;padding:9px 16px;font-size:13.5px;font-weight:600;cursor:pointer}.btn:hover{opacity:.9}.btn:disabled{opacity:.5;cursor:default}",
    ".panel.dark .btn{background:#e8ecf1;color:#131a22}",
    ".list button{display:flex;justify-content:space-between;gap:12px;width:100%;text-align:left;background:transparent;border:0;border-top:1px solid var(--line);padding:10px 0;cursor:pointer;font-size:13.5px;color:var(--text)}",
    ".list button:first-child{border-top:0;padding-top:0}.list button:last-child{padding-bottom:0}",
    ".list .n{font-weight:600}.list .a{color:var(--mute);font-size:12.5px}.list .cur .n{color:var(--blue)}.list .r{flex:none;text-align:right;color:var(--mute);font-size:12px}",
    ".list .mine{color:var(--ok);font-weight:600}",
    ".empty{color:var(--mute);padding:6px 0}",
  ].join("\n");

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function add(parent) { for (var i = 1; i < arguments.length; i++) if (arguments[i]) parent.appendChild(arguments[i]); return parent; }
  function when(secs, withSeconds) {
    if (!secs) return "";
    var d = new Date(secs * 1000), today = new Date().toDateString() === d.toDateString();
    var o = { hour: "numeric", minute: "2-digit" }; if (withSeconds) o.second = "2-digit";
    return (today ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + ", ") + d.toLocaleTimeString(undefined, o);
  }
  function nice(k) { return LABEL[k] || k.replace(/_/g, " ").replace(/^./, function (c) { return c.toUpperCase(); }); }
  function phone(p) { var d = String(p || "").replace(/\D/g, "").slice(-10); return d.length === 10 ? "(" + d.slice(0, 3) + ") " + d.slice(3, 6) + "-" + d.slice(6) : String(p || ""); }
  // "148000", "148,000", "148k" -> "$148,000". Anything that is not plainly an amount is shown as the seller said it.
  function money(v) {
    var m = String(v == null ? "" : v).trim().toLowerCase().replace(/[$,]/g, "").match(/^(?:about |around |roughly )?(\d+(?:\.\d+)?)\s*(k|thousand)?$/);
    if (!m) return String(v == null ? "" : v);
    var n = parseFloat(m[1]) * (m[2] ? 1000 : 1);
    return n >= 1000 ? "$" + Math.round(n).toLocaleString("en-US") : String(v);
  }
  // The deal check's own line, read for the two figures worth drawing: the share and the offer range.
  function checkNumbers(note) {
    var s = String(note || ""), share = s.match(/=\s*(\d{1,3})%\s*of sell price/i), range = s.match(/offer range\s*(\$[\d,]+)\s*-\s*(\$[\d,]+)/i);
    return { share: share ? Math.min(999, parseInt(share[1], 10)) : null, range: range ? [range[1], range[2]] : null };
  }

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
  var panel = el("div", "panel" + (PAGE ? " page" : "") + (ONLY ? " only" : "") + (window.PASSOFF_DARK ? " dark" : ""));
  panel.setAttribute("role", PAGE ? "main" : "dialog"); panel.setAttribute("aria-label", "Pass-off notes"); panel.hidden = !PAGE;
  root.appendChild(tab); root.appendChild(panel);

  var S = { current: null, openId: "", rec: null, draft: "", msg: "", err: "", misses: 0, saving: false, list: null, pollTimer: null, recTimer: null, stopped: 0, why: false };
  var seenKey = "passoffSeen";
  function seen() { try { return sessionStorage.getItem(seenKey) || ""; } catch (e) { return ""; } }
  function markSeen(id) { try { sessionStorage.setItem(seenKey, id); } catch (e) { /* private mode: it just opens again */ } }

  function verdictCard(d) {
    var names = BAND[d.band]; if (!names) return null;
    var nums = checkNumbers(d.note), box = el("div", "verdict " + d.band);
    var top = el("div", "vt"); add(top, el("div", "big", names[0]), nums.share != null ? el("div", "pct", nums.share + "%") : null);
    add(box, top, el("div", "sub", nums.share != null ? "What is owed, repairs and our costs come to " + nums.share + "% of the sell price." : names[1]));
    if (nums.share != null) {                       // the bar runs to 125% (above that there is no room); the tick is the 90% line a normal deal stays under
      var meter = el("div", "meter"), fill = el("i"), tick = el("b");
      fill.style.width = Math.min(100, nums.share / 1.25) + "%"; tick.style.left = (90 / 1.25) + "%";
      meter.setAttribute("role", "img"); meter.setAttribute("aria-label", nums.share + "% of the sell price; a normal deal stays under 90%");
      add(meter, fill, tick);
      var scale = el("div", "scale"); add(scale, el("span", null, "0%"), el("span", null, "Normal deal: under 90%"), el("span", null, "125%"));
      add(box, meter, scale);
    }
    if (nums.range) { var off = el("div", "offer"); add(off, el("span", null, "Offer range"), el("strong", null, nums.range[0] + " to " + nums.range[1])); box.appendChild(off); }
    if (d.note) {
      var det = el("details"); det.open = S.why; det.addEventListener("toggle", function () { S.why = det.open; });
      add(det, el("summary", null, "How this was worked out"), el("div", null, d.note)); box.appendChild(det);
    }
    return box;
  }
  function tiles(c) {
    var a = c.answers || {}, out = [];
    if (a.total_owed) out.push(["Total owed", money(a.total_owed), ""]);
    if (a.condition_1_10) out.push(["Condition", a.condition_1_10, /^\d+(\.\d+)?$/.test(String(a.condition_1_10).trim()) ? " / 10" : ""]);
    if (a.months_behind) out.push(["Months behind", a.months_behind, ""]);
    var sale = c.sale_date || a.sale_date; if (sale) out.push(["Sale date", sale, ""]);
    if (!out.length) return null;
    var grid = el("div", "tiles");
    out.forEach(function (t) { var tile = el("div", "tile"), v = el("div", "v", t[1]); if (t[2]) v.appendChild(el("small", null, t[2])); add(tile, el("div", "l", t[0]), v); grid.appendChild(tile); });
    return grid;
  }
  function groups(c) {
    var a = {}, src = c.answers || {}, k, used = {}, out = [];
    for (k in src) if (src[k] !== "" && src[k] != null) a[k] = src[k];
    if (c.sale_date) a.sale_date_record = c.sale_date;
    if (a.total_owed) a.total_owed = money(a.total_owed);
    if (a.condition_1_10 && /^\d+(\.\d+)?$/.test(String(a.condition_1_10).trim())) a.condition_1_10 = a.condition_1_10 + " out of 10";
    var sets = GROUPS.map(function (g) { return [g[0], g[1].filter(function (key) { used[key] = 1; return key in a; })]; });
    sets.push(["Also noted", Object.keys(a).filter(function (key) { return !used[key]; })]);
    sets.forEach(function (g) {
      if (!g[1].length) return;
      var card = el("div", "card"), dl = el("dl"); card.appendChild(el("h2", null, g[0]));
      g[1].forEach(function (key) { var f = el("div", "f"); add(f, el("dt", null, nice(key)), el("dd", null, a[key])); dl.appendChild(f); });
      card.appendChild(dl); out.push(card);
    });
    return out;
  }

  function draw() {
    tab.hidden = PAGE || !S.current || !panel.hidden;
    if (S.current) { tab.textContent = "Pass-off: " + ((S.current.card && S.current.card.seller) || "notes"); tab.className = "tab" + (S.current.state === "joined" || S.current.state === "not_connected" ? "" : " new"); }
    if (panel.hidden) return;
    var keepFocus = root.activeElement && root.activeElement.tagName === "TEXTAREA";
    var scroller = panel.querySelector(".body"), scrollTop = scroller ? scroller.scrollTop : 0;
    var p = S.rec, kids = [];
    var head = el("div", "head");
    if (!PAGE || ONLY) { var x = el("button", "x", "Close"); x.type = "button"; x.addEventListener("click", close); head.appendChild(x); }
    if (p) {
      var card = p.card || {};
      head.appendChild(el("div", "eyebrow", "Pass-off from " + (card.agent || "the voice agent") + (p.at ? " · " + when(p.at) : "")));
      head.appendChild(el("div", "who", card.seller || "Seller"));
      if (card.address) head.appendChild(el("div", "addr", card.address));
      var chips = el("div", "chips"), st = STATE[p.state];
      if (st) { var chip = el("span", "chip " + st[1]); add(chip, el("span", "dot"), el("span", null, st[0])); chips.appendChild(chip); }
      if (card.phone) chips.appendChild(el("span", "chip", phone(card.phone)));
      if (p.to_phone) chips.appendChild(el("span", "chip", "Rang the phone ending " + p.to_phone.replace("…", "")));
      head.appendChild(chips);
    } else {
      head.appendChild(el("div", "eyebrow", "Voice agent"));
      head.appendChild(el("div", "who", "Pass-offs"));
    }
    kids.push(head);
    if (S.err) kids.push(el("div", "err", S.err));
    var body = el("div", "body");
    if (p) {
      var c = p.card || {};
      if (c.decision) add(body, verdictCard(c.decision));
      add(body, tiles(c));
      groups(c).forEach(function (g) { body.appendChild(g); });
      if ((p.steps || []).length) {
        var tc = el("div", "card"), ol = el("ol"); tc.appendChild(el("h2", null, "The transfer"));
        var live = p.state === "ringing" || p.state === "briefing";
        p.steps.forEach(function (s, i) {
          var li = el("li", s.bad ? "bad" : (live && i === p.steps.length - 1 ? "now" : ""));
          add(li, el("span", "t", s.text + (s.error ? " (" + s.error + ")" : "")), el("span", "time", when(s.at, true))); ol.appendChild(li);
        });
        tc.appendChild(ol); body.appendChild(tc);
      }
      var nc = el("div", "card"); nc.appendChild(el("h2", null, "Notes"));
      if ((p.notes || []).length) p.notes.forEach(function (n) { var b = el("div", "note"); add(b, el("div", null, n.text), el("div", "by", [n.by, when(n.at)].filter(Boolean).join(" · "))); nc.appendChild(b); });
      else nc.appendChild(el("div", "small", "No notes yet."));
      var ta = el("textarea"); ta.rows = 3; ta.placeholder = "Add a note…"; ta.setAttribute("aria-label", "Add a note"); ta.value = S.draft; ta.style.marginTop = "8px";
      ta.addEventListener("input", function () { S.draft = ta.value; });
      nc.appendChild(ta);
      var row = el("div", "row"); row.appendChild(el("span", "small", S.msg));
      var save = el("button", "btn", S.saving ? "Saving…" : "Save note"); save.type = "button"; save.disabled = S.saving; save.addEventListener("click", saveNote);
      row.appendChild(save); nc.appendChild(row); body.appendChild(nc);
    } else if (S.openId) {
      body.appendChild(el("div", "empty", S.err ? "" : "Loading…"));
    }
    if (S.list && !ONLY) {
      var lc = el("div", "card"), list = el("div", "list"); lc.appendChild(el("h2", null, "Recent pass-offs"));
      if (!S.list.length) list.appendChild(el("div", "empty", "No pass-offs yet. When the voice agent passes a seller to a specialist, the notes appear here."));
      S.list.forEach(function (r) {
        var b = el("button", r.id === S.openId ? "cur" : ""), left = el("span"), right = el("span", "r");
        add(left, el("div", "n", (r.card && r.card.seller) || "Seller"), el("div", "a", (r.card && r.card.address) || ""));
        add(right, el("div", null, when(r.at)), r.mine ? el("div", "mine", "passed to you") : null);
        b.type = "button"; add(b, left, right); b.addEventListener("click", function () { open(r.id); });
        list.appendChild(b);
      });
      lc.appendChild(list); body.appendChild(lc);
    }
    kids.push(body);
    panel.replaceChildren.apply(panel, kids);
    body.scrollTop = scrollTop;                       // a refresh must not jump the page someone is reading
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
    if (ONLY) return Promise.resolve();
    return api("/api/voice-agent/passoffs").then(function (r) { if (r.ok) { S.list = r.passoffs || []; draw(); } });
  }
  function open(id) {
    if (id !== S.openId) { S.rec = (S.current && S.current.id === id) ? S.current : null; S.draft = ""; S.msg = ""; S.err = ""; S.misses = 0; S.why = false; }
    S.openId = id; panel.hidden = false;
    clearInterval(S.recTimer); S.recTimer = setInterval(loadRec, 3000);
    draw(); loadRec(); loadList();
  }
  function close() {
    if (S.draft.trim() && !window.confirm("The note you typed is not saved. Close anyway?")) return;
    if (ONLY) { (window.PASSOFF_CLOSE || function () { window.close(); })(); return; }   // Chrome ignores window.close() in an extension window it opened itself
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
    if (ONLY) { open(ONLY); }
    else if (PAGE) {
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
