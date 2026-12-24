// Problem reports. Loaded first by every page of the extension and by the background worker.
// Anything that goes wrong (an error nobody caught, a request the CRM refused with a server error,
// the phone line failing, a call that could not start) is sent to the CRM with the page, the
// extension version and a short trace, so it can be found and fixed without asking the user what
// they saw. The last 30 are also kept on this computer, for the Settings tab.
// It never sends what is on a web page, a phone number being dialled, or a message's text.
(() => {
  const G = typeof self !== "undefined" ? self : window;
  if (G.crmReport) return;
  const DEFAULT_BASE = "https://crm.360homeoffers.com";
  const PAGE = (() => { try { return (G.location && G.location.pathname || "").split("/").pop() || "worker"; } catch (e) { return "worker"; } })();
  const VERSION = (() => { try { return chrome.runtime.getManifest().version; } catch (e) { return "?"; } })();
  const recent = new Map();            // message -> when it was last sent: the same problem is sent once a minute at most
  let sent = [];                       // times of the last sends: 20 in 10 minutes at most, so a loop cannot flood the CRM
  const clip = (v, n) => String(v == null ? "" : v).slice(0, n);
  // phone numbers and emails are cut out of what is sent: a trace needs neither
  const scrub = (s) => clip(s, 1200).replace(/\+?\d[\d\s().-]{8,}\d/g, "[number]").replace(/[\w.+-]+@[\w-]+\.[\w.]+/g, "[email]");

  async function report(where, error, extra) {
    try {
      const message = scrub((error && error.message) || error || "unknown problem").slice(0, 300);
      const key = where + "|" + message, now = Date.now();
      if (now - (recent.get(key) || 0) < 60000) return false;
      sent = sent.filter((t) => now - t < 600000);
      if (sent.length >= 20) return false;
      recent.set(key, now); sent.push(now);
      const item = { at: new Date(now).toISOString(), where: clip(where, 60), message, page: PAGE, version: VERSION,
        stack: scrub((error && error.stack) || "").split("\n").slice(0, 6).join("\n"),
        extra: extra ? scrub(typeof extra === "string" ? extra : JSON.stringify(extra)).slice(0, 400) : "" };
      try {
        const v = await chrome.storage.local.get({ problems: [] });
        await chrome.storage.local.set({ problems: [item, ...(v.problems || [])].slice(0, 30) });
      } catch (e) { /* the list on this computer is a convenience */ }
      let base = DEFAULT_BASE;
      try { base = ((await chrome.storage.local.get({ base: DEFAULT_BASE })).base || DEFAULT_BASE).replace(/\/$/, ""); } catch (e) { /* default */ }
      await fetch(base + "/api/voice-agent/ext/log", { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item) });
      return true;
    } catch (e) { return false; }      // reporting a problem must never cause one
  }
  G.crmReport = report;
  G.addEventListener("error", (e) => { report("uncaught error", e.error || e.message, (e.filename || "").split("/").pop() + ":" + (e.lineno || 0)); });
  G.addEventListener("unhandledrejection", (e) => { report("unhandled promise", e.reason); });
})();
