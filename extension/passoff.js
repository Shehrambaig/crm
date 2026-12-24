// The pass-off note page, on its own: for a pass-off that rings a phone (no call in the extension to
// hang the notes on), and for reading a pass-off again later. It shows what the CRM's page shows:
// the seller, what the voice agent collected, how the transfer went, and the notes saved on it.
const STATE_TEXT = { ringing: "Ringing the specialist…", briefing: "The voice agent is giving the summary…",
  joined: "The seller is on with the specialist.", not_connected: "The specialist was not reached. The voice agent stayed with the seller." };
const id = new URLSearchParams(location.search).get("id") || "";
let noteDirty = false, timer = null, misses = 0;

const say = (text) => { $("notice").hidden = !text; $("notice").textContent = text || ""; };
const at = (secs) => secs ? new Date(secs * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" }) : "";

// The same parts in the same order as the call window, so the two never look different.
function render(p) {
  const card = p.card || {};
  $("kind").textContent = "Pass-off from " + (card.agent || "the voice agent") + (p.to_phone ? " to the phone ending " + p.to_phone.replace("…", "") : "");
  $("who").textContent = card.seller || "Seller";
  $("addr").textContent = [card.address, fmtPhone(card.phone)].filter(Boolean).join(" · ");
  $("status").textContent = STATE_TEXT[p.state] || "";
  const d = card.decision;
  $("decision").replaceChildren(...(d ? [h("span.band." + d.band, { text: d.band === "pass" ? "Qualifies" : d.band === "borderline" ? "Thin deal" : "No room" }),
    h("div.small.mute", { style: "margin-top:6px", text: d.note || "" })] : []));
  const rows = factRows(card);
  $("facts").replaceChildren(...rows.map(([k, v]) => h("div", {}, h("dt", { text: nice(k) }), h("dd", { text: String(v) }))));
  $("factsTitle").hidden = !rows.length;
  const steps = p.steps || [];
  $("steps").replaceChildren(...steps.map((s) => h("li" + (s.bad ? ".bad" : ""), {}, h("span", { text: s.text + (s.error ? " (" + s.error + ")" : "") }), h("span.small.mute", { text: at(s.at) }))));
  $("stepsTitle").hidden = !steps.length;
  const notes = p.notes || [];
  $("notes").replaceChildren(...(notes.length ? notes.map((n) => h("div.savednote", {}, h("div", { text: n.text }), h("div.small.mute", { text: [n.by, at(n.at)].filter(Boolean).join(" · ") })))
    : [h("div.small.mute", { text: "No notes yet." })]));
}

async function load() {
  if (!id) { say("This page needs a pass-off to show."); return; }
  const r = await crm("/api/voice-agent/passoffs/" + encodeURIComponent(id));
  if (r.ok) { misses = 0; say(""); render(r); return; }
  // one failed look is not shown; the page keeps what it has and says so only when it keeps failing
  if (r.status === 404) { say("This pass-off is no longer available."); clearInterval(timer); return; }
  if (++misses >= 2) say(r.error + " Showing the last copy.");
}

$("note").addEventListener("input", () => { noteDirty = true; });
$("saveNote").addEventListener("click", async () => {
  const text = $("note").value.trim();
  if (!text) { $("noteMsg").textContent = "The note is empty."; return; }
  $("saveNote").disabled = true;
  const r = await crm("/api/voice-agent/passoffs/" + encodeURIComponent(id) + "/note", { text });
  $("saveNote").disabled = false;
  if (r.ok) { $("note").value = ""; noteDirty = false; $("noteMsg").textContent = "Saved."; load(); }
  else $("noteMsg").textContent = r.error || "The note was not saved.";       // what was typed stays in the box
});
$("close").addEventListener("click", () => { if (!noteDirty || confirm("The note you typed is not saved. Close anyway?")) window.close(); });

boot().then(load).then(() => { timer = setInterval(load, 3000); });
