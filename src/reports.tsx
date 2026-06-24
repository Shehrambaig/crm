import { useEffect, useState } from "react";
import { API_BASE } from "./api";

type Period = "today" | "yesterday" | "week" | "month";
interface Cell {
  actual: number;
  goal: number;
  status: string;
  pct: number | null;
}
interface AgentKPI {
  name: string;
  leads: number;
  ttt: Cell;
  dials: Cell;
  passoffs: Cell;
  processes: Cell;
  offers: Cell;
  deals: Cell;
}
interface Report {
  period: string;
  start: string;
  end: string;
  labels: Record<string, string>;
  order: string[];
  team: AgentKPI;
  agents: AgentKPI[];
  agenda: { worked_today: number; worked_period: number };
  trend: { date: string; dials: number; ttt: number; deals: number }[];
  personal?: boolean;
  viewer?: string | null;
}

const STATUS_HEX: Record<string, string> = {
  green: "#059669",
  lightgreen: "#10b981",
  yellow: "#d97706",
  lightred: "#ea580c",
  red: "#dc2626",
  none: "#d1d5db",
};
const PERIODS: { key: Period; label: string }[] = [
  { key: "today", label: "Today" },
  { key: "yesterday", label: "Yesterday" },
  { key: "week", label: "This Week" },
  { key: "month", label: "Month" },
];

const fmt = (n: number) =>
  n >= 1000 ? n.toLocaleString() : Number.isInteger(n) ? String(n) : n.toFixed(1);

function ProgressRing({ pct, color }: { pct: number; color: string }) {
  const r = 26;
  const c = 2 * Math.PI * r;
  const off = c * (1 - Math.min(1, Math.max(0, pct)));
  return (
    <svg width="64" height="64" viewBox="0 0 64 64" className="shrink-0">
      <circle cx="32" cy="32" r={r} fill="none" stroke="#f1f1f1" strokeWidth="6" />
      <circle
        cx="32" cy="32" r={r} fill="none" stroke={color} strokeWidth="6"
        strokeLinecap="round" strokeDasharray={c} strokeDashoffset={off}
        transform="rotate(-90 32 32)" style={{ transition: "stroke-dashoffset .6s ease" }}
      />
      <text x="32" y="36" textAnchor="middle" className="fill-gray-700" style={{ font: "600 13px Geist, sans-serif" }}>
        {pct == null ? "—" : `${Math.round(pct * 100)}%`}
      </text>
    </svg>
  );
}

function MetricCard({ label, cell }: { label: string; cell: Cell }) {
  const color = STATUS_HEX[cell.status] ?? STATUS_HEX.none;
  return (
    <div className="flex items-center gap-3 rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
      <div className="min-w-0 flex-1">
        <p className="text-[11px] font-semibold uppercase tracking-wider text-gray-400">{label}</p>
        <p className="mt-1 font-mono text-2xl font-bold tabular-nums text-gray-900">{fmt(cell.actual)}</p>
        <p className="mt-0.5 text-xs text-gray-400">
          of {fmt(cell.goal)} goal
        </p>
        <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-gray-100">
          <div className="h-full rounded-full" style={{ width: `${Math.min(100, (cell.pct ?? 0) * 100)}%`, background: color }} />
        </div>
      </div>
      <ProgressRing pct={cell.pct ?? 0} color={color} />
    </div>
  );
}

