import { useEffect, useMemo, useState } from "react";
import {
  fetchTeamMetrics,
  fetchTeamPresence,
  type PresenceAgent,
  type StreamEvent,
  type TeamMetrics,
} from "./api";

/* ============================================================================
 * Team Dashboard — the Desk tab's default face (the lead workspace is one
 * click / one Call-Next away). Presence wall (who's online, on a call, on
 * break), today's team metrics, and a leaderboard with 7-day dial sparklines.
 * Same frosted material system as the Leads page (perfect-pixels recipes).
 * ========================================================================== */

const PANEL = "rounded-[32px] border border-white/40 bg-white/25 shadow-[0_20px_60px_-20px_rgba(60,60,120,0.25)] backdrop-blur-xl";
const CARD = "rounded-[28px] bg-white/85 shadow-[0_10px_30px_-15px_rgba(30,40,80,0.15)] backdrop-blur-md";

const cx = (...xs: (string | false | null | undefined)[]) => xs.filter(Boolean).join(" ");

const TINTS = [
  "bg-violet-100 text-violet-700",
  "bg-sky-100 text-sky-700",
  "bg-amber-100 text-amber-700",
  "bg-rose-100 text-rose-700",
  "bg-emerald-100 text-emerald-700",
  "bg-indigo-100 text-indigo-700",
] as const;
const tintFor = (s: string) => TINTS[[...s].reduce((a, c) => a + c.charCodeAt(0), 0) % TINTS.length];
const monogram = (name: string) => {
  const w = name.trim().split(/\s+/).filter(Boolean);
  return ((w[0]?.[0] ?? "") + (w[1]?.[0] ?? "")).toUpperCase() || "?";
};

const STATUS_META: Record<string, { dot: string; pill: string; label: string }> = {
  "Available": { dot: "bg-emerald-500", pill: "bg-emerald-50 text-emerald-700", label: "Available" },
  "On-Call": { dot: "bg-violet-500", pill: "bg-violet-50 text-violet-700", label: "On a call" },
  "Break": { dot: "bg-amber-500", pill: "bg-amber-50 text-amber-700", label: "On break" },
  "Lunch": { dot: "bg-sky-500", pill: "bg-sky-50 text-sky-700", label: "Lunch" },
};

const hmm = (secs: number) => {
  const m = Math.round(secs / 60);
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
};
const sinceLabel = (since: number | null, now: number) => {
  if (!since) return "";
  const m = Math.max(0, Math.floor((now / 1000 - since) / 60));
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
};

/** Metrics rows are keyed by whatever landed in call_logs.agent (name or email,
 *  lowercased) — match an agent by either. */
const metricsFor = (m: TeamMetrics | null, a: PresenceAgent) =>
  m?.agents[a.name.toLowerCase()] ?? m?.agents[a.email] ?? null;
const trendFor = (m: TeamMetrics | null, a: PresenceAgent) =>
  m?.trends[a.name.toLowerCase()] ?? m?.trends[a.email] ?? null;

function Spark({ data }: { data: number[] }) {
  const max = Math.max(1, ...data);
  const pts = data.map((v, i) => `${(i / (data.length - 1)) * 72},${26 - (v / max) * 22}`).join(" ");
  return (
    <svg width="72" height="28" viewBox="0 0 72 28" className="block shrink-0">
      <polyline points={pts} fill="none" stroke="#10b981" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="72" cy={26 - (data[data.length - 1] / max) * 22} r="2.5" fill="#10b981" />
    </svg>
  );
}

function StatCard({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className={cx(CARD, "flex-1 px-5 py-4")}>
      <div className="text-[28px] font-bold leading-none tracking-[-0.01em] text-gray-900 tnum">{value}</div>
      <div className="mt-1.5 text-[13px] font-semibold text-gray-700">{label}</div>
      <div className="text-[11px] text-gray-400">{hint}</div>
    </div>
  );
}

