import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Lead, Strategy } from "./api";
import { displayName, firstPhone, money, place, tempMeta, type Disposition } from "./lib";
import { CoachCard, CoachToggle, useCoach, useCoachEnabled } from "./coach";
import { useDialer, type DialerStatus } from "./dialer";
import { fetchPlans, fetchPlaylists, playPlaylist, previewPlaylist, type AgendaPlan, type Playlist } from "./agendas";
import { colorOf } from "./libraryKit";

/* ============================================================================
 * Playlist — the guided auto-dial run. Setup (strategy + queue) → CallMode (run
 * bar, queue rail, live call + NEPQ coach + per-lead disposition, run summary).
 *
 * Wired to REAL data: the strategy picker reads the saved strategies, the queue
 * is the desk's current callable view, and each disposition is logged through
 * the desk's real `postDisposition` path (`onDispose`). The per-lead phase
 * progression is presented here; live audio routes through the existing dialer
 * module (the `onPlaceCall` seam) when a run is driven against Twilio.
 * ========================================================================== */

export interface PlaylistRun {
  active: boolean;
  strategy: string;
  total: number;
  idx: number;
  leadName: string;
  phase: string;
}

const Ic = ({ d, s = 16, sw = 1.9, fill = "none" }: { d: ReactNode; s?: number; sw?: number; fill?: string }) => (
  <svg width={s} height={s} viewBox="0 0 24 24" fill={fill} stroke={fill === "none" ? "currentColor" : "none"} strokeWidth={sw} strokeLinecap="round" strokeLinejoin="round" className="block shrink-0">
    {d}
  </svg>
);
const I = {
  bolt: <path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" />,
  play: <path d="M7 4v16l13-8z" />,
  pause: (<><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></>),
  skip: (<><path d="M5 4l10 8-10 8z" /><rect x="17" y="4" width="2.5" height="16" rx="1" /></>),
  stop: <rect x="6" y="6" width="12" height="12" rx="2" />,
  phone: <path d="M11 5 6 9H2v6h4l5 4z" />,
  mic: <path d="M12 2a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3zM19 10a7 7 0 0 1-14 0M12 17v4" />,
  vm: (<><rect x="2" y="9" width="20" height="9" rx="4.5" /><circle cx="7" cy="13.5" r="2.4" /><circle cx="17" cy="13.5" r="2.4" /></>),
  send: <path d="M3 11l18-8-8 18-2-8z" />,
  shield: <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />,
  clock: (<><circle cx="12" cy="12" r="9" /><path d="M12 7v5l2.5 2" /></>),
  x: <path d="M6 6l12 12M18 6 6 18" />,
  check: <path d="M5 13l4 4L19 7" />,
  grip: (<><circle cx="9" cy="6" r="1.4" /><circle cx="9" cy="12" r="1.4" /><circle cx="9" cy="18" r="1.4" /><circle cx="15" cy="6" r="1.4" /><circle cx="15" cy="12" r="1.4" /><circle cx="15" cy="18" r="1.4" /></>),
  filter: <path d="M3 5h18l-7 8v6l-4-2v-4z" />,
  pin: <path d="M9 4v6L7 13v2h4v6l1 1 1-1v-6h4v-2l-2-3V4z" />,
  text: <path d="M21 11.5a8.5 8.5 0 0 1-12 7.7L3 21l1.8-6A8.5 8.5 0 1 1 21 11.5z" />,
  arrow: <path d="M5 12h14M13 6l6 6-6 6" />,
};

const fmt = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
const STAGES = ["Connect", "Problem", "Solution", "Conseq.", "Commit"];
const DISPOS: Disposition[] = ["No Answer", "Left VM", "Callback", "Appt Set", "Not Interested", "DNC"];

type Phase = "dialing" | "ringing" | "connected" | "noanswer" | "texting" | "voicemail" | "skipped" | "paused" | "waiting";
const PHASE: Record<Phase, { label: string; dot: string; pulse: boolean }> = {
  dialing: { label: "Dialing", dot: "bg-blue-500", pulse: true },
  ringing: { label: "Ringing", dot: "bg-blue-500", pulse: true },
  connected: { label: "Connected", dot: "bg-emerald-500", pulse: true },
  noanswer: { label: "No answer", dot: "bg-amber-500", pulse: false },
  texting: { label: "Texting", dot: "bg-amber-500", pulse: true },
  voicemail: { label: "Voicemail", dot: "bg-amber-500", pulse: false },
  skipped: { label: "Skipped", dot: "bg-rose-600", pulse: false },
  waiting: { label: "Waiting", dot: "bg-gray-400", pulse: false },
  paused: { label: "Paused", dot: "bg-gray-400", pulse: false },
};