function Sparkline({ data }: { data: number[] }) {
  if (data.length < 2) return null;
  const w = 240, h = 40, max = Math.max(...data, 1);
  const pts = data.map((v, i) => `${(i / (data.length - 1)) * w},${h - (v / max) * (h - 4) - 2}`);
  return (
    <svg width={w} height={h} className="overflow-visible">
      <polyline points={pts.join(" ")} fill="none" stroke="#3b82f6" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Reports() {
  const [period, setPeriod] = useState<Period>("month");
  const [report, setReport] = useState<Report | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    fetch(API_BASE + `/api/reports/kpis?period=${period}`)
      .then((r) => r.json())
      .then((d) => alive && (setReport(d), setLoading(false)))
      .catch(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [period]);

  const team = report?.team;
  const order = report?.order ?? ["ttt", "dials", "passoffs", "processes", "offers", "deals"];
  const labels = report?.labels ?? {};

  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1440px] px-6 py-5">
        {/* period toggle + agenda completion */}
        <div className="mb-5 flex flex-wrap items-center gap-3">
          <h2 className="text-base font-semibold text-gray-900">
            {report?.personal ? "My Performance" : "Performance"}
          </h2>
          <div className="flex overflow-hidden rounded-lg border border-gray-200 bg-white">
            {PERIODS.map((p) => (
              <button
                key={p.key}
                onClick={() => setPeriod(p.key)}
                className={`px-3 py-1.5 text-sm font-medium transition-colors ${
                  period === p.key ? "bg-blue-600 text-white" : "text-gray-600 hover:bg-gray-50"
                }`}
              >
                {p.label}
              </button>
            ))}
          </div>
          {report && (
            <span className="text-xs text-gray-400">
              {report.start === report.end ? report.start : `${report.start} → ${report.end}`}
            </span>
          )}
          <div className="ml-auto flex items-center gap-2 rounded-2xl border border-gray-200 bg-white px-4 py-2 shadow-sm">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-gray-400">Agenda Completion</span>
            <span className="font-mono text-lg font-bold tabular-nums text-gray-900">{report?.agenda.worked_period ?? 0}</span>
            <span className="text-xs text-gray-400">leads worked</span>
          </div>
        </div>

        {loading && <div className="py-20 text-center text-sm text-gray-400">Loading…</div>}

        {!loading && team && (
          <>
            {/* team summary cards */}
            <section className="mb-3 flex items-center gap-2">
              <span className="h-4 w-1 rounded-full bg-blue-400" />
              <h3 className="text-sm font-semibold uppercase tracking-wider text-gray-500">
                {report?.personal ? "My Numbers" : "Team Summary"}
              </h3>
            </section>
            <div className="mb-8 grid grid-cols-2 gap-4 md:grid-cols-3 lg:grid-cols-6">
              {order.map((k) => (
                <MetricCard key={k} label={labels[k] ?? k} cell={(team as unknown as Record<string, Cell>)[k]} />
              ))}
            </div>

            {!report!.personal && (
              <>
                {/* trend */}
                {report!.trend.length > 1 && (
              <div className="mb-8 rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
                <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-gray-400">Team Dials — last 14 days</p>
                <Sparkline data={report!.trend.map((t) => t.dials)} />
              </div>
            )}

            {/* agent leaderboard */}
            <section className="mb-3 flex items-center gap-2">
              <span className="h-4 w-1 rounded-full bg-violet-400" />
              <h3 className="text-sm font-semibold uppercase tracking-wider text-gray-500">Agent Performance</h3>
            </section>
            <div className="overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-gray-200 bg-gray-50 text-left text-[11px] uppercase tracking-wider text-gray-400">
                    <th className="px-4 py-2.5 font-semibold">Agent</th>
                    {order.map((k) => (
                      <th key={k} className="px-4 py-2.5 text-right font-semibold">{labels[k] ?? k}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {report!.agents.length === 0 && (
                    <tr>
                      <td colSpan={order.length + 1} className="px-4 py-10 text-center text-gray-400">
                        No agent activity in this period.
                      </td>
                    </tr>
                  )}
                  {report!.agents.map((a) => (
                    <tr key={a.name} className="border-b border-gray-100 last:border-0 hover:bg-gray-50">
                      <td className="px-4 py-2.5 font-medium text-gray-900">{a.name}</td>
                      {order.map((k) => {
                        const cell = (a as unknown as Record<string, Cell>)[k];
                        return (
                          <td key={k} className="px-4 py-2.5 text-right font-mono tabular-nums" style={{ color: STATUS_HEX[cell.status] ?? "#374151" }}>
                            {fmt(cell.actual)}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
              </>
            )}
            <p className="mt-3 text-xs text-gray-400">
              KPIs from the live 360 dashboard model (US-Eastern). Agenda completion fills in as agents work leads in the CRM.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