export function TeamDashboard(props: {
  user: { name: string; email?: string | null };
  desk: string;
  onDesk: (s: string) => void;
  /** Latest presence StreamEvent — the wall updates live without refetching. */
  presenceEvent: StreamEvent | null;
  onOpenWorkspace: () => void;
}) {
  const [agents, setAgents] = useState<PresenceAgent[]>([]);
  const [metrics, setMetrics] = useState<TeamMetrics | null>(null);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const load = () => {
      fetchTeamPresence().then((r) => setAgents(r.agents)).catch(() => {});
      fetchTeamMetrics().then(setMetrics).catch(() => {});
    };
    load();
    // the mount fetch can race the SSE connect (you'd show yourself offline) —
    // one early refetch settles it, then a per-minute refresh keeps numbers live
    const settle = setTimeout(load, 2_500);
    const t = setInterval(() => { setNow(Date.now()); load(); }, 60_000);
    const tick = setInterval(() => setNow(Date.now()), 10_000);
    return () => { clearTimeout(settle); clearInterval(t); clearInterval(tick); };
  }, []);

  // live presence: patch the one agent that changed
  useEffect(() => {
    const a = props.presenceEvent?.agent;
    if (!a) return;
    setAgents((cur) => {
      const i = cur.findIndex((x) => x.email === a.email);
      if (i < 0) return [...cur, a];
      const n = [...cur];
      n[i] = a;
      return n;
    });
  }, [props.presenceEvent]);

  const online = agents.filter((a) => a.online);
  const offline = agents.filter((a) => !a.online);
  const t = metrics?.totals;

  const board = useMemo(() => {
    if (!metrics) return [];
    return agents
      .map((a) => ({ a, m: metricsFor(metrics, a), tr: trendFor(metrics, a) }))
      .filter((x) => x.m && (x.m.dials > 0 || x.m.dispositions > 0))
      .sort((x, y) => (y.m!.connects - x.m!.connects) || (y.m!.dials - x.m!.dials));
  }, [agents, metrics]);

  const isSelf = (a: PresenceAgent) =>
    a.email === (props.user.email || "").toLowerCase() ||
    a.name.toLowerCase() === props.user.name.toLowerCase();

  return (
    <div className={cx(PANEL, "scroll mx-4 mb-4 mt-1 flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3")}>
      {/* ------------------------------------------------- team totals today */}
      <div className="flex gap-3">
        <StatCard label="Team dials" value={String(t?.dials ?? "—")} hint="outbound today" />
        <StatCard label="Connects" value={String(t?.connects ?? "—")} hint="30s+ conversations" />
        <StatCard label="Talk time" value={t ? hmm(t.talk_secs) : "—"} hint="all agents today" />
        <StatCard label="Dispositions" value={String(t?.dispositions ?? "—")} hint="leads worked" />
        <StatCard label="Inbound" value={String(t?.inbound ?? "—")} hint="calls received" />
      </div>

      {/* --------------------------------------------------- presence wall */}
      <div className={cx(CARD, "p-5")}>
        <div className="mb-3 flex items-center gap-2.5">
          <h2 className="text-[17px] font-bold tracking-[-0.01em] text-gray-900">Team</h2>
          <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-bold text-emerald-700">
            {online.length} online
          </span>
          <span className="text-[11px] font-semibold text-gray-400">{offline.length} offline</span>
          <div className="flex-1" />
          <button
            onClick={props.onOpenWorkspace}
            className="inline-flex h-9 items-center gap-1.5 rounded-full bg-gray-900 px-4 text-[12px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(16,24,40,0.5)] transition-colors hover:bg-black"
          >
            Lead workspace →
          </button>
        </div>
        <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-3 xl:grid-cols-4">
          {[...online, ...offline].map((a) => {
            const sm = STATUS_META[a.status] || STATUS_META["Available"];
            const m = metricsFor(metrics, a);
            const self = isSelf(a);
            return (
              <div
                key={a.email}
                className={cx(
                  "rounded-2xl border p-3.5 transition-colors",
                  a.online ? "border-gray-100 bg-white" : "border-transparent bg-gray-50/70 opacity-60",
                )}
              >
                <div className="flex items-center gap-2.5">
                  <span className="relative">
                    <span className={cx("grid h-10 w-10 place-items-center rounded-full text-[13px] font-bold", tintFor(a.name))}>
                      {monogram(a.name)}
                    </span>
                    <span
                      className={cx(
                        "absolute -bottom-0.5 -right-0.5 h-3 w-3 rounded-full ring-2 ring-white",
                        a.online ? sm.dot : "bg-gray-300",
                        a.online && a.status === "On-Call" && "pulse-ring text-violet-500",
                      )}
                    />
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="m-0 truncate text-[13px] font-bold text-gray-900">
                      {a.name}
                      {self && <span className="ml-1.5 text-[10px] font-semibold text-gray-400">you</span>}
                    </p>
                    {a.online ? (
                      <span className={cx("mt-0.5 inline-flex items-center gap-1 rounded-full px-2 py-px text-[10px] font-bold", sm.pill)}>
                        {sm.label}
                        {a.since ? <span className="font-semibold opacity-70">· {sinceLabel(a.since, now)}</span> : null}
                      </span>
                    ) : (
                      <span className="mt-0.5 inline-flex rounded-full bg-gray-100 px-2 py-px text-[10px] font-bold text-gray-400">
                        Offline
                      </span>
                    )}
                  </div>
                </div>
                <div className="mt-2.5 flex items-center gap-3 text-[11px] tabular-nums text-gray-500">
                  <span><b className="text-gray-800">{m?.dials ?? 0}</b> dials</span>
                  <span><b className="text-gray-800">{m?.connects ?? 0}</b> connects</span>
                  <span><b className="text-gray-800">{m ? hmm(m.talk_secs) : "0m"}</b> talk</span>
                </div>
                {self && a.online && (
                  <div className="mt-2.5 flex gap-1.5">
                    {(["Available", "Break", "Lunch"] as const).map((s) => (
                      <button
                        key={s}
                        onClick={() => props.onDesk(s)}
                        className={cx(
                          "flex-1 rounded-full px-2 py-1 text-[10.5px] font-bold transition-colors",
                          props.desk === s
                            ? "bg-gray-900 text-white"
                            : "bg-gray-100 text-gray-500 hover:bg-gray-200 hover:text-gray-800",
                        )}
                      >
                        {s === "Available" ? "Break in" : s}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
          {agents.length === 0 && (
            <div className="col-span-full py-8 text-center text-[12.5px] text-gray-400">Loading the team…</div>
          )}
        </div>
      </div>

      {/* ----------------------------------------------------- leaderboard */}
      <div className={cx(CARD, "p-5")}>
        <div className="mb-2 flex items-center gap-2.5">
          <h2 className="text-[17px] font-bold tracking-[-0.01em] text-gray-900">Today's leaderboard</h2>
          <span className="text-[11px] font-semibold text-gray-400">ranked by connects · 7-day dial trend</span>
        </div>
        {board.length === 0 ? (
          <p className="py-6 text-center text-[12.5px] text-gray-400">No calls logged yet today.</p>
        ) : (
          <div className="divide-y divide-gray-100/80">
            {board.map(({ a, m, tr }, i) => (
              <div key={a.email} className="flex items-center gap-3 py-2.5">
                <span
                  className={cx(
                    "grid h-7 w-7 shrink-0 place-items-center rounded-full text-[11px] font-bold",
                    i === 0 ? "bg-gray-900 text-white" : "bg-gray-100 text-gray-500",
                  )}
                >
                  {i + 1}
                </span>
                <span className={cx("grid h-8 w-8 shrink-0 place-items-center rounded-full text-[11px] font-bold", tintFor(a.name))}>
                  {monogram(a.name)}
                </span>
                <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-gray-900">{a.name}</span>
                <span className="w-16 text-right text-[12px] tabular-nums text-gray-600"><b className="text-gray-900">{m!.dials}</b> dials</span>
                <span className="w-20 text-right text-[12px] tabular-nums text-gray-600"><b className="text-gray-900">{m!.connects}</b> conn</span>
                <span className="w-16 text-right text-[12px] tabular-nums text-gray-600">{hmm(m!.talk_secs)}</span>
                <span className="w-16 text-right text-[12px] tabular-nums text-gray-600"><b className="text-gray-900">{m!.dispositions}</b> disp</span>
                <span className="ml-2">{tr ? <Spark data={tr} /> : <span className="inline-block w-[72px]" />}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
