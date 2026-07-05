// Live Monitoring — every call the CRM knows about, in real time. Any agent can
// watch; the coach controls (Listen / Whisper / Join) are admin-only and ride the
// same browser Twilio Device the dialer uses, joining the call's conference with
// CRM-signed params. Inbound simul-rings are visible but not coachable (no
// conference until the CRM owns that flow).
import { useCallback, useEffect, useRef, useState } from "react";
import type { Call } from "@twilio/voice-sdk";
import { fetchLiveCalls, mintCoachParams, type LiveCallRow } from "./phoneApi";
import { connectCoach } from "./dialer";
import { fmtPhone } from "./admin";

type CoachRole = "listen" | "whisper" | "barge";

interface CoachState {
  key: string;
  role: CoachRole;
  agent: string | null;
  who: string;
  call: Call;
}

const mmss = (secs: number) => {
  const s = Math.max(0, Math.floor(secs));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
};

const ROLE_META: Record<CoachRole, { label: string; icon: string; hint: string }> = {
  listen: { label: "Listen", icon: "👂", hint: "Silent — nobody hears you" },
  whisper: { label: "Whisper", icon: "🗣", hint: "Only the agent hears you" },
  barge: { label: "Join", icon: "📞", hint: "Everyone hears you" },
};

export function MonitorView() {
  const [calls, setCalls] = useState<LiveCallRow[] | null>(null);
  const [canCoach, setCanCoach] = useState(false);
  const [coach, setCoach] = useState<CoachState | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const fetchedAt = useRef(Date.now());

  const load = useCallback(() => {
    fetchLiveCalls()
      .then((d) => {
        setCalls(d.calls);
        setCanCoach(d.can_coach);
        fetchedAt.current = Date.now();
      })
      .catch(() => setCalls((c) => c ?? []));
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 4000);
    const tk = setInterval(() => setTick((x) => x + 1), 1000);
    return () => {
      clearInterval(t);
      clearInterval(tk);
    };
  }, [load]);

  // never leave a coach leg dangling when the page unmounts
  useEffect(() => () => coach?.call.disconnect(), [coach]);

  const stopCoach = useCallback(() => {
    coach?.call.disconnect();
    setCoach(null);
  }, [coach]);

  const startCoach = useCallback(
    async (row: LiveCallRow, role: CoachRole) => {
      setErr(null);
      try {
        coach?.call.disconnect();
        const res = await mintCoachParams(row.conference!, role, row.agent_call_sid);
        const call = await connectCoach(res.connect_params);
        const who = row.lead_name || fmtPhone(row.lead_phone);
        const done = () => setCoach((c) => (c?.call === call ? null : c));
        call.on("disconnect", done);
        call.on("cancel", done);
        call.on("error", done);
        setCoach({ key: row.key, role, agent: row.agent, who, call });
      } catch (e) {
        setErr(String((e as Error)?.message || e));
      }
    },
    [coach],
  );

  const live = (calls ?? []).filter((c) => c.status !== "done");
  const drift = (Date.now() - fetchedAt.current) / 1000; // keep timers ticking between polls
  void tick;

  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1200px] space-y-4 px-6 py-5">
        {coach && (
          <div className="flex items-center gap-3 rounded-2xl border border-gray-800 bg-gray-900 px-5 py-3.5 text-white shadow-lg">
            <span className="pulse-ring h-2.5 w-2.5 rounded-full bg-emerald-400" />
            <div className="text-sm font-semibold">
              {ROLE_META[coach.role].icon} {ROLE_META[coach.role].label}ing —{" "}
              <span className="text-emerald-300">{coach.agent || "agent"}</span> with {coach.who}
            </div>
            <span className="text-[11px] text-gray-400">{ROLE_META[coach.role].hint}</span>
            <div className="ml-auto flex items-center gap-1.5">
              {(Object.keys(ROLE_META) as CoachRole[]).map((r) => (
                <button
                  key={r}
                  onClick={() => {
                    const row = live.find((c) => c.key === coach.key);
                    if (row) startCoach(row, r);
                  }}
                  className={`rounded-lg px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                    coach.role === r ? "bg-white text-gray-900" : "bg-white/10 text-white hover:bg-white/20"
                  }`}
                >
                  {ROLE_META[r].icon} {ROLE_META[r].label}
                </button>
              ))}
              <button
                onClick={stopCoach}
                className="ml-2 rounded-lg bg-rose-600 px-3 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-rose-700"
              >
                Leave
              </button>
            </div>
          </div>
        )}

        {err && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-600">
            {err} <button className="ml-2 underline" onClick={() => setErr(null)}>dismiss</button>
          </div>
        )}

        <section className="overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
          <header className="flex items-center gap-3 border-b border-gray-100 px-5 py-3.5">
            <div>
              <h2 className="text-sm font-bold text-gray-900">Live calls · {live.length}</h2>
              <p className="text-[11px] text-gray-400">
                Auto-refreshes every few seconds.{" "}
                {canCoach
                  ? "Listen is silent; Whisper is agent-only; Join is heard by everyone."
                  : "Coach controls are limited to phone admins."}
              </p>
            </div>
            <span className="ml-auto flex items-center gap-1.5 text-gray-400">
              <span className={`h-2 w-2 rounded-full ${live.length ? "bg-emerald-500 pulse-ring" : "bg-gray-300"}`} />
              <span className="text-[11px] font-medium uppercase tracking-wide">{live.length ? "Live" : "Quiet"}</span>
            </span>
          </header>

          {!calls ? (
            <div className="px-6 py-14 text-center text-xs text-gray-400">Loading…</div>
          ) : live.length === 0 ? (
            <div className="grid place-items-center px-6 py-16 text-center">
              <div className="mb-2 grid h-12 w-12 place-items-center rounded-full bg-gray-100 text-xl">☎️</div>
              <p className="text-xs font-semibold text-gray-500">No live calls right now</p>
              <p className="mt-1 text-[11px] text-gray-400">Calls appear the moment an agent dials or a lead calls in.</p>
            </div>
          ) : (
            <table className="w-full text-xs">
              <thead className="border-b border-gray-100 bg-gray-50/60">
                <tr>
                  <th className="px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-gray-400">Agent</th>
                  <th className="px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-gray-400">Lead / caller</th>
                  <th className="px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-gray-400">Direction</th>
                  <th className="px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-gray-400">Status</th>
                  <th className="px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-gray-400">Duration</th>
                  <th className="px-4 py-2.5 text-right text-[10px] font-bold uppercase tracking-wider text-gray-400">Coach</th>
                </tr>
              </thead>
              <tbody>
                {live.map((c) => {
                  const secs = c.secs + drift;
                  const isCoached = coach?.key === c.key;
                  return (
                    <tr key={c.key} className={`border-b border-gray-50 transition-colors ${isCoached ? "bg-emerald-50/50" : "hover:bg-gray-50/50"}`}>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2.5">
                          <div className="grid h-8 w-8 place-items-center rounded-full bg-gray-100 text-[10px] font-bold text-gray-500">
                            {(c.agent || "?").replace(/^agent_/, "")[0]?.toUpperCase() ?? "?"}
                          </div>
                          <div>
                            <div className="font-semibold text-gray-900">
                              {c.agent ? c.agent.replace(/^agent_/, "") : "— unassigned —"}
                            </div>
                            <div className="text-[10px] text-gray-400">
                              {c.kind === "pd" ? "power dialer" : c.kind === "inbound" ? "inbound ring" : "manual dial"}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-semibold text-gray-800">{c.lead_name || "Unknown"}</div>
                        <div className="font-mono text-[11px] tnum text-gray-400">{fmtPhone(c.lead_phone)}</div>
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                            c.direction === "inbound"
                              ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                              : "border-blue-200 bg-blue-50 text-blue-700"
                          }`}
                        >
                          {c.direction === "inbound" ? "↓ Inbound" : "↑ Outbound"}
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        <span className="inline-flex items-center gap-1.5 font-medium text-gray-700">
                          <span
                            className={`h-2 w-2 rounded-full ${
                              c.status === "live" ? "bg-emerald-500 pulse-ring" : c.status === "ringing" ? "bg-amber-400" : "bg-gray-300"
                            }`}
                          />
                          {c.status === "live" ? "Connected" : c.status[0].toUpperCase() + c.status.slice(1)}
                        </span>
                      </td>
                      <td className="px-4 py-3 font-mono text-[13px] font-semibold tnum text-gray-700">{mmss(secs)}</td>
                      <td className="px-4 py-3">
                        <div className="flex justify-end gap-1.5">
                          {canCoach && c.coachable ? (
                            (Object.keys(ROLE_META) as CoachRole[]).map((r) => (
                              <button
                                key={r}
                                title={`${ROLE_META[r].label} — ${ROLE_META[r].hint}`}
                                onClick={() => startCoach(c, r)}
                                disabled={isCoached && coach?.role === r}
                                className={`rounded-lg border px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                                  isCoached && coach?.role === r
                                    ? "border-emerald-300 bg-emerald-100 text-emerald-700"
                                    : "border-gray-200 bg-white text-gray-600 hover:bg-gray-50 hover:text-gray-900"
                                }`}
                              >
                                {ROLE_META[r].icon} {ROLE_META[r].label}
                              </button>
                            ))
                          ) : (
                            <span className="text-[10px] text-gray-300">{c.coachable ? "admin only" : "not coachable"}</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      </div>
    </div>
  );
}
