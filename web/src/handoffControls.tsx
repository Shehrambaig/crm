// Pass-off controls — the "+ Add call" button and its anchored panel. Mounted in
// the On-Call Workspace call bar and the Manual Dialer popup; both share the one
// pass-off store (handoff.ts), so the panel is identical wherever it's opened.
//
// Flow: pick a department (availability round-robin server-side) or a person —
// the seller is auto-held the moment the teammate's line rings; Hold/Resume is
// also a standalone toggle; "Leave call" completes the pass-off (the call stays
// live seller↔teammates, the operator gets their normal post-call card).
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  __seedHandoffDemo,
  beginHandoff,
  beginPdHandoff,
  fetchHandoffTargets,
  handoffAdd,
  handoffDrop,
  handoffHold,
  handoffLeave,
  useHandoff,
  useHandoffAutoClear,
  type HandoffDept,
  type HandoffPerson,
} from "./handoff";
import { useDialer } from "./dialer";

const digits = (s: string) => s.replace(/\D/g, "");

const DEMO_TARGETS = {
  departments: [
    { department: "Acquisitions", members: 4, available: 2 },
    { department: "Disposition", members: 3, available: 1 },
    { department: "Transaction Coordinator", members: 2, available: 0 },
  ],
  members: [
    { name: "Dana Dispo", email: "dana@x.com", department: "Disposition", online: true, available: true, has_number: true },
    { name: "Sam Senior", email: "sam@x.com", department: "Acquisitions", online: true, available: false, has_number: true },
    { name: "Tia TC", email: "tia@x.com", department: "Transaction Coordinator", online: false, available: false, has_number: false },
  ],
};

const PHASE: Record<string, { label: string; dot: string; pulse?: boolean }> = {
  ringing: { label: "Ringing…", dot: "bg-sky-500", pulse: true },
  joined: { label: "On the call", dot: "bg-emerald-500" },
  left: { label: "Left", dot: "bg-gray-300" },
  no_answer: { label: "No answer", dot: "bg-gray-300" },
};

