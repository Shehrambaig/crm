// The pass-off note window: for a pass-off that rings a phone (no call in the extension to hang
// the notes on), and for reading a pass-off again later. The page itself is passoff_widget.js,
// the same file the CRM uses, so the notes look the same in both places.
(async () => {
  const b = await boot();                                   // the CRM's address and the dark setting
  window.PASSOFF_API_BASE = BASE;
  window.PASSOFF_ONLY = new URLSearchParams(location.search).get("id") || "none";
  window.PASSOFF_DARK = !!(b && b.dark);
  // Close: Chrome does not let this page close its own window with window.close(), so the window is removed by its id.
  window.PASSOFF_CLOSE = async () => {
    try { const w = await chrome.windows.getCurrent(); await chrome.windows.remove(w.id); }
    catch (e) { window.close(); }
  };
  const s = document.createElement("script");
  s.src = "passoff_widget.js";
  document.body.appendChild(s);
})();