type Step = "call" | "sms" | "vm";
const STEP_META: Record<Step, { icon: ReactNode; label: (n: number) => string }> = {
  call: { icon: I.phone, label: (n) => `Call #${n}` },
  sms: { icon: I.text, label: () => "SMS" },
  vm: { icon: I.vm, label: () => "Drop VM" },
};
function cadenceOf(s?: Strategy | null): Step[] {
  if (!s) return ["call", "call", "sms", "vm"];
  const steps: Step[] = [];
  for (let i = 0; i < Math.min(Math.max(1, s.max_attempts), 4); i++) steps.push("call");
  if (s.sms_enabled || s.sms_before_call) steps.push("sms");
  if (s.vm_recording_id) steps.push("vm");
  return steps;
}

function tempPill(t?: string | null) {
  const m = tempMeta(t);
  return (
    <span className={`inline-flex items-center rounded-full px-1.5 py-px text-[9px] font-bold tracking-wide ${m.badge}`}>{m.label.toUpperCase()}</span>
  );
}

function Btn({ children, onClick, ink, danger, ghost, disabled }: { children: ReactNode; onClick?: () => void; ink?: boolean; danger?: boolean; ghost?: boolean; disabled?: boolean }) {
  const cls = disabled
    ? "border-gray-200 bg-gray-100 text-gray-400 cursor-not-allowed"
    : ink
    ? "border-gray-900 bg-gray-900 text-white hover:bg-black"
    : danger
    ? "border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100"
    : ghost
    ? "border-transparent bg-transparent text-gray-500 hover:text-gray-800"
    : "border-gray-200 bg-white text-gray-700 hover:bg-gray-50";
  return (
    <button onClick={onClick} disabled={disabled} className={`inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border px-3 py-1.5 text-[12px] font-semibold transition-colors ${cls}`}>
      {children}
    </button>
  );
}

export interface PlaylistProps {
  strategies: Strategy[];
  pickStrategyId: number | null;
  onPickStrategy: (id: number | null) => void;
  /** per-lead pattern map from a played mixed-pattern playlist — the run
   * switches to each lead's own pattern, falling back to the picked one */
  leadStrategies?: Record<string, number>;
  leads: Lead[]; // the desk's current callable candidates (sorted)
  worked: Record<number, Disposition>;
  onDispose: (leadId: number, d: Disposition) => void;
  onBackToDesk: () => void;
  onRunChange: (run: PlaylistRun | null) => void;
  startInRun?: boolean;
  onOpenFullCoach: () => void;
  /** Play an assigned agenda block → loads its task (leads + strategy) into the run. */
  onOpenAgenda?: (taskId: number) => void;
  /** A parallel pattern (parallel_lines > 1) hands the run to the multi-line Power Dialer. */
  onParallelRun?: (leads: Lead[], strategy: Strategy) => void;
  meName?: string;
}

export function PlaylistView(props: PlaylistProps) {
  const [running, setRunning] = useState(!!props.startInRun);
  // snapshot the queue at run start so desk refreshes don't reshuffle a live run
  const [queue, setQueue] = useState<Lead[]>(props.leads);
  useEffect(() => {
    if (!running) setQueue(props.leads);
  }, [props.leads, running]);

  const strat = props.strategies.find((s) => s.id === props.pickStrategyId) ?? props.strategies[0] ?? null;

  if (running) {
    return (
      <CallMode
        queue={queue}
        strategy={strat}
        strategies={props.strategies}
        leadStrategies={props.leadStrategies}
        worked={props.worked}
        onDispose={props.onDispose}
        onBackToDesk={() => {
          props.onRunChange(null);
          props.onBackToDesk();
        }}
        onStop={() => {
          props.onRunChange(null);
          setRunning(false);
        }}
        onRunChange={props.onRunChange}
        onOpenFullCoach={props.onOpenFullCoach}
      />
    );
  }
  return (
    <Setup
      strategies={props.strategies}
      pickId={strat?.id ?? null}
      onPick={props.onPickStrategy}
      queue={queue}
      strategy={strat}
      onBackToDesk={props.onBackToDesk}
      onPlay={() => {
        // parallel pattern → the multi-line Power Dialer hosts the run instead
        if (strat && strat.parallel_lines > 1 && props.onParallelRun) {
          props.onParallelRun(queue, strat);
          return;
        }
        setRunning(true);
      }}
      onOpenAgenda={props.onOpenAgenda}
      meName={props.meName}
    />
  );
}