export function HandoffControls(props: {
  /** PD mode: the bridged seller line + session — begin lifts the call out of the
   *  session conference and hops this Device over. Omit for manual/inbound. */
  pd?: { sessionId: string; callSid: string; name?: string; podioItemId?: number } | null;
  /** dev preview (`?passoffui`): canned roster, panel starts open */
  demo?: boolean;
}) {
  const h = useHandoff();
  const dialer = useDialer();
  useHandoffAutoClear();
  const [open, setOpen] = useState(props.demo ?? false);
  const [targets, setTargets] = useState<{ departments: HandoffDept[]; members: HandoffPerson[] } | null>(null);
  const [people, setPeople] = useState(false); // specific-person list expanded
  const [num, setNum] = useState("");
  const [pending, setPending] = useState<string | null>(null);

  const active = h.active;
  // A pass-off starts from a live seller conversation: a PD bridged line, or the
  // browser's own call (manual / answered inbound) — never the parked PD leg.
  const canBegin = props.pd ? true : dialer.status === "oncall" && !dialer.callTarget?.pd;

  useEffect(() => {
    if (!open) return;
    if (props.demo) {
      setTargets(DEMO_TARGETS);
      return;
    }
    fetchHandoffTargets().then(setTargets).catch(() => {});
  }, [open, active?.members.length, props.demo]);

  // The panel is portalled to <body> and fixed off the button's rect: its hosts
  // (Manual Dialer popup, call bar) sit inside overflow-hidden / scrolling
  // containers that would clip an absolutely-positioned dropdown. Flips upward
  // when the button sits low in the viewport — the Manual Dialer case.
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const [pos, setPos] = useState<{ left: number; top?: number; bottom?: number; maxH: number; up: boolean } | null>(null);

  const place = useCallback(() => {
    const r = btnRef.current?.getBoundingClientRect();
    if (!r) return;
    const W = 340, GAP = 6, EDGE = 10;
    const vw = window.innerWidth, vh = window.innerHeight;
    const left = Math.max(EDGE, Math.min(r.right - W, vw - W - EDGE));
    const below = vh - r.bottom - GAP - EDGE;
    const above = r.top - GAP - EDGE;
    const up = below < 340 && above > below;
    setPos(
      up
        ? { left, bottom: vh - r.top + GAP, maxH: Math.min(above, vh * 0.7), up }
        : { left, top: r.bottom + GAP, maxH: Math.min(below, vh * 0.7), up }
    );
  }, []);

  // `rendered` in the deps: the demo preview mounts with open=true before the
  // seeded call state makes the button render, so measure again once it exists.
  // While open, a rAF watcher re-anchors on ANY button movement — scroll,
  // resize, or the host card growing/shrinking (coach cards appear mid-call in
  // the Manual Dialer), none of which fire a single shared event.
  const rendered = !!active || canBegin;
  useLayoutEffect(() => {
    if (!open || !btnRef.current) return;
    place();
    let raf = 0;
    let last = "";
    const watch = () => {
      const r = btnRef.current?.getBoundingClientRect();
      const key = r ? `${r.top}|${r.right}|${window.innerHeight}` : "";
      if (key !== last) {
        if (last) place();
        last = key;
      }
      raf = requestAnimationFrame(watch);
    };
    raf = requestAnimationFrame(watch);
    return () => cancelAnimationFrame(raf);
  }, [open, rendered, place]);

  if (!active && !canBegin) return null;

  const ensureBegun = async () => {
    if (h.active) return;
    if (props.pd) {
      await beginPdHandoff(props.pd.sessionId, props.pd.callSid, {
        sellerName: props.pd.name,
        podioItemId: props.pd.podioItemId,
      });
    } else {
      await beginHandoff(dialer.callTarget?.inbound ? "inbound" : "manual", {
        sellerName: dialer.callTarget?.name,
        podioItemId: dialer.callTarget?.podioItemId,
      });
    }
  };

  const pick = async (target: { department?: string; email?: string; number?: string; name?: string }, key: string) => {
    setPending(key);
    try {
      await ensureBegun();
      await handoffAdd(target);
    } catch {
      /* h.error carries the message (e.g. "No one in Disposition is available right now") */
    } finally {
      setPending(null);
    }
  };

  const joined = active?.members.filter((m) => m.phase === "joined") ?? [];
  const busyDot = active?.seller.held ? "bg-amber-500" : "bg-emerald-500";

  return (
    <span className="relative shrink-0">
      {/* the call-bar button — quiet before a pass-off, status-colored during one */}
      <button
        ref={btnRef}
        onClick={() => setOpen((o) => !o)}
        title={active ? "Pass-off in progress" : "Add a teammate to this call (pass-off)"}
        className={
          "h-8 rounded-lg border px-2.5 text-[11px] font-semibold transition-colors " +
          (active
            ? "border-violet-300 bg-violet-50 text-violet-700"
            : open
            ? "border-gray-900 bg-gray-900 text-white"
            : "border-gray-200 bg-white text-gray-600 hover:border-gray-400")
        }
      >
        {active ? (
          <span className="flex items-center gap-1.5">
            <span className={`h-2 w-2 rounded-full ${busyDot} ${active.seller.held ? "" : "pulse-ring"}`} />
            Pass-off · {joined.length || active.members.length}
          </span>
        ) : (
          "+ Add call"
        )}
      </button>

      {open && pos && createPortal(
        <div
          className="scroll handoff-pop fixed z-[70] w-[340px] overflow-y-auto rounded-2xl bg-white p-3 shadow-[0_2px_4px_rgba(16,24,40,0.06),0_20px_48px_-12px_rgba(16,24,40,0.25)] ring-1 ring-gray-100"
          style={{ left: pos.left, top: pos.top, bottom: pos.bottom, maxHeight: pos.maxH, transformOrigin: pos.up ? "bottom right" : "top right" }}
        >
          <div className="mb-2 flex items-center justify-between">
            <p className="text-[9.5px] font-bold uppercase tracking-wider text-gray-400">
              {active ? "Pass-off in progress" : "Add to this call"}
            </p>
            <button onClick={() => setOpen(false)} className="text-gray-400 hover:text-gray-700">✕</button>
          </div>

          {/* ---------------- live participants (once a pass-off has begun) */}
          {active && (
            <div className="mb-3 space-y-1.5">
              {/* the seller — hold applies to them ONLY */}
              <div className="flex items-center gap-2.5 rounded-xl border border-gray-200 bg-gray-50/60 px-2.5 py-2">
                <span className={`h-2 w-2 shrink-0 rounded-full ${busyDot}`} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[12px] font-semibold text-gray-900">
                    {active.seller.name || active.seller.phone || "Seller"}
                  </span>
                  <span className="block text-[10px] text-gray-400">
                    Seller · {active.seller.held ? "on hold (hears music)" : "on the line"}
                  </span>
                </span>
                <button
                  onClick={() => handoffHold(!active.seller.held).catch(() => {})}
                  disabled={h.busy}
                  className={
                    "h-7 rounded-lg border px-2.5 text-[10.5px] font-semibold transition-colors disabled:opacity-50 " +
                    (active.seller.held
                      ? "border-emerald-300 bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
                      : "border-amber-300 bg-amber-50 text-amber-700 hover:bg-amber-100")
                  }
                >
                  {active.seller.held ? "Bring back" : "Hold"}
                </button>
              </div>

              {active.members.map((m) => {
                const meta = PHASE[m.phase] ?? PHASE.left;
                return (
                  <div key={m.call_sid} className="flex items-center gap-2.5 rounded-xl border border-gray-200 bg-white px-2.5 py-2">
                    <span className={`h-2 w-2 shrink-0 rounded-full ${meta.dot} ${meta.pulse ? "pulse-ring" : ""}`} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[12px] font-semibold text-gray-900">{m.name}</span>
                      <span className="block text-[10px] text-gray-400">
                        {m.department ? `${m.department} · ` : ""}{meta.label}{m.browser ? " · CRM" : ""}
                      </span>
                    </span>
                    {(m.phase === "ringing" || m.phase === "joined") && (
                      <button
                        onClick={() => handoffDrop(m.call_sid).catch(() => {})}
                        title="Drop them from the call"
                        className="grid h-7 w-7 place-items-center rounded-lg border border-gray-200 text-gray-400 transition-colors hover:border-rose-300 hover:text-rose-600"
                      >
                        ✕
                      </button>
                    )}
                  </div>
                );
              })}

              <button
                onClick={() => handoffLeave().catch(() => {})}
                disabled={h.busy || joined.length === 0}
                title={
                  joined.length === 0
                    ? "A teammate must be on the call before you can hand it off"
                    : "Hand the call off and drop out — the call stays live"
                }
                className="mt-1 w-full rounded-xl bg-violet-600 py-2.5 text-[12px] font-semibold text-white transition-colors hover:bg-violet-700 disabled:cursor-not-allowed disabled:bg-gray-300"
              >
                Leave call — hand off to {joined.map((m) => m.name.split(" ")[0]).join(", ") || "teammate"}
              </button>
            </div>
          )}

          {(h.error || active?.notice) && (
            <p className="mb-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] font-medium text-amber-700">
              {h.error || active?.notice}
            </p>
          )}

          {/* ---------------- targets: department round-robin first */}
          {!active?.operator_left && (
            <>
              <p className="mb-1 text-[9.5px] font-bold uppercase tracking-wider text-gray-400">
                {active ? "Add another" : "Ring a department"}
              </p>
              <div className="space-y-1">
                {(targets?.departments ?? []).map((d) => (
                  <button
                    key={d.department}
                    onClick={() => pick({ department: d.department }, `d:${d.department}`)}
                    disabled={h.busy || d.available === 0}
                    title={
                      d.available === 0
                        ? "No one from this department is in the CRM right now (mobile-app ringing is coming later)"
                        : `Rings the next available person (${d.available} available)`
                    }
                    className="flex w-full items-center gap-2 rounded-xl border border-gray-200 px-2.5 py-2 text-left transition-colors hover:border-gray-400 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <span className={`h-2 w-2 shrink-0 rounded-full ${d.available > 0 ? "bg-emerald-500" : "bg-gray-300"}`} />
                    <span className="flex-1 text-[12px] font-semibold text-gray-900">{d.department}</span>
                    <span className="text-[10px] font-medium text-gray-400">
                      {pending === `d:${d.department}` ? "Ringing…" : `${d.available}/${d.members} available`}
                    </span>
                  </button>
                ))}
                {targets && targets.departments.length === 0 && (
                  <p className="px-1 text-[11px] text-gray-400">No team roster on file.</p>
                )}
                {!targets && <p className="px-1 text-[11px] text-gray-400">Loading the roster…</p>}
              </div>

              {/* specific person — the pull-in-a-senior edge case */}
              <button
                onClick={() => setPeople((p) => !p)}
                className="mt-2 text-[11px] font-semibold text-gray-500 hover:text-gray-800"
              >
                {people ? "▾" : "▸"} Specific person
              </button>
              {people && (
                <div className="scroll mt-1 max-h-44 space-y-1 overflow-y-auto">
                  {(targets?.members ?? []).map((p) => (
                    <button
                      key={p.email || p.name || ""}
                      onClick={() => p.email && pick({ email: p.email }, `p:${p.email}`)}
                      disabled={h.busy || !p.email || (!p.available && !p.has_number)}
                      title={
                        p.available
                          ? "Rings their CRM browser"
                          : p.has_number
                          ? "Not in the CRM — rings their phone"
                          : "Offline and no number on file"
                      }
                      className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      <span className={`h-2 w-2 shrink-0 rounded-full ${p.available ? "bg-emerald-500" : p.online ? "bg-amber-400" : "bg-gray-300"}`} />
                      <span className="min-w-0 flex-1 truncate text-[12px] text-gray-800">{p.name || p.email}</span>
                      <span className="shrink-0 text-[9.5px] text-gray-400">
                        {pending === `p:${p.email}` ? "Ringing…" : p.department}
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {/* raw number escape hatch */}
              <div className="mt-2 flex gap-1.5">
                <input
                  value={num}
                  onChange={(e) => setNum(e.target.value)}
                  placeholder="Or a phone number…"
                  className="min-w-0 flex-1 rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-1.5 text-[12px] text-gray-900 focus:border-blue-400 focus:bg-white focus:outline-none"
                />
                <button
                  onClick={() => pick({ number: num }, "num")}
                  disabled={h.busy || digits(num).length < 10}
                  className="rounded-lg bg-gray-900 px-3 text-[11px] font-semibold text-white transition-colors hover:bg-gray-700 disabled:opacity-40"
                >
                  {pending === "num" ? "Ringing…" : "Ring"}
                </button>
              </div>
            </>
          )}
        </div>,
        document.body
      )}
    </span>
  );
}

/* ------------------------------------------------ dev preview (?passoffui) -- */

export function HandoffPreview() {
  useEffect(() => {
    __seedHandoffDemo();
  }, []);
  return (
    <div className="grid h-full place-items-start justify-center bg-gray-50 pt-16">
      <div className="w-[560px]">
        <p className="mb-3 text-center text-sm font-semibold text-gray-400">
          ?passoffui — pass-off panel preview (seeded state, canned roster)
        </p>
        <div className="flex items-center justify-end gap-2 rounded-2xl border border-gray-200 bg-white/90 px-4 py-2.5 shadow-sm">
          <span className="mr-auto text-[12.5px] font-bold text-gray-900">Call bar stand-in</span>
          <HandoffControls demo />
          <button className="h-8 rounded-lg bg-rose-600 px-3.5 text-[11.5px] font-semibold text-white">End call</button>
        </div>
      </div>
    </div>
  );
}
