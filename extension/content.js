// Runs inside web pages (Podio always; other sites only if switched on in Settings). It puts a
// small call button next to phone numbers and shows a slim bar while a call is live. It reads
// nothing else from the page and sends nothing anywhere except the number that was clicked.
(() => {
  if (window.__crmPhone) return;
  window.__crmPhone = true;
  const PHONE = /(?<![\d.\-\/])(?:\+?1[\s.\-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.\-])\d{3}[\s.\-]\d{4}(?![\d\-])|(?<![\d.$#\-\/])[2-9]\d{9}(?![\d.\-])/g;
  const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "INPUT", "SELECT", "OPTION", "CODE", "PRE", "NOSCRIPT", "BUTTON"]);
  const seen = new WeakSet();
  let menu = null, count = 0;

  const ask = (m) => { try { return chrome.runtime.sendMessage({ dst: "sw", ...m }).catch(() => null); } catch (e) { return Promise.resolve({ ok: false, error: "CRM Phone was updated. Reload this page." }); } };
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text) e.textContent = text; return e; };
  function toast(text) { const t = el("div", "crmphone-toast", text); document.documentElement.append(t); setTimeout(() => t.remove(), 6000); }
  function closeMenu() { if (menu) { menu.remove(); menu = null; } }

  function button(number) {
    const b = el("button", "crmphone-btn", "☎");
    b.type = "button"; b.title = "Call or text " + number + " with CRM Phone"; b.setAttribute("aria-label", b.title);
    b.addEventListener("click", (ev) => {
      ev.preventDefault(); ev.stopPropagation(); closeMenu();
      menu = el("div", "crmphone-menu");
      const item = (label, fn) => { const i = el("button", "crmphone-item", label); i.type = "button"; i.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); closeMenu(); fn(); }); return i; };
      menu.append(item("Call " + number, async () => { const r = await ask({ type: "dialRequest", to: number }); if (!r || !r.ok) toast((r && r.error) || "CRM Phone could not start the call."); }),
        item("Text", () => ask({ type: "textRequest", to: number })));
      const box = b.getBoundingClientRect();
      menu.style.top = Math.min(window.innerHeight - 90, box.bottom + 4) + "px"; menu.style.left = Math.min(window.innerWidth - 210, box.left) + "px";
      document.documentElement.append(menu);
    });
    return b;
  }

  function scan(root) {
    if (count > 300 || !root) return;
    for (const a of (root.querySelectorAll ? root.querySelectorAll('a[href^="tel:"]') : [])) {
      if (seen.has(a)) continue; seen.add(a);
      const n = decodeURIComponent(a.getAttribute("href").slice(4)).trim();
      if (n.replace(/\D/g, "").length >= 10) { a.after(button(n)); count++; }
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: (t) => {
      const p = t.parentElement;
      if (!p || seen.has(t) || SKIP.has(p.tagName) || p.isContentEditable || p.closest('a[href^="tel:"], .crmphone-menu, .crmphone-bar, .crmphone-toast')) return NodeFilter.FILTER_REJECT;
      return t.nodeValue.length >= 10 && /\d{3}/.test(t.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
    } });
    const nodes = []; let n;
    while ((n = walker.nextNode())) nodes.push(n);
    for (const t of nodes) {
      seen.add(t);
      PHONE.lastIndex = 0;
      const m = PHONE.exec(t.nodeValue);
      if (!m || count > 300) continue;
      const rest = t.splitText(m.index + m[0].length);          // the button goes right after the number; the rest is checked next
      seen.add(t); t.after(button(m[0].trim())); count++;
      if (rest.nodeValue.length >= 10) { PHONE.lastIndex = 0; if (PHONE.test(rest.nodeValue)) scan(rest.parentNode); else seen.add(rest); }
    }
  }

  // ---- the bar shown while a call is live -----------------------------------------------------
  let bar = null, ui = null, tick = null;
  const phone = (type, extra) => { try { chrome.runtime.sendMessage({ dst: "phone", type, ...(extra || {}) }).catch(() => {}); } catch (e) { /* extension reloaded */ } };
  function drawBar() {
    if (!ui) { if (bar) bar.remove(); bar = null; clearInterval(tick); return; }
    if (!bar) { bar = el("div", "crmphone-bar"); bar.setAttribute("role", "status"); document.documentElement.append(bar);
      clearInterval(tick); tick = setInterval(() => { const c = bar && bar.querySelector(".crmphone-time"); if (c && ui) { const s = Math.max(0, Math.floor((Date.now() - ui.since) / 1000)); c.textContent = String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0"); } }, 1000); }
    bar.replaceChildren();
    const b = (label, fn, cls) => { const x = el("button", "crmphone-item " + (cls || ""), label); x.type = "button"; x.addEventListener("click", fn); return x; };
    bar.append(el("span", "crmphone-who", (ui.status === "ringing" ? "Ringing: " : ui.status === "dialing" ? "Calling: " : ui.held ? "On hold: " : "") + ui.who), el("span", "crmphone-time", ""));
    if (ui.status === "ringing") bar.append(b("Answer", () => phone("answer"), "go"), b("Decline", () => phone("decline"), "stop"));
    else { if (ui.status === "active") bar.append(b(ui.muted ? "Unmute" : "Mute", () => phone("mute", { on: !ui.muted })), b(ui.held ? "Resume" : "Hold", () => phone("hold", { on: !ui.held })));
      bar.append(b("Hang up", () => phone("hangup"), "stop")); }
    bar.append(b("Open", () => ask({ type: "openCall" })));
  }
  try {
    chrome.storage.local.get({ ui: null }).then((s) => { ui = s.ui; drawBar(); });
    chrome.storage.onChanged.addListener((ch, area) => { if (area === "local" && ch.ui) { ui = ch.ui.newValue || null; drawBar(); } });
  } catch (e) { /* extension reloaded: the bar stays off until the page is reloaded */ }

  let pending = null;
  const later = () => { clearTimeout(pending); pending = setTimeout(() => scan(document.body), 900); };
  document.addEventListener("click", closeMenu);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
  window.addEventListener("scroll", closeMenu, true);
  scan(document.body);
  new MutationObserver(later).observe(document.documentElement, { childList: true, subtree: true });
})();
