// Manual Dialer — a floating popup. Search a lead by name (or address/phone) via
// /api/leads/search and pick them, OR just type a raw number. No keypad. Pick which of
// your numbers to call FROM. Call runs on the in-browser Twilio Device; closing the
// popup mid-call does NOT drop the call (state lives in the dialer store).
import { useCallback, useEffect, useRef, useState } from "react";
import { useDialer } from "./dialer";
import { CallerIdPicker } from "./components";
import { CoachCard, CoachToggle, type CoachCardData } from "./coach";
import { searchLeads, type LeadSearchHit } from "./api";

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
}

const phoneIcon = (
  <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />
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

  const active =
    dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall";
  const rawNumber = digits(query);
  const dialable = !!selected || rawNumber.length >= 10;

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
    setSelected({ name, phone, podioItemId: h.podio_item_id, sub: [phone, city].filter(Boolean).join(" · ") });
    setQuery(name);
    setResults([]);
    setErr(null);
  }, []);

  const clearSel = useCallback(() => {
    setSelected(null);
    setQuery("");
    setResults([]);
  }, []);

  const call = useCallback(() => {
    setErr(null);
    if (selected) {
      dialer
        .placeCall(selected.phone, { podioItemId: selected.podioItemId, name: selected.name })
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

  const timer = since ? mmss(Date.now() - since) : "0:00";

  return (
    /* Docked, NON-modal: floats beside the rail's dialer button so the rest of
       the app (dashboard, chat, leads) stays fully usable while it's open.
       No backdrop, no click-outside close — only ✕, Esc, or the rail button. */
    <div className="fixed left-[84px] top-[92px] z-[60] w-[400px] max-h-[calc(100vh-120px)] overflow-y-auto scroll">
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
          <div className="mt-1 flex items-center gap-2">
            {active ? (
              <>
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
                <button
                  onClick={() => dialer.hangup()}
                  className="flex-1 rounded-xl bg-rose-600 py-3 text-sm font-semibold text-white transition-colors hover:bg-rose-700"
                >
                  End call
                </button>
              </>
            ) : (
              <button
                onClick={call}
                disabled={!dialable}
                className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-emerald-600 py-3 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-emerald-700 disabled:cursor-not-allowed disabled:bg-gray-300"
              >
                {phoneIcon}
                Call
              </button>
            )}
          </div>
        </div>

        {/* footer: which number to call FROM */}
        <div className="flex items-center border-t border-gray-100 bg-gray-50/70 px-5 py-3">
          <CallerIdPicker />
        </div>
      </div>
    </div>
  );
}
