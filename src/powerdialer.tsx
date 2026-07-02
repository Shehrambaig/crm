// 4-line power-dialer board — TWO implementations behind one entry point:
//
//  * TwilioPowerDialerBoard (preferred) — the CRM's OWN Twilio account
//    (app/twilio_dialer.py): the agent's Device parks in a conference, the backend
//    REST-originates the lines with answering-machine detection, first human answer
//    is bridged in with real audio, machines get a server-side VM drop. Renders
//    whenever /api/dialer/config reports provider="twilio".
//
//  * LegacyPowerDialerBoard — the smrtPhone campaign puppet (run3). Kept as the
//    fallback while smrtPhone still owns the numbers; its audio bridge was never
//    captured (see the honest-boundary banner it renders).
import { useEffect, useRef, useState } from "react";
import {
  fetchDialerConfig,
  fetchVmRecordings,
  powerDialerRun,
  powerDialerSessions,
  powerDialerState,
  powerDialerStart,
  powerDialerPause,
  powerDialerTerminate,
  powerDialerLineVm,
  powerDialerOrchestrateStart,
  powerDialerOrchestrateState,
  powerDialerOrchestrateStop,
  twilioPdStart,
  twilioPdState,
  twilioPdStop,
  twilioPdLineVm,
  twilioPdLineHangup,
  fetchTemplates,
  type Lead,
  type PdRunResult,
  type PdSessionState,
  type PdOrchestrateSnapshot,
  type PdPhase,
  type SmsTemplate,
  type TwilioPdSnapshot,
  type VmRecording,
} from "./api";
import { connectPdSession, hangup as dialerHangup } from "./dialer";

const LINES = 4;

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

/** Entry point: picks the board for the active telephony provider. */
export function PowerDialerBoard({ leads, devStub = false }: { leads?: Lead[]; devStub?: boolean }) {
  // DEV preview: ?powerdialer&phonestub renders the Twilio board with no backend.
  const stubTwilio =
    devStub &&
    import.meta.env.DEV &&
    typeof location !== "undefined" &&
    new URLSearchParams(location.search).has("phonestub");
  const [provider, setProvider] = useState<"twilio" | "smrtphone" | null>(stubTwilio ? "twilio" : null);
  useEffect(() => {
    if (stubTwilio) return;
    fetchDialerConfig()
      .then((c) => setProvider(c.provider === "twilio" ? "twilio" : "smrtphone"))
      .catch(() => setProvider("smrtphone"));
  }, [stubTwilio]);
  if (provider === null) {
    return <div className="p-6 text-sm text-gray-400">Checking telephony provider…</div>;
  }
  if (provider === "twilio") {
    return <TwilioPowerDialerBoard leads={leads} devStub={devStub} />;
  }
  return <LegacyPowerDialerBoard leads={leads} devStub={devStub} />;
}

