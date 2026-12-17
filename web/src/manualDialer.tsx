// Manual Dialer — a floating popup. Search a lead by name (or address/phone) via
// /api/leads/search and pick them, OR just type a raw number. No keypad. Pick which of
// your numbers to call FROM. Call runs on the in-browser Twilio Device; closing the
// popup mid-call does NOT drop the call (state lives in the dialer store).
import { useCallback, useEffect, useRef, useState } from "react";
import { useDialer } from "./dialer";
import { CallerIdPicker } from "./components";
import { HandoffControls } from "./handoffControls";
import { CoachCard, CoachToggle, type CoachCardData } from "./coach";
import { searchLeads, postSms, type LeadSearchHit } from "./api";

const digits = (s: string) => s.replace(/\D/g, "");

function mmss(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

interface Selected {
  name: string;
  phone: string;
  podioItemId?: number;
  sub?: string;
  state?: string | null;
}

const phoneIcon = (
  <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />
  </svg>
);

const smsIcon = (
  <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M21 11a8 8 0 0 1-8 8H4l1.5-3A8 8 0 1 1 21 11z" />
    <path d="M8.5 10h7M8.5 13h4" />
  </svg>
);

export function ManualDialer({
  onClose,
  coachCards = [],
  coachOn = true,
  onCoachToggle,
}: {
  onClose: () => void;
  /** Live NEPQ coach feed — App owns the single `useCoach` instance (grounded in the
   * dialed contact via the dialer store's callTarget); the popup just renders it. */
  coachCards?: CoachCardData[];
  coachOn?: boolean;
  onCoachToggle?: (on: boolean) => void;
}) {
  const dialer = useDialer();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<LeadSearchHit[]>([]);
  const [searching, setSearching] = useState(false);
  const [selected, setSelected] = useState<Selected | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [since, setSince] = useState<number | null>(null);
  const [, tick] = useState(0);
  const seq = useRef(0);
  // SMS compose: "dial" shows the Call/Message split; "sms" swaps in the composer.
  const [mode, setMode] = useState<"dial" | "sms">("dial");
  const [smsMsg, setSmsMsg] = useState("");
  const [smsState, setSmsState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  const [smsErr, setSmsErr] = useState<string | null>(null);

  const active =
    dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall";
  const rawNumber = digits(query);
  const dialable = !!selected || rawNumber.length >= 10;
  // Texting needs a real lead — every SMS route is compliance-logged to a Podio item,
  // so a bare typed number (no picked contact) can't be texted.
  const textable = !!selected?.podioItemId;

  useEffect(() => {
    if (!active) {
      setSince(null);
      return;
    }
    setSince((s) => s ?? Date.now());
    const t = setInterval(() => tick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, [active]);

  // debounced lead search (skipped once a contact is selected)
  useEffect(() => {
    if (selected || query.trim().length < 2) {
      setResults([]);
      setSearching(false);
      return;
    }
    const q = query.trim();
    const my = ++seq.current;
    setSearching(true);
    const t = setTimeout(async () => {
      const hits = await searchLeads(q, 8);
      if (seq.current === my) {
        setResults(hits.filter((h) => (h.phones || []).length > 0));
        setSearching(false);
      }
    }, 280);
    return () => clearTimeout(t);
  }, [query, selected]);

  const pick = useCallback((h: LeadSearchHit) => {
    const phone = (h.phones || [])[0] || "";
    const name = h.full_name || h.title || phone;
    const city = h.property_address?.formatted || h.market_state || "";
    setSelected({ name, phone, podioItemId: h.podio_item_id, sub: [phone, city].filter(Boolean).join(" · "), state: h.market_state });
    setQuery(name);
    setResults([]);
    setErr(null);
  }, []);

  const clearSel = useCallback(() => {
    setSelected(null);
    setQuery("");
    setResults([]);
    setMode("dial");
  }, []);

  const openSms = useCallback(() => {
    if (!selected?.podioItemId) return;
    const first = (selected.name || "").trim().split(" ")[0] || "there";
    setSmsMsg(`Hi ${first}, this is 360HomeOffers following up about your property. Is now a good time to chat?`);
    setSmsErr(null);
    setSmsState("idle");
    setMode("sms");
  }, [selected]);

  const sendSms = useCallback(() => {
    if (!selected?.podioItemId || !smsMsg.trim()) return;
    setSmsState("sending");
    setSmsErr(null);
    postSms(selected.podioItemId, selected.phone, smsMsg.trim())
      .then((r) => {
        const res = r as { ok?: boolean; status?: number };
        if (res?.ok === false) {
          throw new Error(res.status === 409 ? "Blocked by the compliance gate" : "Couldn’t send — try again");
        }
        setSmsState("sent");
        setTimeout(() => { setMode("dial"); setSmsState("idle"); setSmsMsg(""); }, 1400);
      })
      .catch((e) => { setSmsState("error"); setSmsErr(String(e?.message || e)); });
  }, [selected, smsMsg]);

  const call = useCallback(() => {
    setErr(null);
    if (selected) {
      dialer
        .placeCall(selected.phone, { podioItemId: selected.podioItemId, name: selected.name, state: selected.state })
        .catch((e) => setErr(e?.message || String(e)));
    } else {
      const to = query.trim();
      if (!to) return;
      dialer.placeCall(to, {}).catch((e) => setErr(e?.message || String(e)));
    }
  }, [selected, query, dialer]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // a live call always takes over the popup — never leave it in SMS-compose mode
  useEffect(() => {
    if (active) setMode("dial");
  }, [active]);

  const timer = since ? mmss(Date.now() - since) : "0:00";

  return (
    /* Docked, NON-modal: floats beside the rail's Manual Dialer row so the rest
       of the app (dashboard, chat, leads) stays fully usable while it's open.
       No backdrop, no click-outside close — only ✕, Esc, or the rail row.
       left = the live rail width (--railw, published by Sidebar — the rail is
       collapsible to icons since 2026-07-13) + an 8px gutter. */
    <div
      className="fixed top-[92px] z-[60] w-[400px] max-h-[calc(100vh-120px)] overflow-y-auto scroll transition-[left] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)]"
      style={{ left: "calc(var(--railw, 224px) + 8px)" }}
    >
      <div
        className="overflow-hidden rounded-[24px] border border-white bg-white/95 shadow-[0_24px_64px_-16px_rgba(30,40,80,0.4)] backdrop-blur-md"
      >
        {/* header */}
        <div className="flex items-center justify-between border-b border-gray-100 px-5 py-3">
          <span className="flex items-center gap-2 text-sm font-semibold text-gray-800">
            <span className="grid h-6 w-6 place-items-center rounded-md bg-emerald-50 text-emerald-600">{phoneIcon}</span>
            Manual Dialer
          </span>
          <button
            onClick={onClose}
            title="Close (Esc)"
            className="grid h-7 w-7 place-items-center rounded-full text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700"
          >
            ✕
          </button>
        </div>

        {/* body */}
        <div className="px-5 pb-5 pt-6">
          <h2 className="mb-5 text-center text-lg font-bold text-gray-900">Make a call</h2>

          {selected ? (
            <div className="flex items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50/60 px-3.5 py-3">
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-emerald-100 text-sm font-semibold text-emerald-700">
                {(selected.name[0] || "#").toUpperCase()}
              </span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-semibold text-gray-900">{selected.name}</div>
                <div className="truncate font-mono text-xs text-gray-500">{selected.sub}</div>
              </div>
              <button
                onClick={clearSel}
                disabled={active}
                title="Clear"
                className="text-gray-400 transition-colors hover:text-gray-700 disabled:opacity-40"
              >
                ✕
              </button>
            </div>
          ) : (
            <div className="relative">
              <span className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400">
                <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="11" cy="11" r="7" />
                  <path d="m21 21-4.3-4.3" />
                </svg>
              </span>
              <input
                autoFocus
                value={query}
                onChange={(e) => {
                  setErr(null);
                  setQuery(e.target.value);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && dialable) call();
                }}
                placeholder="Contact name or phone number"
                disabled={active}
                className="w-full rounded-xl border border-gray-200 bg-gray-50 py-3 pl-10 pr-3 text-sm text-gray-900 focus:border-blue-400 focus:bg-white focus:outline-none disabled:opacity-70"
              />
              {(searching || results.length > 0) && !active && (
                <div className="absolute z-10 mt-1.5 max-h-60 w-full overflow-y-auto rounded-xl border border-gray-200 bg-white py-1 shadow-lg">
                  {searching && results.length === 0 ? (
                    <div className="px-3.5 py-2 text-xs text-gray-400">Searching…</div>
                  ) : (
                    results.map((h) => {
                      const phone = (h.phones || [])[0] || "";
                      const name = h.full_name || h.title || phone;
                      const city = h.property_address?.formatted || h.market_state || "";
                      return (
                        <button
                          key={h.podio_item_id}
                          onClick={() => pick(h)}
                          className="flex w-full items-center gap-3 px-3.5 py-2 text-left transition-colors hover:bg-gray-50"
                        >
                          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-100 text-xs font-semibold text-gray-600">
                            {(name[0] || "#").toUpperCase()}
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-sm font-medium text-gray-900">{name}</span>
                            <span className="block truncate font-mono text-[11px] text-gray-500">
                              {[phone, city].filter(Boolean).join(" · ")}
                            </span>
                          </span>
                        </button>
                      );
                    })
                  )}
                </div>
              )}
            </div>
          )}

          {/* status / error / hint */}
          <div className="mt-3 min-h-[1.25rem] text-center">
            {active ? (
              <span className="text-xs font-semibold text-emerald-600">
                {dialer.status === "ringing"
                  ? "Ringing…"
                  : dialer.status === "oncall"
                  ? `On call · ${timer}`
                  : "Connecting…"}
              </span>
            ) : err ? (
              <span className="inline-block rounded-lg bg-rose-50 px-3 py-1 text-[11px] font-medium text-rose-700">{err}</span>
            ) : !selected && rawNumber.length > 0 && rawNumber.length < 10 ? (
              <span className="text-[11px] text-gray-400">Keep typing the full number, or search by name…</span>
            ) : null}
          </div>

          {/* live NEPQ coach — same single card the Desk stack shows, rendered in the
              popup because its backdrop covers the corner CoachStack */}
          {dialer.status === "oncall" && (
            <div className="mb-3 mt-1">
              <div className="mb-1.5 flex items-center justify-between">
                <span className="text-[10px] font-bold uppercase tracking-wider text-gray-400">NEPQ coach</span>
                {onCoachToggle && <CoachToggle on={coachOn} onChange={onCoachToggle} />}
              </div>
              {!coachOn ? (
                <div className="rounded-2xl border border-dashed border-gray-300 px-4 py-3.5 text-center text-[12px] text-gray-400">
                  Coach is off for this call.
                </div>
              ) : coachCards[0] ? (
                <CoachCard card={coachCards[0]} fresh />
              ) : (
                <div className="rounded-2xl border border-dashed border-gray-300 px-4 py-3.5 text-center text-[12px] text-gray-400">
                  Listening… a card appears at the next key moment.
                </div>
              )}
            </div>
          )}

          {/* actions */}
          {active ? (
            <div className="mt-1 flex items-center gap-2">
              <button
                onClick={() => dialer.toggleMute()}
                className={`rounded-xl border px-4 py-3 text-sm font-medium transition-colors ${
                  dialer.muted
                    ? "border-amber-300 bg-amber-50 text-amber-700"
                    : "border-gray-200 bg-white text-gray-600 hover:bg-gray-50"
                }`}
              >
                {dialer.muted ? "Unmute" : "Mute"}
              </button>
              {/* pass-off: hold the seller, ring a teammate in, hand the call off */}
              {dialer.status === "oncall" && <HandoffControls />}
              <button
                onClick={() => dialer.hangup()}
                className="flex-1 rounded-xl bg-rose-600 py-3 text-sm font-semibold text-white transition-colors hover:bg-rose-700"
              >
                End call
              </button>
            </div>
          ) : mode === "sms" && selected ? (
            /* ---- SMS composer (reached via the Message button) ---- */
            <div className="mt-1 space-y-2.5">
              {smsState === "sent" ? (
                <p className="py-4 text-center text-sm font-semibold text-emerald-600">✓ Text sent</p>
              ) : (
                <>
                  <textarea
                    autoFocus
                    rows={4}
                    value={smsMsg}
                    onChange={(e) => { setSmsMsg(e.target.value); setSmsErr(null); }}
                    placeholder="Type your text…"
                    className="w-full resize-none rounded-xl border border-gray-200 bg-gray-50 p-3 text-sm text-gray-800 focus:border-blue-400 focus:bg-white focus:outline-none"
                  />
                  <p className="text-[10px] text-gray-400">Opt-out footer added automatically · compliance re-checked at send.</p>
                  {smsErr && (
                    <p className="rounded-lg bg-rose-50 px-3 py-1 text-[11px] font-medium text-rose-700">{smsErr}</p>
                  )}
                  <div className="flex gap-2">
                    <button
                      onClick={() => { setMode("dial"); setSmsErr(null); }}
                      className="rounded-xl border border-gray-200 bg-white px-4 py-3 text-sm font-medium text-gray-600 transition-colors hover:bg-gray-50"
                    >
                      ← Back
                    </button>
                    <button
                      onClick={sendSms}
                      disabled={smsState === "sending" || !smsMsg.trim()}
                      className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-blue-600 py-3 text-sm font-semibold text-white transition-colors hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-gray-300"
                    >
                      {smsIcon}
                      {smsState === "sending" ? "Sending…" : "Send text"}
                    </button>
                  </div>
                </>
              )}
            </div>
          ) : (
            /* ---- Call OR Message split ---- */
            <div className="relative mt-1 flex items-stretch gap-px">
              <button
                onClick={call}
                disabled={!dialable}
                className="flex flex-1 items-center justify-center gap-2 rounded-l-2xl bg-emerald-600 py-3 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-emerald-700 disabled:cursor-not-allowed disabled:bg-gray-300"
              >
                {phoneIcon}
                Call
              </button>
              <button
                onClick={openSms}
                disabled={!textable}
                title={textable ? "Text this contact" : "Search and pick a contact to text"}
                className="flex flex-1 items-center justify-center gap-2 rounded-r-2xl bg-blue-600 py-3 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-gray-300"
              >
                Message
                {smsIcon}
              </button>
              {/* the "or" chip straddling the seam, echoing the reference dialer */}
              <span className="pointer-events-none absolute left-1/2 top-1/2 grid h-6 w-6 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full bg-white text-[9px] font-bold uppercase tracking-wide text-gray-400 shadow-[0_1px_5px_rgba(16,24,40,0.25)]">
                or
              </span>
            </div>
          )}
        </div>

        {/* footer: which number to call FROM */}
        <div className="flex items-center border-t border-gray-100 bg-gray-50/70 px-5 py-3">
          <CallerIdPicker />
        </div>
      </div>
    </div>
  );
}
