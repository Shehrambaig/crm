import { useEffect, useMemo, useState } from "react";
import type { TeamMember, User } from "./api";
import { cx } from "./leadsPage";
import { colorOf } from "./libraryKit";
import {
  AGENDA_COLORS,
  DAY_LABEL,
  addDays,
  copyScheduleWeek,
  fetchSchedule,
  isoDate,
  mondayOf,
  setScheduleCell,
  weekLabel,
  type AgendaPlan,
  type Playlist,
  type ScheduleCell,
} from "./agendas";

/* ============================================================================
 * Assigned Agendas — a manager's weekly board: which agenda each agent runs on
 * each weekday, for a specific (dated) week. One agenda per cell; click a cell
 * to pick or clear. Planning-only for now — it saves the schedule but does not
 * yet drive what a rep actually dials.
 * ========================================================================== */

const planColor = (p: AgendaPlan) => AGENDA_COLORS[p.id % AGENDA_COLORS.length];
const memberKey = (m: TeamMember) => (m.email || m.name || "").toLowerCase();
const parseISO = (iso: string) => new Date(iso + "T00:00:00");

export function ScheduleTab(props: {
  plans: AgendaPlan[];
  playlists: Playlist[];
  members: TeamMember[];
  me: User | null;
}) {
  const canEdit = !!props.me?.is_manager;
  const [week, setWeek] = useState(() => isoDate(mondayOf(new Date())));
  const [cells, setCells] = useState<ScheduleCell[]>([]);
  const [picker, setPicker] = useState<{ email: string; day: number } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => fetchSchedule(week).then(setCells).catch(() => setCells([]));
  useEffect(() => {
    load();
    setPicker(null);
  }, [week]); // eslint-disable-line react-hooks/exhaustive-deps

  const cellMap = useMemo(() => {
    const m = new Map<string, number>();
    for (const c of cells) m.set(`${c.member_email}|${c.day}`, c.plan_id);
    return m;
  }, [cells]);
  const planById = useMemo(() => new Map(props.plans.map((p) => [p.id, p])), [props.plans]);
  const playlistName = useMemo(() => {
    const m = new Map(props.playlists.map((p) => [p.id, p.name]));
    return (id: number) => m.get(id) || `#${id}`;
  }, [props.playlists]);

  const members = useMemo(
    () => [...props.members].filter((m) => m.name).sort((a, b) => a.name.localeCompare(b.name)),
    [props.members],
  );
  const monday = parseISO(week);

  const assign = async (m: TeamMember, day: number, planId: number | null) => {
    setBusy(true);
    try {
      await setScheduleCell({
        week_start: week,
        member_email: memberKey(m),
        member_name: m.name,
        day,
        plan_id: planId,
      });
      await load();
    } finally {
      setBusy(false);
      setPicker(null);
    }
  };

  const shiftWeek = (n: number) => setWeek(isoDate(addDays(monday, n * 7)));
  const copyLast = async () => {
    setBusy(true);
    try {
      await copyScheduleWeek(isoDate(addDays(monday, -7)), week);
      await load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden">
      {/* week nav */}
      <div className="flex flex-wrap items-center gap-2 px-1">
        <div className="flex items-center gap-1 rounded-full border border-white bg-white/70 p-1 shadow-[0_1px_2px_rgba(16,24,40,0.05)]">
          <NavBtn onClick={() => shiftWeek(-1)} label="Previous week">‹</NavBtn>
          <span className="min-w-[130px] px-2 text-center text-[13px] font-bold text-gray-900">{weekLabel(week)}</span>
          <NavBtn onClick={() => shiftWeek(1)} label="Next week">›</NavBtn>
        </div>
        <button
          onClick={() => setWeek(isoDate(mondayOf(new Date())))}
          className="rounded-full border border-gray-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-gray-600 transition hover:bg-gray-50"
        >
          This week
        </button>
        {canEdit && (
          <button
            onClick={copyLast}
            disabled={busy}
            className="rounded-full border border-gray-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-gray-600 transition hover:bg-gray-50 disabled:opacity-40"
          >
            Copy last week
          </button>
        )}
        <span className="ml-auto text-[11px] text-gray-400">
          {canEdit ? "Click a cell to assign · " : ""}Planning view — doesn't drive dialing yet
        </span>
      </div>

      {/* grid */}
      <div className="scroll min-h-0 flex-1 overflow-auto rounded-2xl border border-gray-100 bg-white">
        {members.length === 0 ? (
          <p className="p-8 text-center text-[13px] text-gray-400">No team members loaded yet.</p>
        ) : (
          <table className="w-full border-separate border-spacing-0">
            <thead className="sticky top-0 z-10">
              <tr>
                <th className="sticky left-0 z-20 min-w-[160px] border-b border-gray-100 bg-gray-50/95 px-3 py-2 text-left text-[11px] font-bold uppercase tracking-wide text-gray-400 backdrop-blur">
                  Agent
                </th>
                {DAY_LABEL.map((d, day) => (
                  <th key={d} className="min-w-[170px] border-b border-l border-gray-100 bg-gray-50/95 px-3 py-2 text-left backdrop-blur">
                    <div className="text-[12px] font-bold text-gray-700">{d}</div>
                    <div className="text-[10px] font-medium text-gray-400">
                      {addDays(monday, day).toLocaleDateString("en-US", { month: "short", day: "numeric" })}
                    </div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {members.map((m) => (
                <tr key={memberKey(m)} className="group">
                  <td className="sticky left-0 z-10 border-b border-gray-100 bg-white px-3 py-2 text-[13px] font-semibold text-gray-800 group-hover:bg-gray-50/60">
                    {m.name}
                  </td>
                  {DAY_LABEL.map((_, day) => {
                    const key = `${memberKey(m)}|${day}`;
                    const planId = cellMap.get(key);
                    const plan = planId != null ? planById.get(planId) : undefined;
                    const open = picker?.email === memberKey(m) && picker?.day === day;
                    return (
                      <td key={day} className="relative border-b border-l border-gray-100 p-1.5 align-top">
                        <button
                          disabled={!canEdit}
                          onClick={() => canEdit && setPicker(open ? null : { email: memberKey(m), day })}
                          className={cx(
                            "flex min-h-[46px] w-full flex-col items-start gap-0.5 rounded-xl px-2 py-1.5 text-left transition",
                            plan ? cx(colorOf(planColor(plan)).soft, "border", colorOf(planColor(plan)).border) : "border border-dashed border-gray-200",
                            canEdit && "hover:ring-2 hover:ring-gray-900/10",
                            !canEdit && "cursor-default",
                          )}
                        >
                          {plan ? (
                            <>
                              <span className={cx("text-[12.5px] font-bold leading-tight", colorOf(planColor(plan)).text)}>{plan.name}</span>
                              {plan.playlist_ids.length > 0 && (
                                <span className="text-[10.5px] leading-tight text-gray-500">
                                  {plan.playlist_ids.map(playlistName).join(" · ")}
                                </span>
                              )}
                            </>
                          ) : planId != null ? (
                            <span className="text-[11px] italic text-gray-400">(deleted agenda)</span>
                          ) : (
                            <span className="text-[16px] font-semibold text-gray-300">{canEdit ? "+" : ""}</span>
                          )}
                        </button>

                        {open && (
                          <>
                            <div className="fixed inset-0 z-20" onClick={() => setPicker(null)} />
                            <div className="absolute left-1.5 right-1.5 top-full z-30 mt-1 max-h-64 overflow-auto rounded-xl border border-gray-100 bg-white p-1 shadow-[0_16px_40px_-12px_rgba(16,24,40,0.3)]">
                              {planId != null && (
                                <button
                                  onClick={() => assign(m, day, null)}
                                  className="mb-0.5 flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12px] font-medium text-rose-600 transition hover:bg-rose-50"
                                >
                                  Clear
                                </button>
                              )}
                              {props.plans.length === 0 ? (
                                <p className="px-2.5 py-2 text-[11px] text-gray-400">No agendas yet — create one in the Agendas tab.</p>
                              ) : (
                                props.plans.map((p) => (
                                  <button
                                    key={p.id}
                                    onClick={() => assign(m, day, p.id)}
                                    className={cx(
                                      "flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12px] font-medium transition hover:bg-gray-50",
                                      p.id === planId ? "text-gray-900" : "text-gray-600",
                                    )}
                                  >
                                    <span className={cx("h-2 w-2 shrink-0 rounded-full", colorOf(planColor(p)).dot)} />
                                    <span className="truncate">{p.name}</span>
                                    {p.id === planId && <span className="ml-auto text-[11px] text-gray-400">current</span>}
                                  </button>
                                ))
                              )}
                            </div>
                          </>
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function NavBtn({ onClick, label, children }: { onClick: () => void; label: string; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      aria-label={label}
      className="grid h-7 w-7 place-items-center rounded-full text-[16px] font-bold text-gray-500 transition hover:bg-gray-100 hover:text-gray-900"
    >
      {children}
    </button>
  );
}