/* ------------------------------- MY DAY ------------------------------- */
// The v2 layered model surfaces here: agendas (ordered playlists) assigned to
// or visible to this rep, plus every playlist they can play. Play resolves the
// playlist's filters LIVE into a fresh crm.tasks run and loads it.
function MyDay(props: { onOpen: (taskId: number) => void }) {
  const [plans, setPlans] = useState<AgendaPlan[]>([]);
  const [pls, setPls] = useState<Playlist[]>([]);
  const [counts, setCounts] = useState<Record<number, number>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  useEffect(() => {
    let alive = true;
    Promise.all([fetchPlans(), fetchPlaylists()])
      .then(([ps, pl]) => {
        if (!alive) return;
        setPlans(ps);
        setPls(pl);
        pl.forEach((p) =>
          previewPlaylist(p.filter_ids)
            .then((n) => alive && setCounts((c) => ({ ...c, [p.id]: n })))
            .catch(() => {}),
        );
      })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  const byId = new Map(pls.map((p) => [p.id, p]));
  const play = async (p: Playlist) => {
    setBusyId(p.id);
    try {
      const r = await playPlaylist(p.id);
      if (r.task_id) props.onOpen(r.task_id);
    } catch { /* toast-less: button re-enables */ } finally {
      setBusyId(null);
    }
  };
  if (!plans.length && !pls.length) return null;
  const playlistRow = (p: Playlist, idx?: number) => {
    const n = counts[p.id];
    return (
      <div key={`${p.id}-${idx ?? "solo"}`} className="flex items-center gap-3 bg-white p-3.5">
        <span className={`h-9 w-1.5 shrink-0 rounded-full ${colorOf(p.color).bar}`} />
        <div className="min-w-0 flex-1">
          {idx != null && <div className="text-[10px] font-bold uppercase tracking-wider text-gray-400">Step {idx + 1}</div>}
          <div className="truncate text-[13.5px] font-semibold text-gray-900">{p.name}</div>
          <div className="text-[11px] tabular-nums text-gray-400">{n == null ? "counting…" : `${n} lead${n === 1 ? "" : "s"} right now`}</div>
        </div>
        <Btn ink onClick={() => play(p)} disabled={busyId != null || n === 0}>
          <Ic d={I.play} s={12} fill="currentColor" /> {busyId === p.id ? "Loading…" : "Play"}
        </Btn>
      </div>
    );
  };
  const inPlans = new Set(plans.flatMap((pl) => pl.playlist_ids));
  const standalone = pls.filter((p) => !inPlans.has(p.id));
  return (
    <div className="mb-4 overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
      <div className="flex items-center gap-2 border-b border-gray-100 px-[18px] py-3">
        <span className="grid h-6 w-6 place-items-center rounded-full bg-violet-100 text-violet-600"><Ic d={I.bolt} s={13} /></span>
        <h3 className="text-[13px] font-bold text-gray-900">My day</h3>
        <span className="text-[11px] font-medium text-gray-400">Play resolves a fresh list every time</span>
      </div>
      {plans.map((plan) => (
        <div key={plan.id} className="border-b border-gray-100 last:border-0">
          <div className="bg-gray-50/70 px-[18px] py-1.5 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">{plan.name}</div>
          <div className="grid grid-cols-1 gap-px bg-gray-100 sm:grid-cols-3">
            {plan.playlist_ids.map((id, i) => { const p = byId.get(id); return p ? playlistRow(p, i) : null; })}
          </div>
        </div>
      ))}
      {standalone.length > 0 && (
        <div>
          {plans.length > 0 && <div className="bg-gray-50/70 px-[18px] py-1.5 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Playlists</div>}
          <div className="grid grid-cols-1 gap-px bg-gray-100 sm:grid-cols-3">
            {standalone.map((p) => playlistRow(p))}
          </div>
        </div>
      )}
    </div>
  );
}

/* ----------------------------- SETUP ----------------------------- */
function Setup(props: {
  strategies: Strategy[];
  pickId: number | null;
  onPick: (id: number | null) => void;
  queue: Lead[];
  strategy: Strategy | null;
  onBackToDesk: () => void;
  onPlay: () => void;
  onOpenAgenda?: (taskId: number) => void;
  meName?: string;
}) {
  const callable = props.queue.filter((l) => l.compliance?.callable ?? true).length;
  const s = props.strategy;
  return (
    <div className="min-h-0 flex-1 overflow-auto">
      <div className="mx-auto max-w-[1180px] px-6 py-6">
        <div className="mb-4 flex items-baseline gap-2.5">
          <button onClick={props.onBackToDesk} className="mr-0.5 inline-flex items-center gap-1.5 text-[12px] font-semibold text-gray-500 hover:text-gray-800">← Desk</button>
          <h1 className="m-0 text-xl font-extrabold tracking-tight text-gray-900">Playlist</h1>
          <span className="text-[12px] font-semibold uppercase tracking-wide text-gray-400">Acquisitions Desk · Auto-dial run</span>
        </div>

        {props.onOpenAgenda && <MyDay onOpen={props.onOpenAgenda} />}

        {/* strategy card */}
        <div className="mb-4 overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
          <div className="flex items-center gap-3 border-b border-gray-100 px-[18px] py-4">
            <span className="grid h-[38px] w-[38px] place-items-center rounded-[11px] bg-gray-900 text-white">
              <Ic d={I.bolt} s={18} />
            </span>
            <div className="flex-1">
              <div className="mb-0.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">Strategy</div>
              {props.strategies.length > 0 ? (
                <select
                  value={props.pickId ?? ""}
                  onChange={(e) => props.onPick(e.target.value ? Number(e.target.value) : null)}
                  className="cursor-pointer border-none bg-transparent p-0 text-[15px] font-bold text-gray-900 outline-none"
                >
                  {props.strategies.map((st) => (
                    <option key={st.id} value={st.id}>{st.name}</option>
                  ))}
                </select>
              ) : (
                <div className="text-[15px] font-bold text-gray-400">No strategies — create one on Set Strategy</div>
              )}
            </div>
            <Btn ink onClick={props.onPlay} disabled={callable === 0}>
              <Ic d={I.play} s={15} fill="currentColor" /> Play&nbsp;&nbsp;{callable}
            </Btn>
          </div>
          <div className="grid grid-cols-4 gap-px bg-gray-100">
            <StratCol label="Filters" icon={I.filter} items={["Playlist / agenda leads", "Compliance-gated"]} />
            <StratCol label="Order" icon={I.send} items={["Playlist order", "Hottest first by default"]} />
            <StratCol
              label="Cadence"
              icon={I.clock}
              items={s ? [`${s.max_attempts}× call`, `Retry ${s.delay_min_sec}–${s.delay_max_sec}s`, s.sms_enabled ? "Text on no-answer" : "No SMS fallback"] : ["Call → text on no-answer", "Retry, then move on"]}
            />
            <StratCol label="Compliance" icon={I.shield} items={["Skip after-hours", "Skip DNC / suppressed", "Quiet-hours aware"]} />
          </div>
        </div>
      </div>
    </div>
  );
}
function StratCol({ label, items, icon }: { label: string; items: string[]; icon: ReactNode }) {
  return (
    <div className="bg-white px-[18px] py-3">
      <div className="mb-2 flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">
        <Ic d={icon} s={12} /> {label}
      </div>
      {items.map((t, i) => (
        <div key={i} className={`mb-1 text-[12px] ${i === 0 ? "font-semibold text-gray-900" : "font-medium text-gray-500"}`}>{t}</div>
      ))}
    </div>
  );
}

/* ----------------------------- CALL MODE ----------------------------- */
function CallMode(props: {
  queue: Lead[];
  strategy: Strategy | null;
  strategies?: Strategy[];
  leadStrategies?: Record<string, number>;
  worked: Record<number, Disposition>;
  onDispose: (leadId: number, d: Disposition) => void;
  onBackToDesk: () => void;
  onStop: () => void;
  onRunChange: (run: PlaylistRun | null) => void;
  onOpenFullCoach: () => void;
}) {
  const { queue } = props;
  const [idx, setIdx] = useState(0);
  const [phase, setPhase] = useState<Phase>("dialing");
  const [paused, setPaused] = useState(false);
  const [callSecs, setCallSecs] = useState(0);
  const [ratio, setRatio] = useState(36);
  const [dispos, setDispos] = useState<Record<number, Disposition>>({});
  const [justConnected, setJustConnected] = useState(false);
  const [awaitDispo, setAwaitDispo] = useState(false); // call attempt finished; awaiting the rep's disposition
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dialedLeads = useRef<Set<number>>(new Set()); // dial each lead at most once (survives StrictMode remount)
  const liveRef = useRef(false);                       // did this call reach a live (oncall) state
  const prevStatus = useRef<DialerStatus>("ready");

  const dialer = useDialer(); // real in-browser Twilio Device — same audio path the Desk uses
  const lead = queue[idx];
  const blocked = !!lead && !(lead.compliance?.callable ?? true);
  // seamless per-lead pattern switch: a played playlist maps each lead to the
  // pattern of the filter it came from; leads without an entry use the run's
  // picked strategy. Drives the run-bar name + cadence stepper lead-by-lead.
  const leadSid = lead ? props.leadStrategies?.[String(lead.podio_item_id)] : undefined;
  const strat = (leadSid != null && (props.strategies || []).find((s) => s.id === leadSid)) || props.strategy;
  const cadence = cadenceOf(strat);
  const strategyName = strat?.name ?? "Auto-dial run";
  const live = dialer.status === "oncall"; // truly connected to the seller (real audio)

  // (re)initialise per-lead UI state
  useEffect(() => {
    setCallSecs(0);
    setRatio(36);
    setJustConnected(false);
    setAwaitDispo(false);
    liveRef.current = false;
    setPhase(blocked ? "skipped" : "dialing");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idx]);

  // place a REAL call when we arrive at a callable lead (once per lead; pause holds it)
  useEffect(() => {
    if (!lead || blocked || paused || awaitDispo) return;
    if (dialedLeads.current.has(lead.podio_item_id)) return;
    const phone = firstPhone(lead);
    if (!phone) { setAwaitDispo(true); setPhase("connected"); return; } // nothing to dial → disposition
    dialedLeads.current.add(lead.podio_item_id);
    setPhase("dialing");
    // the pattern's caller-number pool: sticky per lead (empty pool → browser pick)
    const callerId = dialer.stickyCallerId(strat?.caller_numbers ?? [], phone);
    dialer
      .placeCall(phone, { podioItemId: lead.podio_item_id, name: displayName(lead), callerId, state: lead.market_state })
      .catch((e) => {
        console.warn("[playlist] call failed:", e?.message || e);
        setAwaitDispo(true);          // blocked/error → let the rep log it and move on
        setPhase("connected");
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idx, paused, blocked, lead, awaitDispo]);

  // map the REAL dialer status → the run phase; surface disposition once the attempt ends
  useEffect(() => {
    const prev = prevStatus.current;
    const st = dialer.status;
    prevStatus.current = st;
    if (blocked || awaitDispo) return;
    if (st === "connecting") setPhase("dialing");
    else if (st === "ringing") setPhase("ringing");
    else if (st === "oncall") {
      setPhase("connected");
      if (!liveRef.current) { liveRef.current = true; setJustConnected(true); }
    } else if (
      (st === "ready" || st === "offline" || st === "error") &&
      (prev === "oncall" || prev === "ringing" || prev === "connecting")
    ) {
      setAwaitDispo(true);            // the call attempt just ended (answered or not) → log it
      setPhase("connected");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dialer.status]);

  function advance(disposition?: Disposition) {
    if (timer.current) clearTimeout(timer.current);
    dialer.hangup();                  // end the live call if it's still up
    dialer.clearLastCall();
    liveRef.current = false;
    setAwaitDispo(false);
    if (lead && disposition) {
      setDispos((d) => ({ ...d, [lead.podio_item_id]: disposition }));
      props.onDispose(lead.podio_item_id, disposition);
    }
    setIdx((i) => i + 1);
  }

  // compliance auto-skip still advances on a short timer (no call placed)
  useEffect(() => {
    if (timer.current) clearTimeout(timer.current);
    if (paused || !lead) return;
    if (phase === "skipped") timer.current = setTimeout(() => advance(), 1500);
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, idx, paused]);

  // fade the "picked up" banner
  useEffect(() => {
    if (!justConnected) return;
    const t = setTimeout(() => setJustConnected(false), 2600);
    return () => clearTimeout(t);
  }, [justConnected]);

  // real call timer + (cosmetic) talk-ratio drift while live on the call
  useEffect(() => {
    if (!live || paused) return;
    const t = setInterval(() => setCallSecs((s) => s + 1), 1000);
    const r = setInterval(() => setRatio((x) => Math.max(24, Math.min(58, x + (Math.random() * 8 - 4)))), 1400);
    return () => {
      clearInterval(t);
      clearInterval(r);
    };
  }, [live, paused]);

  // hang up if the rep leaves the run mid-call
  useEffect(() => () => { dialer.hangup(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // publish run progress for the Desk resume bar
  useEffect(() => {
    if (!lead) {
      props.onRunChange(null);
      return;
    }
    props.onRunChange({
      active: true,
      strategy: strategyName,
      total: queue.length,
      idx,
      leadName: displayName(lead),
      phase: paused ? "paused" : phase,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idx, phase, paused, lead]);

  // coach runs ONLY while truly on the call — real seller audio, real cards
  const [coachOn, setCoachOn] = useCoachEnabled();
  const coach = useCoach({ active: live && !paused && coachOn, lead, callSecs });
  const card = coach[0] ?? null;
  const over = ratio > 42;
  const ph = PHASE[paused ? "paused" : phase];

  // run complete
  if (!lead) {
    const worked = Object.keys(dispos).length;
    return (
      <div className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto max-w-[560px] px-6 py-14 text-center">
          <div className="mb-3.5 inline-grid h-14 w-14 place-items-center rounded-full bg-emerald-50 text-emerald-600">
            <Ic d={I.check} s={26} sw={2.4} />
          </div>
          <h1 className="m-0 mb-1.5 text-[22px] font-extrabold">Run complete</h1>
          <p className="m-0 mb-4 text-[13px] text-gray-500">Worked {worked} of {queue.length} leads in this Playlist.</p>
          <div className="mb-4 overflow-hidden rounded-xl border border-gray-200 bg-white text-left">
            {queue.map((l, i) => (
              <div key={l.podio_item_id} className={`flex items-center gap-2.5 px-3.5 py-2.5 text-[12.5px] ${i < queue.length - 1 ? "border-b border-gray-100" : ""}`}>
                <span className="font-semibold text-gray-900">{displayName(l)}</span>
                <span className={`ml-auto font-semibold ${dispos[l.podio_item_id] ? "text-gray-700" : "text-gray-400"}`}>{dispos[l.podio_item_id] || "—"}</span>
              </div>
            ))}
          </div>
          <div className="flex justify-center gap-2">
            <Btn ink onClick={props.onStop}>Back to Playlist</Btn>
            <Btn onClick={props.onBackToDesk}>← Desk</Btn>
          </div>
        </div>
      </div>
    );
  }

  const stepName = blocked ? "Compliance" : STEP_META[cadence[0]].label(1);
  const heading = live ? "Connected" : awaitDispo ? "Call ended — log it" : phase === "skipped" ? "Skipped" : `${stepName} · ${ph.label}`;
  const note = lead.ai_summary || lead.latest_conv_notes;

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* run bar */}
      <div className="flex shrink-0 items-center gap-3.5 bg-gray-900 px-[18px] py-3 text-white">
        <span className="inline-flex items-center gap-1.5 text-[13px] font-bold"><Ic d={I.bolt} s={15} /> {strategyName}</span>
        <span className="inline-flex items-center gap-2">
          <span className="font-mono text-[12px] text-white/60">Lead {idx + 1}/{queue.length}</span>
          <span className="h-[5px] w-[120px] overflow-hidden rounded-full bg-white/15">
            <span className="block h-full bg-white" style={{ width: `${(idx / queue.length) * 100}%` }} />
          </span>
        </span>
        <span className="inline-flex items-center gap-1.5 rounded-full bg-white/10 px-2.5 py-1 text-[11.5px] font-bold">
          <span className={`h-[7px] w-[7px] rounded-full ${ph.dot} ${ph.pulse && !paused ? "animate-pulse" : ""}`} /> {heading}
        </span>
        {live && !paused && (
          <span className="inline-flex items-center gap-1.5 text-[11.5px]">
            <span className={`text-[10px] font-bold uppercase tracking-wider ${over ? "text-amber-400" : "text-white/50"}`}>Talk</span>
            <span className="flex h-[5px] w-16 overflow-hidden rounded-full bg-white/15">
              <span className={`h-full ${over ? "bg-amber-400" : "bg-white/70"}`} style={{ width: `${ratio}%` }} />
            </span>
            <span className={`font-mono ${over ? "text-amber-400" : "text-white/70"}`}>{Math.round(ratio)}%</span>
          </span>
        )}
        <div className="ml-auto flex items-center gap-2">
          <RunBtn onClick={() => setPaused((p) => !p)} d={paused ? I.play : I.pause} label={paused ? "Resume" : "Pause"} fill={paused} />
          <RunBtn onClick={() => advance("No Answer")} d={I.skip} label="Skip" fill />
          <button onClick={() => { dialer.hangup(); props.onStop(); }} className="inline-flex items-center gap-1.5 rounded-lg border border-white/20 px-3 py-1.5 text-[12px] font-semibold text-white">
            <Ic d={I.stop} s={13} fill="currentColor" /> Stop
          </button>
          <button onClick={() => { dialer.hangup(); props.onBackToDesk(); }} className="inline-flex items-center gap-1.5 rounded-lg border border-white/20 px-3 py-1.5 text-[12px] font-semibold text-white/85">← Desk</button>
        </div>
      </div>

      <div className="grid min-h-0 flex-1 grid-cols-[260px_1fr_320px]">
        {/* QUEUE rail */}
        <div className="flex min-h-0 flex-col border-r border-gray-200 bg-white">
          <div className="flex items-center gap-2 border-b border-gray-100 px-4 py-3">
            <span className="text-[12px] font-bold text-gray-900">Up Next</span>
            <span className="text-[10px] font-bold uppercase tracking-wider text-gray-400">{Math.max(0, queue.length - idx - 1)} left</span>
          </div>
          <div className="scroll flex-1 overflow-y-auto">
            {queue.map((l, i) => {
              const isCur = i === idx;
              const done = i < idx;
              const lblocked = !(l.compliance?.callable ?? true);
              return (
                <div key={l.podio_item_id} className={`flex items-center gap-2.5 border-b border-gray-100 px-4 py-2.5 ${isCur ? "bg-gray-900 text-white" : ""} ${done ? "opacity-50" : ""}`}>
                  {done ? (
                    <span className="text-emerald-500"><Ic d={I.check} s={14} sw={2.4} /></span>
                  ) : isCur ? (
                    <span className={`ml-0.5 h-[7px] w-[7px] rounded-full ${ph.dot} ${!paused ? "animate-pulse" : ""}`} />
                  ) : (
                    <span className="text-gray-300"><Ic d={I.grip} s={14} /></span>
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate text-[12.5px] font-semibold">{displayName(l)}</span>
                      {!isCur && tempPill(l.lead_temperature)}
                    </div>
                    <div className={`mt-px truncate font-mono text-[10.5px] ${isCur ? "text-white/55" : "text-gray-400"}`}>
                      {done ? dispos[l.podio_item_id] || "—" : isCur ? ph.label : lblocked ? (l.compliance?.suppressed ? "DNC" : "after-hrs") : place(l)}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* CENTER — call + coach */}
        <div className="scroll flex min-h-0 flex-col overflow-y-auto bg-gray-50">
          {/* strategy stepper */}
          {!blocked && (
            <div className="mx-4 mt-4 flex flex-wrap items-center gap-1 rounded-xl border border-gray-200 bg-white px-3.5 py-2.5">
              <span className="mr-1.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">Strategy</span>
              {cadence.map((s, n) => {
                const active = n === 0;
                let cn = 0;
                for (let i = 0; i <= n; i++) if (cadence[i] === "call") cn++;
                return (
                  <span key={n} className="inline-flex items-center gap-1">
                    {n > 0 && <span className="mx-px text-[13px] text-gray-300">→</span>}
                    <span className={`inline-flex items-center gap-1.5 rounded-[9px] border px-2.5 py-1.5 ${active ? "border-gray-900 bg-gray-900 text-white" : "border-gray-200 bg-white text-gray-400"}`}>
                      <Ic d={STEP_META[s].icon} s={13} />
                      <span className="text-[12px] font-semibold">{STEP_META[s].label(cn)}</span>
                      {active && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-white" />}
                    </span>
                  </span>
                );
              })}
            </div>
          )}

          {/* seller picked up */}
          {phase === "connected" && justConnected && (
            <div className="mx-4 mt-3 flex items-center gap-2.5 rounded-[11px] bg-emerald-600 px-3.5 py-2.5 text-white shadow-md">
              <span className="h-[9px] w-[9px] animate-pulse rounded-full bg-white" />
              <span className="text-[13.5px] font-bold">Seller picked up — you're live with {displayName(lead)}</span>
            </div>
          )}

          {/* call status card */}
          <div className="mx-4 mt-4 rounded-2xl border border-gray-200 bg-white p-[18px] shadow-sm">
            <div className="flex items-center gap-3">
              <span className={`grid h-11 w-11 place-items-center rounded-full bg-gray-100 ${ph.pulse && !paused ? "pulse-ring" : ""}`} style={{ color: "currentColor" }}>
                <span className={ph.dot.replace("bg-", "text-")}><Ic d={I.phone} s={20} /></span>
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <h2 className="m-0 text-[18px] font-bold">{displayName(lead)}</h2>
                  {tempPill(lead.lead_temperature)}
                </div>
                <div className="mt-0.5 font-mono text-[12px] text-gray-400">{firstPhone(lead) || "no phone"} · {place(lead)}</div>
              </div>
              <div className="text-right">
                <div className="inline-flex items-center gap-1.5 text-[12px] font-bold text-gray-700">
                  <span className={`h-[7px] w-[7px] rounded-full ${ph.dot} ${ph.pulse && !paused ? "animate-pulse" : ""}`} /> {heading}
                </div>
                {live && <div className="mt-0.5 font-mono text-[13px] text-emerald-600">{fmt(callSecs)}</div>}
              </div>
            </div>

            {live && (
              <div className="mt-3.5 flex gap-2">
                <Btn onClick={() => dialer.toggleMute()}><Ic d={I.mic} s={13} /> {dialer.muted ? "Unmute" : "Mute"}</Btn>
                <Btn><Ic d={I.vm} s={13} /> Drop VM</Btn>
              </div>
            )}
            {(phase === "dialing" || phase === "ringing") && (
              <div className="mt-3.5 text-[12px] text-gray-400">{phase === "dialing" ? "Connecting through the dialer…" : "Ringing the seller…"}</div>
            )}
            {phase === "skipped" && (
              <div className="mt-3.5 flex items-center gap-2.5 rounded-[10px] bg-rose-50 px-3.5 py-2.5 text-rose-700">
                <Ic d={I.shield} s={15} />
                <span className="text-[12.5px] font-semibold">Skipped — {lead.compliance?.suppressed ? "on the DNC / suppression list" : "outside the calling window"}. Compliance auto-skip.</span>
              </div>
            )}
          </div>

          {/* talk ratio + stage */}
          {live && (
            <div className="mx-4 mt-3.5 flex gap-4 rounded-xl border border-gray-200 bg-white px-4 py-3.5">
              <div className="flex flex-col items-center gap-1.5">
                <div className="relative flex h-[60px] w-2 flex-col-reverse overflow-hidden rounded-full bg-gray-200">
                  <div className={`w-full ${over ? "bg-amber-400" : "bg-gray-500"} transition-[height] duration-500`} style={{ height: `${ratio}%` }} />
                  <div className="absolute -left-[3px] -right-[3px] h-0.5 bg-gray-900" style={{ bottom: "30%" }} />
                </div>
                <span className={`text-[10px] font-bold uppercase tracking-wider ${over ? "text-amber-700" : "text-gray-400"}`}>{Math.round(ratio)}%</span>
              </div>
              <div className="flex-1">
                <div className="mb-0.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">Talk ratio</div>
                <p className={`m-0 mb-2.5 text-[11.5px] ${over ? "text-amber-700" : "text-gray-500"}`}>{over ? "You're talking too much — ask, then listen." : "Good balance · aim ~30%"}</p>
                <div className="flex gap-1">
                  {STAGES.map((st, i) => {
                    const cur = 2;
                    return (
                      <div key={st} className="flex-1 text-center">
                        <div className={`h-1 rounded-full ${i <= cur ? "bg-gray-900" : "bg-gray-200"}`} />
                        <div className={`mt-1 text-[8.5px] ${i === cur ? "font-bold text-gray-900" : "font-medium text-gray-400"}`}>{st}</div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* coach */}
          {phase === "connected" && (
            <div className="mx-4 mt-3.5">
              <div className="mb-1.5 flex items-center justify-end gap-2">
                <CoachToggle on={coachOn} onChange={setCoachOn} />
                <button onClick={props.onOpenFullCoach} className="inline-flex items-center gap-1 text-[10.5px] font-semibold text-gray-400 hover:text-gray-700">Full coach ↗</button>
              </div>
              {!coachOn ? (
                <div className="rounded-2xl border border-dashed border-gray-300 px-5 py-5 text-center text-[12.5px] text-gray-400">Coach is off for this call.</div>
              ) : card ? (
                <CoachCard card={card} fresh />
              ) : (
                <div className="rounded-2xl border border-dashed border-gray-300 px-5 py-5 text-center text-[12.5px] text-gray-400">Listening… a card appears at the next key moment.</div>
              )}
            </div>
          )}

          {/* disposition */}
          {phase === "connected" && (
            <div className="mt-auto border-t border-gray-200 bg-white px-4 py-3.5">
              <div className="mb-2 flex items-center gap-2">
                <span className="text-[10px] font-bold uppercase tracking-wider text-gray-400">Disposition</span>
                <span className="text-[11px] text-gray-400">logging advances to the next lead →</span>
              </div>
              <div className="grid grid-cols-6 gap-1.5">
                {DISPOS.map((d) => {
                  const tone =
                    d === "Appt Set" ? "border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
                    : d === "Callback" ? "border-blue-200 bg-blue-50 text-blue-700 hover:bg-blue-100"
                    : d === "Not Interested" || d === "DNC" ? "border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100"
                    : "border-gray-200 bg-gray-50 text-gray-600 hover:bg-gray-100";
                  return (
                    <button key={d} onClick={() => advance(d)} className={`rounded-[9px] border px-1 py-2.5 text-[11px] font-semibold transition-colors ${tone}`}>{d}</button>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        {/* RIGHT — pinned lead data */}
        <div className="flex min-h-0 flex-col border-l border-gray-200 bg-white">
          <div className="flex items-center gap-2 border-b border-gray-100 px-4 py-3">
            <Ic d={I.filter} s={14} /><span className="text-[12px] font-bold text-gray-900">Lead data</span>
            <span className="ml-auto text-[10px] font-bold uppercase tracking-wider text-blue-600">Pinned view</span>
          </div>
          <div className="scroll flex-1 overflow-y-auto">
            <DataSec title="Pinned" starred>
              <KV k="Temperature" v={tempPill(lead.lead_temperature)} />
              <KV k="Status" v={lead.lead_status || "—"} />
              <KV k="Seller wants" v={money(lead.seller_asking)} mono />
              <KV k="Your max (MAO)" v={money(lead.mao)} mono />
            </DataSec>
            <DataSec title="Property">
              <KV k="Market" v={lead.market_state || "—"} />
              <KV k="Phone" v={firstPhone(lead) || "—"} mono />
              <KV k="Source" v={lead.lead_source || "—"} />
              <KV k="Assigned" v={lead.assigned_to?.title || "Unassigned"} />
            </DataSec>
            {note && (
              <div className="px-4 py-3">
                <div className="mb-1.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">Motivation</div>
                <p className="m-0 text-[12.5px] leading-relaxed text-gray-500">{note}</p>
              </div>
            )}
          </div>
        </div>
      </div>

      {paused && (
        <div className="fixed inset-0 z-20 grid place-items-center bg-gray-900/40" onClick={() => setPaused(false)}>
          <div className="rounded-2xl bg-white px-7 py-6 text-center shadow-2xl">
            <div className="mb-2.5 inline-grid h-11 w-11 place-items-center rounded-full bg-gray-100">
              <Ic d={I.pause} s={20} fill="currentColor" />
            </div>
            <h2 className="m-0 mb-1 text-base font-bold">Run paused</h2>
            <p className="m-0 mb-3.5 text-[12.5px] text-gray-500">The dialer is on hold. Nothing is calling.</p>
            <Btn ink onClick={() => setPaused(false)}><Ic d={I.play} s={13} fill="currentColor" /> Resume run</Btn>
          </div>
        </div>
      )}
    </div>
  );
}

function RunBtn({ onClick, d, label, fill }: { onClick: () => void; d: ReactNode; label: string; fill?: boolean }) {
  return (
    <button onClick={onClick} className="inline-flex items-center gap-1.5 rounded-lg bg-white/10 px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-white/20">
      <Ic d={d} s={13} fill={fill ? "currentColor" : "none"} /> {label}
    </button>
  );
}
function DataSec({ title, starred, children }: { title: string; starred?: boolean; children: ReactNode }) {
  return (
    <div className="border-b border-gray-100 px-4 py-3">
      <h4 className="m-0 mb-2.5 flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider">
        {starred && <Ic d={I.pin} s={11} fill="currentColor" />}
        <span className={starred ? "text-blue-700" : "text-gray-400"}>{title}</span>
        <span className="h-px flex-1 bg-gray-100" />
      </h4>
      <div className="grid grid-cols-2 gap-x-3.5 gap-y-2.5">{children}</div>
    </div>
  );
}
function KV({ k, v, mono }: { k: string; v: ReactNode; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <div className="text-[10px] font-semibold uppercase tracking-wide text-gray-400">{k}</div>
      <div className={`mt-0.5 text-[13px] font-semibold text-gray-900 ${mono ? "font-mono" : ""}`}>{v}</div>
    </div>
  );
}