/** The CRM-owned Twilio multi-line dialer (real audio bridge, server-side VM drop). */
function TwilioPowerDialerBoard({ leads, devStub = false }: { leads?: Lead[]; devStub?: boolean }) {
  const pool = leads && leads.length ? leads : devStub ? STUB_LEADS : [];
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [lines, setLines] = useState(4);
  const [clips, setClips] = useState<VmRecording[]>([]);
  const [clipId, setClipId] = useState<number | "">("");
  const [surplusPolicy, setSurplusPolicy] = useState<"hangup" | "message">("hangup");
  const [surplusClipId, setSurplusClipId] = useState<number | "">("");
  const [templates, setTemplates] = useState<SmsTemplate[]>([]);
  const [smsTplId, setSmsTplId] = useState<number | "">("");
  const [smsWait, setSmsWait] = useState(60);
  const [busy, setBusy] = useState<null | "start" | "stop">(null);
  const [error, setError] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [snap, setSnap] = useState<TwilioPdSnapshot | null>(null);
  const [excluded, setExcluded] = useState<{ lead_id: string; reasons: string[] }[]>([]);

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

  const stat = (label: string, value: React.ReactNode, tone = "text-gray-900") => (
    <div className="flex items-baseline justify-between border-b border-gray-50 py-2 last:border-0">
      <span className="text-[11px] font-medium text-gray-400">{label}</span>
      <span className={`font-mono text-sm font-bold tnum ${tone}`}>{value}</span>
    </div>
  );

  return (
    <div className="mx-auto w-full max-w-[1200px] space-y-4 p-6 text-gray-800">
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
              <label className="block text-[11px] font-semibold text-gray-500">
                If a human answers while you're busy
                <select
                  value={surplusPolicy}
                  onChange={(e) => setSurplusPolicy(e.target.value as "hangup" | "message")}
                  disabled={!!sessionId}
                  className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                >
                  <option value="hangup">hang up (counts as abandoned)</option>
                  <option value="message">play the operator-busy message</option>
                </select>
              </label>
              {surplusPolicy === "message" && (
                <label className="block text-[11px] font-semibold text-gray-500">
                  Operator-busy clip
                  <select
                    value={surplusClipId}
                    onChange={(e) => setSurplusClipId(e.target.value === "" ? "" : Number(e.target.value))}
                    disabled={!!sessionId}
                    className="mt-1 w-full rounded-lg border border-gray-200 px-2.5 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
                  >
                    <option value="">same as the VM clip</option>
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

function LegacyPowerDialerBoard({ leads, devStub = false }: { leads?: Lead[]; devStub?: boolean }) {
  const pool = leads && leads.length ? leads : devStub ? STUB_LEADS : [];
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [batchValue, setBatchValue] = useState("ULTRA");
  const [busy, setBusy] = useState<null | "scope" | "start" | "pause">(null);
  const [result, setResult] = useState<PdRunResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [campaignId, setCampaignId] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sstate, setSstate] = useState<PdSessionState | null>(null);
  const [snap, setSnap] = useState<PdOrchestrateSnapshot | null>(null);

  const toggle = (id: number) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  // Poll session state while we have a live session id (the run3 board's heartbeat).
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  useEffect(() => {
    if (timer.current) clearInterval(timer.current);
    if (!sessionId) return;
    const tick = () => {
      powerDialerState(sessionId).then(setSstate).catch(() => {});
      powerDialerOrchestrateState(sessionId).then((s) => s && setSnap(s)).catch(() => {});
    };
    tick();
    timer.current = setInterval(tick, 3000);
    return () => {
      if (timer.current) clearInterval(timer.current);
    };
  }, [sessionId]);

  const resolveSession = async (cid?: string): Promise<string | null> => {
    try {
      const s = await powerDialerSessions(cid);
      if (s.campaign_id) setCampaignId(s.campaign_id);
      if (s.session_id) {
        setSessionId(s.session_id);
        return s.session_id;
      }
    } catch {
      /* no session yet / not authed — leave state readout empty */
    }
    return null;
  };

  const onScope = async () => {
    setBusy("scope");
    setError(null);
    try {
      const r = await powerDialerRun({
        podio_item_ids: [...selected],
        batch_value: batchValue,
        start: false,
      });
      setResult(r);
      setCampaignId(r.campaign_id);
      if (r.session_id) setSessionId(r.session_id);
      else await resolveSession(r.campaign_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const onStart = async () => {
    setBusy("start");
    setError(null);
    try {
      // No call_sid yet — the audio bridge is the pending live-test seam (see file header).
      const r = await powerDialerStart(campaignId ? { campaign_id: campaignId } : {});
      let sid = r.session_id ?? null;
      if (sid) setSessionId(sid);
      else sid = await resolveSession(campaignId ?? undefined);
      // Start the concurrent-dial policy: first answer bridges, machine/surplus → VM.
      if (sid && campaignId) {
        try {
          await powerDialerOrchestrateStart({ campaign_id: campaignId, session_id: sid });
        } catch {
          /* orchestrator start is best-effort; controls still work manually */
        }
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const onStop = async () => {
    if (sessionId) await powerDialerOrchestrateStop(sessionId).catch(() => {});
    setSnap(null);
  };

  const onPause = async () => {
    setBusy("pause");
    setError(null);
    try {
      await powerDialerPause(campaignId ?? undefined);
      await onStop(); // stop the concurrent-dial policy alongside pausing the queue
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const stats = sstate?.sessionStats || null;
  const dialing = stats?.dialing ?? 0;
  const connected = stats?.connected ?? 0;
  const phaseTile = (phase: PdPhase | null): { label: string; cls: string } => {
    switch (phase) {
      case "connected":
        return { label: "Connected", cls: "border-emerald-300 bg-emerald-50 text-emerald-800" };
      case "human":
        return { label: "Answered", cls: "border-emerald-300 bg-emerald-50 text-emerald-800" };
      case "machine":
        return { label: "Machine → VM", cls: "border-violet-300 bg-violet-50 text-violet-800" };
      case "vm_dropped":
        return { label: "VM dropped", cls: "border-violet-300 bg-violet-50 text-violet-800" };
      case "ringing":
        return { label: "Dialing…", cls: "border-sky-300 bg-sky-50 text-sky-800" };
      case "dead":
        return { label: "Ended", cls: "border-gray-200 bg-gray-50 text-gray-400" };
      default:
        return { label: "Idle", cls: "border-gray-200 bg-gray-50 text-gray-400" };
    }
  };
  type Tile = { label: string; cls: string; leadId?: string; active: boolean };
  const oLines = snap?.lines ?? [];
  // Prefer the orchestrator's real per-line phases; fall back to session counters until
  // line events flow (Pusher/capture-harness → /orchestrate/event).
  const tiles: Tile[] =
    oLines.length > 0
      ? Array.from({ length: Math.max(LINES, oLines.length) }, (_, i) => {
          const ln = oLines[i];
          if (!ln) return { ...phaseTile(null), active: false };
          const active = !!ln.phase && ln.phase !== "dead" && ln.phase !== "vm_dropped";
          return { ...phaseTile(ln.phase), leadId: ln.lead_id, active };
        })
      : Array.from({ length: LINES }, (_, i) => {
          if (i < connected) return { ...phaseTile("connected"), active: true };
          if (i < connected + dialing) return { ...phaseTile("ringing"), active: false };
          return { ...phaseTile(null), active: false };
        });

  const nSel = selected.size;

  return (
    <div className="mx-auto max-w-5xl p-6 text-gray-800">
      <div className="mb-4 flex items-baseline justify-between">
        <h1 className="text-lg font-semibold">Power Dialer — {LINES} lines</h1>
        <span className="text-xs text-gray-500">
          campaign {campaignId ?? "(SMRTSTUDIO_CAMPAIGN_ID)"}
          {sessionId ? ` · session ${sessionId}` : ""}
        </span>
      </div>

      <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
        <b>Policy is live; two seams pending a real run.</b> First answer bridges to the
        operator, and machine / surplus‑answer lines get a VM drop + hang‑up
        (orchestrator). Remaining: (1) the <b>audio bridge</b> — browser won’t hear the
        bridged leg until the smrtPhone capability token (Device <code>user_&lt;id&gt;</code>)
        is wired; (2) the <b>line‑event mapping</b> — tiles fall back to session counters
        until smrtPhone’s per‑line events are fed to the orchestrator (Pusher/capture →
        <code>/orchestrate/event</code>).
      </div>

      <div className="grid grid-cols-5 gap-4">
        {/* Playlist */}
        <div className="col-span-3 rounded-md border border-gray-200">
          <div className="flex items-center justify-between border-b border-gray-100 px-3 py-2 text-xs text-gray-500">
            <span>Playlist — pick the leads to dial</span>
            <span>{nSel} selected</span>
          </div>
          <ul className="max-h-[46vh] divide-y divide-gray-100 overflow-auto">
            {pool.length === 0 && (
              <li className="px-3 py-6 text-center text-sm text-gray-400">No leads in view.</li>
            )}
            {pool.map((l) => {
              const callable = l.compliance ? l.compliance.callable : true;
              const phone = l.phones?.[0];
              const on = selected.has(l.podio_item_id);
              return (
                <li
                  key={l.podio_item_id}
                  className={"flex items-center gap-3 px-3 py-2 text-sm " + (on ? "bg-sky-50" : "")}
                >
                  <input type="checkbox" checked={on} onChange={() => toggle(l.podio_item_id)} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{l.full_name || l.title || `#${l.podio_item_id}`}</div>
                    <div className="truncate text-xs text-gray-500">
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
        </div>

        {/* Controls */}
        <div className="col-span-2 space-y-4">
          <div className="rounded-md border border-gray-200 p-3">
            <label className="block text-xs font-medium text-gray-500">Batch tag (Podio category value)</label>
            <input
              value={batchValue}
              onChange={(e) => setBatchValue(e.target.value)}
              className="mt-1 w-full rounded border border-gray-300 px-2 py-1 text-sm"
              placeholder="ULTRA"
            />
            <button
              onClick={onScope}
              disabled={busy != null || nSel === 0 || !batchValue.trim()}
              className="mt-3 w-full rounded bg-gray-900 py-1.5 text-sm font-medium text-white disabled:opacity-40"
            >
              {busy === "scope" ? "Scoping…" : `Scope & import ${nSel} lead${nSel === 1 ? "" : "s"}`}
            </button>
            <div className="mt-2 flex gap-2">
              <button
                onClick={onStart}
                disabled={busy != null}
                className="flex-1 rounded bg-emerald-600 py-1.5 text-sm font-medium text-white disabled:opacity-40"
              >
                {busy === "start" ? "Starting…" : "Start"}
              </button>
              <button
                onClick={onPause}
                disabled={busy != null}
                className="flex-1 rounded border border-gray-300 py-1.5 text-sm font-medium disabled:opacity-40"
              >
                {busy === "pause" ? "Pausing…" : "Pause"}
              </button>
            </div>
          </div>

          {/* Line tiles — first answer bridges to the operator; machine / surplus → VM */}
          <div className="grid grid-cols-2 gap-2">
            {tiles.map((t, i) => (
              <div key={i} className={"rounded-md border px-2 py-3 text-center text-xs font-medium " + t.cls}>
                <div className="text-[10px] uppercase tracking-wide opacity-60">Line {i + 1}</div>
                <div>{t.label}</div>
                {t.leadId && t.active && campaignId && (
                  <div className="mt-1 flex justify-center gap-2 text-[10px]">
                    <button className="underline" onClick={() => powerDialerLineVm(campaignId, t.leadId!)}>
                      VM
                    </button>
                    <button className="underline" onClick={() => powerDialerTerminate(campaignId, t.leadId!)}>
                      End
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
          {(stats || snap) && (
            <div className="rounded-md border border-gray-200 px-3 py-2 text-xs text-gray-600">
              {stats && (
                <div>
                  state <b>{stats.lastState ?? "—"}</b> · dialing {dialing} · connected {connected}
                  {typeof stats.total === "number" ? ` · queue ${stats.total}` : ""}
                </div>
              )}
              {snap && (
                <div className="mt-1">
                  VM dropped <b>{snap.vm_dropped}</b>
                  {snap.connected_lead ? ` · operator on line ${snap.connected_lead}` : " · operator free"}
                </div>
              )}
            </div>
          )}
          {snap && snap.actions.length > 0 && (
            <ul className="max-h-24 overflow-auto rounded-md border border-gray-200 px-3 py-2 text-[11px] text-gray-500">
              {snap.actions
                .slice()
                .reverse()
                .map((a, i) => (
                  <li key={i}>
                    {a.action} · line {a.lead_id}
                    {a.reason ? ` (${a.reason})` : ""}
                    {a.error ? ` — ${a.error}` : ""}
                  </li>
                ))}
            </ul>
          )}
        </div>
      </div>

      {error && (
        <div className="mt-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>
      )}

      {result && (
        <div className="mt-4 space-y-2 rounded-md border border-gray-200 p-3 text-sm">
          <div className="flex flex-wrap gap-x-6 gap-y-1">
            <span>callable <b>{result.callable.length}</b></span>
            <span>tagged <b>{result.tagged.length}</b></span>
            <span>imported <b>{result.imported ?? "—"}</b></span>
            <span>skipped <b>{result.skipped ?? "—"}</b></span>
            <span>blocked <b>{result.blocked.length}</b></span>
            <span>started <b>{result.started ? "yes" : "no"}</b></span>
          </div>
          {result.blocked.length > 0 && (
            <ul className="text-xs text-amber-700">
              {result.blocked.map((b) => (
                <li key={b.podio_item_id}>
                  ⚠ {b.name || `#${b.podio_item_id}`}: {b.reasons.join(", ")}
                </li>
              ))}
            </ul>
          )}
          {result.tag_errors.length > 0 && (
            <ul className="text-xs text-red-700">
              {result.tag_errors.map((t) => (
                <li key={t.podio_item_id}>
                  tag failed #{t.podio_item_id}: {t.error}
                </li>
              ))}
            </ul>
          )}
          {result.warning && <div className="text-xs text-amber-700">{result.warning}</div>}
        </div>
      )}
    </div>
  );
}

/* Dev-harness stub so `?powerdialer` renders standalone (no live Podio/backend). */
const stub = (
  podio_item_id: number,
  full_name: string,
  phone: string,
  market_state: string,
  callable: boolean,
  reason?: string,
): Lead => ({
  podio_item_id,
  full_name,
  phones: [phone],
  market_state,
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
