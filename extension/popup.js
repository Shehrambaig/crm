const $ = (id) => document.getElementById(id);
const dot = (el, cls) => { el.className = "dot " + cls; };
let base = "";

function render(s) {
  if (!s) { $("who").textContent = "The phone line is starting…"; return; }
  $("who").textContent = s.signedIn ? (s.name || s.identity || "Signed in") : "Not signed in";
  $("avail").checked = !!s.available;
  $("availNote").textContent = s.available ? "Calls from the voice agent can ring you." : "You're away. Nothing will ring.";
  dot($("dLogin"), s.signedIn ? "ok" : "bad"); $("login").hidden = s.signedIn;
  dot($("dNet"), s.online && s.serverOk ? "ok" : "bad");
  dot($("dLine"), s.registered ? "ok" : s.signedIn ? "warn" : ""); $("retry").hidden = s.registered || !s.signedIn;
  dot($("dMic"), s.micOk ? "ok" : "bad"); $("mic").hidden = s.micOk;
  const why = s.error || (!s.registered && s.lineError) || "";
  $("err").hidden = !why; $("err").textContent = why;
  $("ver").textContent = "v" + chrome.runtime.getManifest().version;
  const c = s.call;
  $("call").hidden = !c;
  if (c) $("call").textContent = (c.status === "ringing" ? "Ringing: " : "On a call: ") + ((c.card && c.card.seller) || c.from || "caller");
}

async function load() {
  const boot = await chrome.runtime.sendMessage({ dst: "sw", type: "boot" }).catch(() => null);
  base = (boot && boot.base) || "https://crm.360homeoffers.com";
  await chrome.runtime.sendMessage({ dst: "sw", type: "ensurePhone" }).catch(() => {});
  render(await chrome.runtime.sendMessage({ dst: "phone", type: "getState" }).catch(() => null));
  try {
    const r = await fetch(base + "/api/voice-agent/ext/status", { credentials: "include" });
    if (r.ok) {
      const j = await r.json();
      const others = j.available.filter((a) => a.identity !== j.identity).map((a) => a.name);
      $("team").textContent = others.length ? others.join(", ") : "Nobody else right now.";
    } else $("team").textContent = "Sign in to see the team.";
  } catch (e) { $("team").textContent = "Can't reach the CRM."; }
}

chrome.runtime.onMessage.addListener((m) => { if (m && m.src === "phone" && m.type === "state") render(m.state); });
$("avail").addEventListener("change", (e) => chrome.runtime.sendMessage({ dst: "sw", type: "setAvailable", available: e.target.checked }));
$("login").addEventListener("click", () => chrome.tabs.create({ url: base + "/auth/signin" }));
$("retry").addEventListener("click", () => chrome.runtime.sendMessage({ dst: "phone", type: "refresh" }));
$("mic").addEventListener("click", () => chrome.tabs.create({ url: chrome.runtime.getURL("setup.html") }));
load();
