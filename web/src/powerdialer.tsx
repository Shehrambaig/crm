// Multi-line power-dialer board on the CRM's OWN Twilio account (app/twilio_dialer.py):
// the agent's Device parks in a conference, the backend REST-originates the lines with
// answering-machine detection, the first human answer is bridged in with real audio,
// machines get a server-side VM drop. (The smrtPhone campaign-puppet board was removed
// 2026-07-02 — the CRM is Twilio-only now.)
import { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchVmRecordings,
  twilioPdActive,
  twilioPdStart,
  twilioPdState,
  twilioPdStop,
  twilioPdLineVm,
  twilioPdLineHangup,
  fetchTemplates,
  type Lead,
  type SmsTemplate,
  type Strategy,
  type TwilioPdSnapshot,
  type VmRecording,
} from "./api";
import { connectPdSession, hangup as dialerHangup, useDialer } from "./dialer";
import { CoachStack, CoachToggle, useCoach, useCoachEnabled } from "./coach";
import { LiveCoachPanel } from "./coachPanel";
import { OnCallWorkspace, type CockpitLine, type CockpitLineState } from "./onCallWorkspace";

function Badge({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return (
    <span
      className={
        "rounded px-1.5 py-0.5 text-[11px] font-medium " +
        (ok ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-700")
      }
    >
      {children}
    </span>
  );
}

/** Entry point — the CRM runs entirely on its own Twilio account now (the smrtPhone
 *  campaign-puppet board was removed 2026-07-02). */
export function PowerDialerBoard({ leads, devStub = false, strategy = null, agentName }: { leads?: Lead[]; devStub?: boolean; strategy?: Strategy | null; agentName?: string }) {
  return <TwilioPowerDialerBoard leads={leads} devStub={devStub} strategy={strategy} agentName={agentName} />;
}

/** The CRM-owned Twilio multi-line dialer (real audio bridge, server-side VM drop). */
function TwilioPowerDialerBoard({ leads, devStub = false, strategy = null, agentName }: { leads?: Lead[]; devStub?: boolean; strategy?: Strategy | null; agentName?: string }) {
  const pool = leads && leads.length ? leads : devStub ? STUB_LEADS : [];
  // a parallel-pattern handoff arrives ready to run: its leads pre-selected and
  // its line count applied (the agent can still adjust before starting)
  const fromPattern = !!strategy && strategy.parallel_lines > 1;
  const [selected, setSelected] = useState<Set<number>>(
    () => new Set(fromPattern ? (leads ?? []).map((l) => l.podio_item_id) : []),
  );
  const [lines, setLines] = useState(fromPattern ? strategy!.parallel_lines : 4);
  const [clips, setClips] = useState<VmRecording[]>([]);
  // An assigned task's strategy pre-seeds the board config (VM clip + SMS fallback);
  // the agent can still change anything before starting.
  const [clipId, setClipId] = useState<number | "">(strategy?.vm_recording_id ?? "");
  // Abandoned calls always get the identification + press-9 opt-out message
  // (FCC 64.1200(a)(7)); only the optional custom intro clip is choosable.
  const surplusPolicy = "message" as const;
  const [surplusClipId, setSurplusClipId] = useState<number | "">("");
  const [templates, setTemplates] = useState<SmsTemplate[]>([]);
  // text-first maps from the pattern's "text before calling" (or its no-answer text)
  const [smsTplId, setSmsTplId] = useState<number | "">(
    strategy && (strategy.sms_before_call || strategy.sms_enabled) ? strategy.sms_template_id ?? "" : "",
  );
  const [smsWait, setSmsWait] = useState(strategy?.sms_before_call ? strategy.sms_before_delay_sec || 10 : 60);
  const [busy, setBusy] = useState<null | "start" | "stop">(null);
  const [error, setError] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [snap, setSnap] = useState<TwilioPdSnapshot | null>(null);
  const [excluded, setExcluded] = useState<{ lead_id: string; reasons: string[] }[]>([]);
  // Live NEPQ coach rides the bridged human call (phase "bridged" = a real person
  // is talking to the agent right now — the only moment coaching makes sense here).
  const [coachFull, setCoachFull] = useState(false);
  const bridgedLeg = snap?.legs?.find((l) => l.phase === "bridged") ?? null;
  const bridgedLeadId = bridgedLeg?.lead_id ?? null;
  const coachLead = useMemo(
    () => (bridgedLeadId ? pool.find((p) => String(p.podio_item_id) === bridgedLeadId) ?? null : null),
    [bridgedLeadId, pool],
  );
  const [coachOn, setCoachOn] = useCoachEnabled();
  const coachCards = useCoach({ active: !!bridgedLeg && coachOn, lead: coachLead, callSecs: bridgedLeg?.secs ?? 0 });

  // On-Call Workspace cockpit: every live line is a tab; whoever picks up, the
  // operator is auto-shifted onto that lead's page. The board stays reachable
  // behind "⚙ Session setup" for config + the full session log.
  const [cockpit, setCockpit] = useState(false);
  const [activeLeadId, setActiveLeadId] = useState<number | null>(null);
  useEffect(() => {
    if (sessionId) setCockpit(true); // session starts → straight into the cockpit
  }, [sessionId]);
  useEffect(() => {
    const n = Number(bridgedLeadId);
    if (Number.isFinite(n) && n > 0) {
      setActiveLeadId(n); // a human answered → auto-shift to that line's lead
      setCockpit(true);
    }
  }, [bridgedLeadId]);

  useEffect(() => {
    fetchVmRecordings().then(setClips).catch(() => {});
    fetchTemplates().then(setTemplates).catch(() => {});
  }, []);

  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  useEffect(() => {
    if (timer.current) clearInterval(timer.current);
    if (!sessionId) return;
    const tick = () => twilioPdState(sessionId).then(setSnap).catch(() => {});
    tick();
    timer.current = setInterval(tick, 2000);
    return () => {
      if (timer.current) clearInterval(timer.current);
    };
  }, [sessionId]);

  const toggle = (id: number) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  const onStart = async () => {
    setBusy("start");
    setError(null);
    try {
      const chosen = pool.filter((l) => selected.has(l.podio_item_id) && l.phones?.[0]);
      const r = await twilioPdStart({
        leads: chosen.map((l) => ({
          lead_id: String(l.podio_item_id),
          phone: l.phones![0],
          name: l.full_name || l.title || `#${l.podio_item_id}`,
          state: l.market_state,
        })),
        lines,
        // the pattern's caller pool — server rotates dials through it
        caller_numbers: strategy?.caller_numbers?.length ? strategy.caller_numbers : undefined,
        vm_clip_id: clipId === "" ? null : clipId,
        surplus_policy: surplusPolicy,
        surplus_clip_id: surplusPolicy === "message" && surplusClipId !== "" ? surplusClipId : null,
        sms_template_id: smsTplId === "" ? null : smsTplId,
        sms_wait_secs: smsWait,
      });
      setExcluded(r.excluded);
      // Join the session conference — dialing begins when this leg lands.
      await connectPdSession(r.session_id, r.connect_params);
      setSessionId(r.session_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  // On mount: a LIVE session for this agent always wins — a reloaded/lost page
  // REATTACHES to it (UI + audio leg) instead of double-dialing the same leads.
  // Otherwise a parallel-pattern Play means "start dialing NOW": auto-start so the
  // operator lands straight in the On-Call cockpit with lines ringing — the setup
  // screen is only for manual board-driven sessions. Ref-guarded so a StrictMode
  // double-invoke can never originate two sessions.
  const dialerNow = useDialer(); // mount-time status: is our audio leg already up?
  const autoStarted = useRef(false);
  useEffect(() => {
    if (devStub || autoStarted.current) return;
    autoStarted.current = true;
    (async () => {
      try {
        const act = await twilioPdActive();
        if (act.session_id) {
          setSessionId(act.session_id);
          setCockpit(true);
          // hard refresh dropped the parked audio leg — re-park it; after a mere
          // tab hop the leg is still live and must not be doubled
          const legUp = ["connecting", "ringing", "oncall"].includes(dialerNow.status);
          if (!legUp) {
            connectPdSession(act.session_id, act.connect_params ?? { Mode: "pd", Session: act.session_id })
              .catch((e) => setError("Rejoin failed: " + ((e as Error)?.message || e)));
          }
          return;
        }
      } catch {
        /* active-session probe failed — fall through to a fresh start */
      }
      if (fromPattern && !sessionId && selected.size) onStart();
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onStop = async () => {
    setBusy("stop");
    try {
      if (sessionId) await twilioPdStop(sessionId).catch(() => {});
      dialerHangup(); // drop the agent's conference leg too
    } finally {
      setBusy(null);
    }
  };

  const phaseTile = (phase: string): { label: string; dot: string; cls: string } => {
    switch (phase) {
      case "bridged":
        return { label: "Connected", dot: "bg-emerald-500 pulse-ring", cls: "border-emerald-200 bg-emerald-50/60" };
      case "answered":
        return { label: "Answered", dot: "bg-emerald-500", cls: "border-emerald-200 bg-emerald-50/60" };
      case "vm_dropping":
      case "vm_dropped":
        return { label: "VM dropped", dot: "bg-violet-500", cls: "border-violet-200 bg-violet-50/60" };
      case "dialing":
      case "ringing":
        return { label: "Ringing…", dot: "bg-sky-500 pulse-ring", cls: "border-sky-200 bg-sky-50/60" };
      case "abandoned":
        return { label: "Abandoned", dot: "bg-amber-500", cls: "border-amber-200 bg-amber-50/60" };
      case "no_answer":
        return { label: "No answer", dot: "bg-gray-300", cls: "border-gray-200 bg-white" };
      case "failed":
        return { label: "Failed", dot: "bg-rose-400", cls: "border-rose-200 bg-rose-50/60" };
      default:
        return { label: "Ended", dot: "bg-gray-300", cls: "border-gray-200 bg-white" };
    }
  };

  const nSel = selected.size;
  const legs = snap?.legs ?? [];
  const active = legs.filter((l) => ["dialing", "ringing", "answered", "bridged", "vm_dropping"].includes(l.phase));
  const tiles = Array.from({ length: Math.max(lines, active.length) }, (_, i) => active[i] ?? null);
  const running = snap?.state === "running" || snap?.state === "waiting_agent";
  const total = snap ? snap.queue_left + snap.counters.completed + active.length : 0;
  const progress = snap && total > 0 ? Math.round((snap.counters.completed / total) * 100) : 0;

  // until someone answers, the cockpit shows the first live line's lead
  useEffect(() => {
    if (activeLeadId != null || !active.length) return;
    const n = Number(active[0].lead_id);
    if (Number.isFinite(n) && n > 0) setActiveLeadId(n);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the leg set, not the array identity
  }, [active.map((l) => l.lead_id).join(","), activeLeadId]);

  // A playlist Play (or a lost-page rejoin) is mid-start: hold a takeover until the
  // cockpit has its first snapshot — the operator must never see the setup screen.
  // On a start/rejoin error we DO fall through to setup, where the error banner shows.
  if ((fromPattern || sessionId) && !devStub && !error && !(cockpit && sessionId && snap)) {
    const rejoining = !!sessionId && !fromPattern;
    return (
      <div className="grid h-full place-items-center bg-gray-50">
        <div className="flex flex-col items-center gap-3 rounded-2xl border border-gray-200 bg-white px-10 py-8 shadow-sm">
          <span className="relative flex h-3 w-3">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-75" />
            <span className="relative inline-flex h-3 w-3 rounded-full bg-emerald-500" />
          </span>
          <p className="m-0 text-[15px] font-bold text-gray-900">
            {rejoining ? "Rejoining your live session…" : "Starting your lines…"}
          </p>
          {!rejoining && (
            <p className="m-0 text-[12px] text-gray-500">
              {strategy?.name} · {lines} line{lines > 1 ? "s" : ""} · {selected.size} leads
              {strategy?.caller_numbers?.length ? ` · rotating ${strategy.caller_numbers.length} caller IDs` : ""}
            </p>
          )}
          <p className="m-0 text-[11px] text-gray-400">Joining call audio — the cockpit opens as soon as dialing begins.</p>
        </div>
      </div>
    );
  }

  if (cockpit && sessionId && snap) {
    const phaseToState = (p: string): CockpitLineState =>
      p === "bridged" || p === "answered"
        ? "connected"
        : p === "ringing"
        ? "ringing"
        : p === "dialing"
        ? "dialing"
        : p === "vm_dropping" || p === "vm_dropped"
        ? "vm"
        : "ended";
    const cockpitLines: CockpitLine[] = active.map((l) => ({
      key: l.call_sid || l.lead_id,
      podioItemId: Number(l.lead_id) || 0,
      name: l.name,
      phone: l.phone,
      state: phaseToState(l.phase),
      secs: l.secs,
      callSid: l.call_sid,
    }));
    return (
      <div className="flex h-full min-h-0 flex-col">
        <OnCallWorkspace
          id={activeLeadId ?? 0}
          lines={cockpitLines}
          onSelectLine={(l) => l.podioItemId && setActiveLeadId(l.podioItemId)}
          playlist={{
            name: "POWER DIALER",
            total,
            dialed: snap.counters.completed,
            picked: snap.counters.humans_bridged,
            vm: snap.counters.vm_dropped,
            texted: snap.counters.texted,
          }}
          pd={{
            onEndLine: (l) => l.callSid && twilioPdLineHangup(sessionId, l.callSid).catch(() => {}),
            onVmLine: (l) => l.callSid && twilioPdLineVm(sessionId, l.callSid).catch(() => {}),
            onStopSession: onStop,
            onBoard: () => setCockpit(false),
            log: snap.actions,
            // pass-off: the bridged seller is lifted out of the session conference;
            // dialing pauses until the operator's Device reconnects (Resume)
            sessionId,
            paused: snap.state === "passing_off",
            onResume: () =>
              connectPdSession(sessionId, { Mode: "pd", Session: sessionId }).catch(() => {}),
          }}
          coachCards={coachCards}
          coachOn={coachOn}
          onCoachToggle={setCoachOn}
          onOpenFullCoach={() => setCoachFull(true)}
          agentName={agentName}
        />
        {coachFull && (
          <LiveCoachPanel
            cards={coachCards}
            lead={coachLead}
            callSecs={bridgedLeg?.secs ?? 0}
            live={!!bridgedLeg && coachOn}
            onClose={() => setCoachFull(false)}
          />
        )}
      </div>
    );
  }

  const stat = (label: string, value: React.ReactNode, tone = "text-gray-900") => (
    <div className="flex items-baseline justify-between border-b border-gray-50 py-2 last:border-0">
      <span className="text-[11px] font-medium text-gray-400">{label}</span>
      <span className={`font-mono text-sm font-bold tnum ${tone}`}>{value}</span>
    </div>
  );

  return (
    <div className="mx-auto w-full max-w-[1200px] space-y-4 p-6 text-gray-800">
      {/* Live NEPQ coach — active exactly while a human answer is bridged to the agent.
          Same hook the desk uses: the Device leg's remote (conference) audio IS the
          seller once bridged, so the coach hears the right side of the call. */}
      {!!bridgedLeg && !coachFull && <CoachStack cards={coachCards} onOpenFullCoach={() => setCoachFull(true)} />}
      {/* the on/off pill rides below the card stack for the whole bridged call — it must
          stay visible while the coach is off (no cards) so the rep can turn it back on */}
      {!!bridgedLeg && !coachFull && (
        <div className="fixed bottom-5 right-6 z-40">
          <CoachToggle on={coachOn} onChange={setCoachOn} />
        </div>
      )}
      {coachFull && (
        <LiveCoachPanel
          cards={coachCards}
          lead={coachLead}
          callSecs={bridgedLeg?.secs ?? 0}
          live={!!bridgedLeg && coachOn}
          onClose={() => setCoachFull(false)}
        />
      )}
      <div className="flex items-center gap-3">
        <div>
          <h1 className="text-base font-bold text-gray-900">Multi-Line Power Dialer</h1>
          <p className="text-[11px] font-medium uppercase tracking-wide text-gray-400">
            CRM Twilio · server-bridged parallel dialing with answering-machine detection
          </p>
        </div>
        <span
          className={`ml-auto inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[11px] font-semibold ${
            running
              ? "border-emerald-200 bg-emerald-50 text-emerald-700"
              : "border-gray-200 bg-white text-gray-400"
          }`}
        >
          <span className={`h-2 w-2 rounded-full ${running ? "bg-emerald-500 pulse-ring" : "bg-gray-300"}`} />
          {sessionId ? (snap?.state ?? "starting…") : "no session"}
        </span>
        {sessionId && (
          <button
            onClick={() => setCockpit(true)}
            className="rounded-full bg-gray-900 px-3 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-black"
          >
            Open cockpit →
          </button>
        )}
      </div>

      <div className="grid grid-cols-3 gap-4">
        {/* Lines + playlist */}
        <div className="col-span-2 space-y-4">
          <div className="grid grid-cols-2 gap-3">
            {tiles.map((t, i) => {
              const meta = t ? phaseTile(t.phase) : null;
              return (
                <div
                  key={i}
                  className={`rounded-2xl border p-4 shadow-sm transition-colors ${meta ? meta.cls : "border-dashed border-gray-200 bg-white"}`}
                >
                  <div className="flex items-center gap-2">
                    <span className="text-[10px] font-bold uppercase tracking-wider text-gray-400">Line {i + 1}</span>
                    <span className={`ml-auto h-2 w-2 rounded-full ${meta ? meta.dot : "bg-gray-200"}`} />
                    <span className="text-[11px] font-semibold text-gray-600">{meta ? meta.label : "Idle"}</span>
                  </div>
                  <div className="mt-2 min-h-[38px]">
                    {t ? (
                      <>
                        <div className="truncate text-sm font-bold text-gray-900">{t.name || "Unknown"}</div>
                        <div className="flex items-baseline gap-2">
                          <span className="font-mono text-[11px] tnum text-gray-400">{t.phone}</span>
                          <span className="ml-auto font-mono text-[11px] font-semibold tnum text-gray-500">
                            {Math.floor(t.secs / 60)}:{String(Math.floor(t.secs % 60)).padStart(2, "0")}
                          </span>
                        </div>
                      </>
                    ) : (
                      <div className="pt-1 text-[11px] text-gray-300">Waiting for a lead…</div>
                    )}
                  </div>
                  {t && t.call_sid && sessionId && ["answered", "bridged"].includes(t.phase) && (
                    <div className="mt-2 flex gap-1.5">
                      <button
                        onClick={() => twilioPdLineVm(sessionId, t.call_sid!)}
                        className="flex-1 rounded-lg border border-violet-200 bg-white px-2 py-1 text-[11px] font-semibold text-violet-600 transition-colors hover:bg-violet-50"
                      >
                        ▶ Drop VM
                      </button>
                      <button
                        onClick={() => twilioPdLineHangup(sessionId, t.call_sid!)}
                        className="flex-1 rounded-lg border border-rose-200 bg-white px-2 py-1 text-[11px] font-semibold text-rose-600 transition-colors hover:bg-rose-50"
                      >
                        End line
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <section className="overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
            <header className="flex items-center justify-between border-b border-gray-100 px-4 py-2.5">
              <span className="text-xs font-bold text-gray-900">Playlist — pick the leads to dial</span>
              <span className="text-[11px] text-gray-400">{nSel} selected</span>
            </header>
            <ul className="max-h-[38vh] divide-y divide-gray-50 overflow-auto">
              {pool.length === 0 && (
                <li className="px-4 py-8 text-center text-xs text-gray-400">No leads in view.</li>
              )}
              {pool.map((l) => {
                const callable = l.compliance ? l.compliance.callable : true;
                const phone = l.phones?.[0];
                const on = selected.has(l.podio_item_id);
                return (
                  <li
                    key={l.podio_item_id}
                    className={`flex items-center gap-3 px-4 py-2.5 text-sm transition-colors ${on ? "bg-blue-50/60" : "hover:bg-gray-50/60"}`}
                  >
                    <input type="checkbox" checked={on} onChange={() => toggle(l.podio_item_id)} />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-xs font-semibold text-gray-900">
                        {l.full_name || l.title || `#${l.podio_item_id}`}
                      </div>
                      <div className="truncate font-mono text-[11px] tnum text-gray-400">
                        {phone || "no phone"}
                        {l.market_state ? ` · ${l.market_state}` : ""}
                      </div>
                    </div>
                    <Badge ok={callable}>
                      {callable ? "callable" : l.compliance?.reasons?.[0] || "blocked"}
                    </Badge>
                  </li>
                );
              })}
            </ul>
          </section>
        </div>

        {/* Session overview + controls */}
        <div className="space-y-4">
          <section className="rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
            <h2 className="mb-1 text-xs font-bold text-gray-900">Session overview</h2>
            {stat("Total leads", total || nSel || "—")}
            {stat("Remaining", snap ? snap.queue_left : "—")}
            {stat("Lines", snap ? `${snap.effective_lines}/${snap.lines}` : lines, snap && snap.effective_lines < snap.lines ? "text-amber-600" : "text-gray-900")}
            {stat("Connected", snap?.counters.humans_bridged ?? 0, "text-emerald-600")}
            {stat("VM dropped", snap?.counters.vm_dropped ?? 0, "text-violet-600")}
            {stat("Abandoned", snap?.counters.humans_abandoned ?? 0, (snap?.counters.humans_abandoned ?? 0) > 0 ? "text-amber-600" : "text-gray-900")}
            <div className="mt-3">
              <div className="mb-1 flex justify-between text-[10px] font-semibold text-gray-400">
                <span>Progress</span>
                <span className="font-mono tnum">{progress}%</span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-gray-100">
                <div className="h-full rounded-full bg-blue-500 transition-all" style={{ width: `${progress}%` }} />
              </div>
            </div>
            {snap && snap.effective_lines < snap.lines && (
              <p className="mt-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[10px] font-medium text-amber-700">
                Abandonment governor active — single-line for the rest of this session (&gt;3% surplus humans).
              </p>
            )}
          </section>

          <section className="rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
            <h2 className="mb-3 text-xs font-bold text-gray-900">Setup</h2>
            <div className="space-y-3">
              <label className="block text-[11px] font-semibold text-gray-500">
                Lines
                <select
                  value={lines}
                  onChange={(e) => setLines(Number(e.target.value))}
                  disabled={!!sessionId}
                  className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                >
                  {[1, 2, 3, 4].map((n) => (
                    <option key={n} value={n}>{n} line{n > 1 ? "s" : ""}</option>
                  ))}
                </select>
              </label>
              <label className="block text-[11px] font-semibold text-gray-500">
                VM clip (MP3/WAV/AIFF — dropped on machines)
                <select
                  value={clipId}
                  onChange={(e) => setClipId(e.target.value === "" ? "" : Number(e.target.value))}
                  disabled={!!sessionId}
                  className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                >
                  <option value="">none — just hang up</option>
                  {clips.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
              </label>
              <label className="block text-[11px] font-semibold text-gray-500">
                Text before calling
                <select
                  value={smsTplId}
                  onChange={(e) => setSmsTplId(e.target.value === "" ? "" : Number(e.target.value))}
                  disabled={!!sessionId}
                  className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                >
                  <option value="">no — dial right away</option>
                  {templates.map((t) => (
                    <option key={t.id} value={t.id}>{t.title}</option>
                  ))}
                </select>
              </label>
              {smsTplId !== "" && (
                <label className="block text-[11px] font-semibold text-gray-500">
                  Wait after the text
                  <select
                    value={smsWait}
                    onChange={(e) => setSmsWait(Number(e.target.value))}
                    disabled={!!sessionId}
                    className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                  >
                    {[15, 30, 60, 120, 300].map((n) => (
                      <option key={n} value={n}>{n < 60 ? `${n} seconds` : `${n / 60} minute${n > 60 ? "s" : ""}`}</option>
                    ))}
                  </select>
                </label>
              )}
              <p className="text-[11px] leading-snug text-gray-500">
                If someone answers while you're busy, they hear who's calling, a callback number, and
                "press 9 to opt out" — never a silent hangup.
              </p>
              {surplusPolicy === "message" && (
                <label className="block text-[11px] font-semibold text-gray-500">
                  Busy-message intro clip (no sales pitch)
                  <select
                    value={surplusClipId}
                    onChange={(e) => setSurplusClipId(e.target.value === "" ? "" : Number(e.target.value))}
                    disabled={!!sessionId}
                    className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                  >
                    <option value="">spoken identification (default)</option>
                    {clips.map((c) => (
                      <option key={c.id} value={c.id}>{c.name}</option>
                    ))}
                  </select>
                </label>
              )}
              <div className="flex gap-2">
                <button
                  onClick={onStart}
                  disabled={busy != null || nSel === 0 || !!sessionId}
                  className="flex-1 rounded-lg bg-emerald-600 py-2 text-xs font-semibold text-white shadow-sm transition-colors hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {busy === "start" ? "Starting…" : `▶ Start (${nSel})`}
                </button>
                <button
                  onClick={onStop}
                  disabled={busy != null || !sessionId || !running}
                  className="flex-1 rounded-lg border border-rose-200 bg-white py-2 text-xs font-semibold text-rose-600 transition-colors hover:bg-rose-50 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {busy === "stop" ? "Stopping…" : "■ Stop session"}
                </button>
              </div>
              <p className="text-[10px] leading-relaxed text-gray-400">
                Start parks your softphone in the session conference — hanging up ends the whole
                session. The first human answer bridges to you; machines get the VM clip.
              </p>
            </div>
          </section>

          {snap && snap.actions.length > 0 && (
            <section className="rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
              <h2 className="mb-2 text-xs font-bold text-gray-900">Session log</h2>
              <ul className="max-h-32 space-y-1 overflow-auto text-[11px] leading-relaxed text-gray-500">
                {snap.actions
                  .slice()
                  .reverse()
                  .map((a, i) => (
                    <li key={i}>{a.msg}</li>
                  ))}
              </ul>
            </section>
          )}
          {excluded.length > 0 && (
            <ul className="rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-700">
              {excluded.map((x) => (
                <li key={x.lead_id}>⚠ #{x.lead_id}: {x.reasons.join(", ")}</li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm text-rose-600">{error}</div>
      )}
    </div>
  );
}


// DEV-ONLY demo leads for the ?powerdialer preview (no backend).
const stub = (
  podio_item_id: number,
  name: string,
  phone: string,
  state: string,
  callable: boolean,
  reason?: string,
): Lead => ({
  podio_item_id,
  full_name: name,
  title: name,
  phones: [phone],
  market_state: state,
  bucket: "today",
  compliance: { callable, reasons: reason ? [reason] : [] },
});

const STUB_LEADS: Lead[] = [
  // REAL, dialable test lead — the synthetic DB lead (9999999001) pointing at the
  // user's own allowlisted cell, so a live power-dial test is one checkbox. The 555
  // stubs below stay for layout; the allowlist excludes them at Start.
  stub(9999999001, "LIVE Test Lead (your cell)", "+14129323555", "PA", true),
  stub(2001, "Marcus Delgado", "(661) 555-0142", "CA", true),
  stub(2002, "Renata Okafor", "(770) 555-0188", "GA", true),
  stub(2003, "Walter Hsu", "(918) 555-0119", "OK", true),
  stub(2004, "Dolores Whitfield", "(330) 555-0173", "OH", true),
  stub(2005, "Theo Ramsey", "(239) 555-0150", "FL", false, "On DNC / suppression list"),
  stub(2006, "Priya Anand", "(480) 555-0166", "AZ", false, "Outside 8am–9pm local"),
];
