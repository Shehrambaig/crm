const $ = (id) => document.getElementById(id);
let base = "";

async function check() {
  let mic = false;
  try { mic = (await navigator.permissions.query({ name: "microphone" })).state === "granted"; } catch (e) { /* treated as not allowed */ }
  $("dMic").className = "dot " + (mic ? "ok" : "bad"); $("micText").textContent = mic ? "Allowed" : "Not allowed yet"; $("mic").hidden = mic;
  let signed = false, name = "";
  try {
    const r = await fetch(base + "/api/voice-agent/ext/status", { credentials: "include" });
    if (r.ok) { signed = true; name = (await r.json()).name || ""; }
  } catch (e) { /* shown as not signed in */ }
  $("dLogin").className = "dot " + (signed ? "ok" : "bad"); $("loginText").textContent = signed ? "Signed in as " + name : "Not signed in"; $("login").hidden = signed;
  $("ready").textContent = mic && signed ? "You're set. You can close this tab; the phone icon in the toolbar shows your status." : "Finish both steps above.";
  if (mic && signed) chrome.runtime.sendMessage({ dst: "phone", type: "refresh" }).catch(() => {});
}

$("mic").addEventListener("click", async () => {
  try {
    const s = await navigator.mediaDevices.getUserMedia({ audio: true });
    s.getTracks().forEach((t) => t.stop());
    $("micHelp").hidden = true;
  } catch (e) { $("micHelp").hidden = false; }
  check();
});
$("login").addEventListener("click", () => chrome.tabs.create({ url: base + "/auth/signin" }));
window.addEventListener("focus", check);

(async () => {
  const boot = await chrome.runtime.sendMessage({ dst: "sw", type: "boot" }).catch(() => null);
  base = (boot && boot.base) || "https://crm.360homeoffers.com";
  check();
})();
