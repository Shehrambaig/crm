import { useEffect, useRef, useState, type ReactNode } from "react";
import { motion } from "framer-motion";
import { ArrowUpRight, Sparkle } from "@phosphor-icons/react";
import logo360 from "./assets/360-logo.webp";
import type { CrmNotification } from "./api";
import {
  fetchLeadComms,
  cachedComms,
  postAi,
  postSms,
  postSmsDrop,
  postLeadSlack,
  vmAudioUrl,
  AI_KINDS,
  type AiKind,
  type Bucket,
  type Comm,
  type Lead,
  type Reminder,
  type SmsDropResult,
  type StreamEvent,
  type Strategy,
  type AutoDialState,
  type CallStatusOption,
  type Agent,
  type VmRecording,
} from "./api";
import { useDialer, loadCallerIds, setCallerId } from "./dialer";
import {
  BUCKETS,
  DISPOSITIONS,
  type Disposition,
  type LeadSort,
  type SortKey,
  bucketMeta,
  daysSince,
  dispoBtn,
  displayName,
  dueLabel,
  firstPhone,
  fmtDate,
  initials,
  lastLabel,
  money,
  place,
  tempMeta,
  tempRank,
} from "./lib";

/* ============================ TOP NAV ============================ */
export function TopNav(props: {
  agent: { label: string; dot: string; ring: string; timer: string };
  coachOn: boolean;
  onCoachToggle: (on: boolean) => void;
  onOpenCoach: () => void;
  tab: Tab;
  onTab: (t: Tab) => void;
  user: { name: string; avatar?: string | null; isManager: boolean };
  onLogout: () => void;
  reminders: number;
  notifications: number;
  onReminders: () => void;
}) {
  const { agent } = props;
  const TITLES: Record<string, string> = {
    desk: "AI Voice Call Center",
    leads: "Leads Database",
    inbox: "Inbox",
    monitor: "Live Monitoring",
    reports: "Reports",
    inbound: "Inbound",
    strategy: "Set Strategy",
    playlist: "Playlist",
    powerdialer: "Multi-Line Power Dialer",
  };
  return (
    /* Reference-style header: one oversized display title on the bare canvas,
       a single black focal pill (Call Next), everything else quiet circles. */
    <header className="flex h-[76px] shrink-0 items-center gap-4 px-7">
      <h1 className="text-[32px] font-bold leading-none tracking-[-0.02em] text-gray-900">
        {TITLES[props.tab] ?? "AI Voice Call Center"}
      </h1>

      <div className="ml-auto flex items-center gap-3">
        {/* AI coach: on/off pill + full-coach opener — global, lives on every page
            since any page can start a call (user request; reference: perfect-pixels). */}
        <div className="flex h-10 items-center overflow-hidden rounded-full border border-white bg-white/70 shadow-[0_1px_2px_rgba(16,24,40,0.05)]">
          <button
            onClick={() => props.onCoachToggle(!props.coachOn)}
            title={props.coachOn ? "NEPQ coach is listening on calls — click to turn off" : "NEPQ coach is off — click to enable live coaching"}
            className={`flex h-full items-center gap-1.5 whitespace-nowrap pl-4 pr-3 text-[12.5px] font-bold transition-colors ${
              props.coachOn ? "text-violet-700" : "text-gray-400 hover:text-gray-600"
            }`}
          >
            <Sparkle size={14} weight="fill" className={props.coachOn ? "text-violet-500" : "text-gray-300"} />
            Coach {props.coachOn ? "on" : "off"}
          </button>
          <span className="h-5 w-px bg-gray-200/80" />
          <button
            onClick={props.onOpenCoach}
            title="Open the full coach"
            aria-label="Open the full coach"
            className="grid h-full w-9 place-items-center text-gray-400 transition-colors hover:text-violet-700"
          >
            <ArrowUpRight size={14} weight="bold" />
          </button>
        </div>

        <div className="flex h-10 items-center gap-2 rounded-full border border-white bg-white/70 px-4 shadow-[0_1px_2px_rgba(16,24,40,0.05)]">
          <span className={`h-2 w-2 rounded-full ${agent.dot}`} />
          <span className="text-xs font-semibold text-gray-700">{agent.label}</span>
          <span className="font-mono text-xs tnum text-gray-400">{agent.timer}</span>
        </div>

        <button
          onClick={props.onReminders}
          className="relative grid h-10 w-10 place-items-center rounded-full border border-white bg-white/70 text-gray-500 shadow-[0_1px_2px_rgba(16,24,40,0.05)] transition-all hover:bg-white hover:text-gray-900"
          title="Notifications & reminders"
        >
          <svg viewBox="0 0 20 20" fill="currentColor" className="h-[18px] w-[18px]">
            <path d="M10 2a6 6 0 00-6 6v3.586l-.707.707A1 1 0 004 14h12a1 1 0 00.707-1.707L16 11.586V8a6 6 0 00-6-6zM10 18a3 3 0 01-2.83-2h5.66A3 3 0 0110 18z" />
          </svg>
          {props.reminders + props.notifications > 0 && (
            <span className="absolute -right-0.5 -top-0.5 grid h-4 min-w-[16px] place-items-center rounded-full bg-red-500 px-1 text-[9px] font-bold text-white ring-2 ring-canvas">
              {props.reminders + props.notifications}
            </span>
          )}
        </button>

        <div className="flex items-center gap-2.5">
          {props.user.avatar ? (
            <img src={props.user.avatar} alt="" className="h-10 w-10 rounded-full border-2 border-white shadow-[0_1px_2px_rgba(16,24,40,0.05)]" />
          ) : (
            <div className="grid h-10 w-10 place-items-center rounded-full border-2 border-white bg-white/80 text-[13px] font-bold text-gray-600 shadow-[0_1px_2px_rgba(16,24,40,0.05)]">
              {props.user.name[0]?.toUpperCase()}
            </div>
          )}
          <div className="leading-tight">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-gray-700">
              {props.user.name}
              {props.user.isManager && (
                <span className="rounded-full bg-violet-100 px-1.5 py-px text-[9px] font-bold uppercase text-violet-600">Mgr</span>
              )}
            </div>
            <button onClick={props.onLogout} className="text-[10px] text-gray-400 transition-colors hover:text-gray-600">
              Sign out
            </button>
          </div>
        </div>
      </div>
    </header>
  );
}

/* ============================ SIDEBAR ============================ */
type Tab = "desk" | "dialer" | "leads" | "reports" | "inbound" | "inbox" | "monitor" | "strategy" | "playlist" | "powerdialer";
export function Sidebar(props: {
  tab: Tab;
  onTab: (t: Tab) => void;
  runActive?: boolean;
  inboxUnread?: number;
  isAdmin?: boolean;
  onAdmin?: () => void;
}) {
  const items: { key: Tab; label: string; icon: ReactNode; live?: boolean; runDot?: boolean; badge?: number }[] = [
    {
      key: "desk",
      label: "Team Dashboard",
      icon: (
        <>
          <rect x="3" y="3" width="7.5" height="7.5" rx="2" />
          <rect x="13.5" y="3" width="7.5" height="7.5" rx="2" />
          <rect x="3" y="13.5" width="7.5" height="7.5" rx="2" />
          <rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2" />
        </>
      ),
    },
    {
      key: "dialer",
      label: "Manual Dialer",
      icon: (
        <>
          <circle cx="7" cy="6" r="1" /><circle cx="12" cy="6" r="1" /><circle cx="17" cy="6" r="1" />
          <circle cx="7" cy="11" r="1" /><circle cx="12" cy="11" r="1" /><circle cx="17" cy="11" r="1" />
          <circle cx="7" cy="16" r="1" /><circle cx="12" cy="16" r="1" /><circle cx="17" cy="16" r="1" />
          <circle cx="12" cy="21" r="1" />
        </>
      ),
    },
    {
      key: "leads",
      label: "Leads",
      icon: (
        <>
          <ellipse cx="12" cy="5.5" rx="8" ry="3" />
          <path d="M4 5.5V12c0 1.7 3.6 3 8 3s8-1.3 8-3V5.5" />
          <path d="M4 12v6.5c0 1.7 3.6 3 8 3s8-1.3 8-3V12" />
        </>
      ),
    },
    {
      key: "inbox",
      label: "Inbox",
      badge: props.inboxUnread,
      icon: (
        <>
          <path d="M21 11a8 8 0 0 1-8 8H4l1.5-3A8 8 0 1 1 21 11z" />
          <path d="M8.5 10h7M8.5 13h4" />
        </>
      ),
    },
    {
      key: "monitor",
      label: "Monitoring",
      icon: (
        <>
          <path d="M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z" />
          <circle cx="12" cy="12" r="2.8" />
        </>
      ),
    },
    {
      key: "reports",
      label: "Reports",
      icon: (
        <>
          <path d="M3 3v18h18" />
          <path d="M8 14v4M13 9v9M18 5v13" />
        </>
      ),
    },
    {
      key: "inbound",
      label: "Inbound",
      icon: (
        <>
          <path d="M12 3v10m0 0 4-4m-4 4-4-4" />
          <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
        </>
      ),
    },
    {
      key: "strategy",
      label: "Set Strategy",
      icon: (
        <>
          <path d="M4 8h16M4 16h16" />
          <circle cx="9" cy="8" r="2.3" />
          <circle cx="15" cy="16" r="2.3" />
        </>
      ),
    },
    {
      key: "playlist",
      label: "Playlist",
      runDot: true,
      icon: <path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" />,
    },
    {
      key: "powerdialer",
      label: "Power Dialer",
      icon: (
        <>
          <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />
          <path d="M15 3h6M15 7h6M15 11h4" />
        </>
      ),
    },
  ];
  return (
    /* RonDesignLab-style rail: circular icon buttons floating on the canvas,
       one black circle for the active tab. Labels live in tooltips. */
    <aside className="flex w-[76px] shrink-0 flex-col items-center gap-4 py-5">
      <img
        src={logo360}
        alt="360 Home Offers"
        title="360 Home Offers · Acquisitions Desk"
        className="h-12 w-12 rounded-full border border-white bg-white/80 object-contain p-1 shadow-[0_1px_2px_rgba(16,24,40,0.05)]"
      />
      <nav className="flex flex-1 flex-col items-center gap-2">
        {items.map((it) => {
          const on = props.tab === it.key;
          return (
            <button
              key={it.key}
              onClick={() => props.onTab(it.key)}
              title={it.label}
              aria-label={it.label}
              className={`relative grid h-11 w-11 place-items-center rounded-full transition-all ${
                on
                  ? "bg-gray-900 text-white shadow-[0_8px_18px_-6px_rgba(16,24,40,0.55)]"
                  : "border border-white bg-white/70 text-gray-500 shadow-[0_1px_2px_rgba(16,24,40,0.05)] hover:bg-white hover:text-gray-900"
              }`}
            >
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth={1.8}
                strokeLinecap="round"
                strokeLinejoin="round"
                className="h-[18px] w-[18px]"
              >
                {it.icon}
              </svg>
              {it.live && (
                <span className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full bg-red-500 ring-2 ring-canvas" />
              )}
              {!!it.badge && (
                <span className="absolute -right-1.5 -top-1 grid h-[17px] min-w-[17px] place-items-center rounded-full bg-gray-900 px-1 text-[9px] font-bold text-white ring-2 ring-canvas">
                  {it.badge}
                </span>
              )}
              {it.runDot && props.runActive && (
                <span className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full bg-emerald-500 ring-2 ring-canvas" />
              )}
            </button>
          );
        })}
      </nav>
      {props.isAdmin && (
        <button
          onClick={props.onAdmin}
          title="Phone Admin"
          aria-label="Phone Admin"
          className="grid h-11 w-11 place-items-center rounded-full border border-white bg-white/70 text-gray-500 shadow-[0_1px_2px_rgba(16,24,40,0.05)] transition-all hover:bg-white hover:text-gray-900"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.8}
            strokeLinecap="round"
            strokeLinejoin="round"
            className="h-[18px] w-[18px]"
          >
            <circle cx="12" cy="12" r="3" />
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
          </svg>
        </button>
      )}
    </aside>
  );
}

/* ============================ RESUME BAR ============================ */
// Reflects a live Playlist run at the top of the Desk content — pulsing dot,
// strategy, Lead i/N, progress, current lead · phase, Resume →. Shared state
// replaces the prototype's localStorage cross-page bus.
const RUN_PHASE_LABEL: Record<string, string> = {
  connected: "Live", dialing: "Dialing", ringing: "Ringing", paused: "Paused",
  voicemail: "Voicemail", texting: "Texting", noanswer: "No answer", waiting: "Waiting", skipped: "Skipped",
};
export function ResumeBar(props: {
  run: { strategy: string; total: number; idx: number; leadName: string; phase: string };
  onResume: () => void;
}) {
  const { run } = props;
  const pct = run.total ? Math.round((run.idx / run.total) * 100) : 0;
  return (
    <button
      onClick={props.onResume}
      className="flex w-full items-center gap-3.5 rounded-lg bg-gray-900 px-4 py-2.5 text-left text-white shadow-md transition-colors hover:bg-black"
    >
      <span className="inline-flex items-center gap-1.5 text-sm font-bold">
        <span className="h-2 w-2 rounded-full bg-emerald-400" /> Run in progress
      </span>
      <span className="text-xs font-medium text-white/50">{run.strategy}</span>
      <span className="font-mono text-xs tnum text-white/70">
        Lead {run.idx + 1}/{run.total}
      </span>
      <span className="h-[5px] w-[120px] overflow-hidden rounded-full bg-white/15">
        <span className="block h-full bg-white" style={{ width: pct + "%" }} />
      </span>
      <span className="text-xs font-semibold">
        {run.leadName} · {RUN_PHASE_LABEL[run.phase] || "Running"}
      </span>
      <span className="ml-auto inline-flex items-center gap-1 text-sm font-bold">Resume →</span>
    </button>
  );
}

/* ============================ STATS ROW ============================ */
const SIcon = ({ children }: { children: ReactNode }) => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.9}
    strokeLinecap="round"
    strokeLinejoin="round"
    className="h-5 w-5"
  >
    {children}
  </svg>
);
export function StatsRow(props: {
  total: number;
  counts: Record<Bucket, number>;
  worked: number;
}) {
  const cards = [
    {
      label: "Total Leads",
      value: props.total,
      sub: "all open leads",
      chip: "border-blue-200 bg-blue-50 text-blue-600",
      icon: (
        <SIcon>
          <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
          <circle cx="9" cy="8" r="3.2" />
          <path d="M22 21v-2a4 4 0 0 0-3-3.9" />
        </SIcon>
      ),
    },
    {
      label: "Past Due",
      value: props.counts.past_due,
      sub: "needs attention",
      chip: "border-red-200 bg-red-50 text-red-500",
      icon: (
        <SIcon>
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7v5l3 2" />
        </SIcon>
      ),
    },
    {
      label: "Due Today",
      value: props.counts.today,
      sub: "on your plate",
      chip: "border-amber-200 bg-amber-50 text-amber-600",
      icon: (
        <SIcon>
          <rect x="3.5" y="5" width="17" height="15" rx="2.5" />
          <path d="M3.5 9.5h17M8 3v4M16 3v4" />
        </SIcon>
      ),
    },
    {
      label: "Worked Today",
      value: props.worked,
      sub: "dispositioned",
      chip: "border-emerald-200 bg-emerald-50 text-emerald-600",
      icon: (
        <SIcon>
          <circle cx="12" cy="12" r="9" />
          <path d="m8.5 12 2.5 2.5 4.5-5" />
        </SIcon>
      ),
    },
  ];
  return (
    <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
      {cards.map((c) => (
        <div
          key={c.label}
          className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm transition-shadow hover:shadow-md"
        >
          <div className="flex items-start justify-between">
            <span className={`grid h-11 w-11 place-items-center rounded-xl border ${c.chip}`}>{c.icon}</span>
            <span className="text-[30px] font-extrabold leading-none tnum tracking-tight text-gray-900">{c.value}</span>
          </div>
          <p className="mt-4 text-sm font-semibold text-gray-700">{c.label}</p>
          <p className="mt-0.5 text-xs text-gray-400">{c.sub}</p>
        </div>
      ))}
    </div>
  );
}

/* ============================ FILTER BAR ============================ */
const DESK = [
  { label: "Available", dot: "bg-emerald-500" },
  { label: "Break", dot: "bg-amber-500" },
  { label: "Lunch", dot: "bg-blue-500" },
];
export function FilterBar(props: {
  view: Bucket | "all";
  onView: (v: Bucket | "all") => void;
  counts: Record<Bucket, number>;
  total: number;
  desk: string;
  onDesk: (s: string) => void;
}) {
  const tab = (key: Bucket | "all", label: string, count: number, dot?: string) => {
    const on = props.view === key;
    return (
      <button
        key={key}
        onClick={() => props.onView(key)}
        className={`inline-flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm font-semibold transition-colors ${
          on ? "border-gray-900 bg-gray-900 text-white" : "border-gray-200 bg-white text-gray-600 hover:bg-gray-50"
        }`}
      >
        {dot && <span className={`h-2 w-2 rounded-full ${dot}`} />}
        {label}
        <span className={`text-xs font-semibold tnum ${on ? "text-white/60" : "text-gray-400"}`}>{count}</span>
      </button>
    );
  };
  return (
    <div className="flex flex-wrap items-center gap-2">
      {tab("all", "All", props.total)}
      {BUCKETS.map((b) => tab(b.key, b.label, props.counts[b.key], b.dot))}

      <div className="ml-auto flex items-center overflow-hidden rounded-full border border-gray-200 bg-white">
        {DESK.map((s) => {
          const on = props.desk === s.label;
          return (
            <button
              key={s.label}
              onClick={() => props.onDesk(s.label)}
              className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
                on ? "bg-gray-100 text-gray-900" : "text-gray-500 hover:bg-gray-50"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${s.dot}`} />
              {s.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/* ============================ LEAD GRID ============================ */
// The dense, sortable, Podio-style data grid — the core of the acquisitions desk.
// Replaces the old stacked lead cards: 12 columns + a checkbox rail, sticky
// sortable headers, a 3px bucket-urgency left border, and a single horizontal
// scroll so the full column set survives next to the 400px detail panel.
type GridCol = { k: SortKey; t: string; w: string; a: string };
const LEAD_COLS: GridCol[] = [
  { k: "name", t: "Seller", w: "minmax(172px,1.5fr)", a: "justify-start text-left" },
  { k: "place", t: "Property", w: "minmax(118px,1fr)", a: "justify-start text-left" },
  { k: "phone", t: "Phone", w: "132px", a: "justify-start text-left" },
  { k: "temp", t: "Temp", w: "80px", a: "justify-start text-left" },
  { k: "status", t: "Status", w: "minmax(132px,1fr)", a: "justify-start text-left" },
  { k: "source", t: "Source", w: "104px", a: "justify-start text-left" },
  { k: "att", t: "Att", w: "46px", a: "justify-center text-center" },
  { k: "want", t: "Wants", w: "84px", a: "justify-end text-right" },
  { k: "mao", t: "MAO", w: "84px", a: "justify-end text-right" },
  { k: "last", t: "Last", w: "68px", a: "justify-start text-left" },
  { k: "due", t: "Next", w: "104px", a: "justify-start text-left" },
  { k: "assignee", t: "Rep", w: "128px", a: "justify-start text-left" },
];
const LEAD_GRID_COLS = "40px " + LEAD_COLS.map((c) => c.w).join(" ");
const nameInitials = (name: string) =>
  name.trim().split(/\s+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase() || "··";

function GridCheck({ checked, onChange }: { checked: boolean; onChange?: () => void }) {
  return (
    <span
      role="checkbox"
      aria-checked={checked}
      onClick={onChange ? (e) => { e.stopPropagation(); onChange(); } : undefined}
      className={`grid h-4 w-4 place-items-center rounded-[4px] text-[10px] font-bold leading-none transition-colors ${
        checked ? "border border-blue-600 bg-blue-600 text-white" : "border border-gray-300 bg-white text-transparent hover:border-blue-400"
      }`}
    >
      ✓
    </span>
  );
}

function TempCell({ lead }: { lead: Lead }) {
  if (tempRank(lead.lead_temperature) === 0)
    return <span className="text-[10px] font-medium text-gray-400">New</span>;
  const t = tempMeta(lead.lead_temperature);
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[10px] font-semibold ${t.badge}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${t.dot}`} />
      {t.label}
    </span>
  );
}

function GridCell({ k, lead, worked }: { k: SortKey; lead: Lead; worked: boolean }) {
  switch (k) {
    case "name":
      return (
        <span className="flex min-w-0 items-center gap-2">
          <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-blue-100 text-[9px] font-bold text-blue-700">
            {initials(lead)}
          </span>
          <span className="truncate text-[13px] font-semibold text-gray-900">{displayName(lead)}</span>
          {worked && <span className="shrink-0 text-[11px] text-emerald-600" title="Dispositioned">✓</span>}
        </span>
      );
    case "place":
      return <span className="truncate text-gray-700">{place(lead)}</span>;
    case "phone":
      return <span className="font-mono text-[11px] tnum text-gray-700">{firstPhone(lead) || "—"}</span>;
    case "temp":
      return <TempCell lead={lead} />;
    case "status": {
      const comp = lead.compliance;
      return (
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-gray-500">{lead.lead_status || "—"}</span>
          {comp && !comp.callable && (
            <span className="shrink-0 rounded bg-amber-50 px-1 py-px text-[9px] font-semibold text-amber-700" title={comp.reasons.join("; ")}>
              {comp.suppressed ? "DNC" : "after-hrs"}
            </span>
          )}
        </span>
      );
    }
    case "source":
      return <span className="truncate text-[10px] text-gray-400">{lead.lead_source || "—"}</span>;
    case "att":
      return <span className={`font-mono ${lead.attempt_count ? "text-gray-700" : "text-gray-400"}`}>{lead.attempt_count ?? 0}</span>;
    case "want":
      return <span className={`font-mono ${lead.seller_asking != null ? "text-gray-700" : "text-gray-400"}`}>{money(lead.seller_asking)}</span>;
    case "mao":
      return <span className={`font-mono font-semibold ${lead.mao != null ? "text-gray-900" : "text-gray-400"}`}>{money(lead.mao)}</span>;
    case "last": {
      const d = daysSince(lead.last_contacted);
      return <span className="text-gray-400" title={d != null ? `${d} days ago` : "never contacted"}>{lastLabel(d)}</span>;
    }
    case "due": {
      const due = dueLabel(lead.follow_up_date);
      if (!due) return <span className="text-gray-400">Unscheduled</span>;
      const today = /today/i.test(due.text);
      return <span className={`truncate font-medium ${due.overdue ? "text-red-600" : today ? "text-amber-600" : "text-gray-500"}`}>{due.text}</span>;
    }
    case "assignee": {
      const name = lead.assigned_to?.title;
      const un = !name || name === "Unassigned";
      return (
        <span className="flex min-w-0 items-center gap-1.5">
          {!un && (
            <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-gray-100 text-[8px] font-bold text-gray-600">
              {nameInitials(name!)}
            </span>
          )}
          <span className={`truncate text-[10px] ${un ? "text-gray-400" : "text-gray-500"}`}>{name || "Unassigned"}</span>
        </span>
      );
    }
    default:
      return null;
  }
}

function LeadGridRow(props: {
  lead: Lead;
  selected: boolean;
  checked: boolean;
  worked: boolean;
  onSelect: (id: number) => void;
  onToggle: (id: number) => void;
}) {
  const { lead, selected, checked } = props;
  const bg = selected ? "bg-blue-50" : checked ? "bg-blue-50/45" : "hover:bg-gray-50";
  return (
    <div
      onClick={() => props.onSelect(lead.podio_item_id)}
      style={{ gridTemplateColumns: LEAD_GRID_COLS }}
      className={`grid min-h-[40px] cursor-pointer items-center border-b border-l-[3px] border-gray-100 ${bucketMeta(lead.bucket).leftBorder} ${bg} transition-colors`}
    >
      <div className="grid place-items-center">
        <GridCheck checked={checked} onChange={() => props.onToggle(lead.podio_item_id)} />
      </div>
      {LEAD_COLS.map((c) => (
        <div key={c.k} className={`flex min-w-0 items-center ${c.a} px-2.5 text-[12px]`}>
          <GridCell k={c.k} lead={lead} worked={props.worked} />
        </div>
      ))}
    </div>
  );
}

function LeadGridHeader(props: {
  sort: LeadSort;
  onSort: (k: SortKey) => void;
  allChecked: boolean;
  onToggleAll: () => void;
}) {
  return (
    <div
      style={{ gridTemplateColumns: LEAD_GRID_COLS }}
      className="sticky top-0 z-[2] grid h-[34px] items-center border-b border-l-[3px] border-l-transparent border-gray-200 bg-white"
    >
      <div className="grid place-items-center">
        <GridCheck checked={props.allChecked} onChange={props.onToggleAll} />
      </div>
      {LEAD_COLS.map((c) => {
        const act = props.sort.key === c.k;
        return (
          <button
            key={c.k}
            onClick={() => props.onSort(c.k)}
            title={"Sort by " + c.t}
            className={`flex h-full items-center gap-1 ${c.a} px-2.5 text-[10px] font-bold uppercase tracking-wider transition-colors ${
              act ? "text-gray-900" : "text-gray-400 hover:text-gray-600"
            }`}
          >
            {c.t}
            <span className="text-[8px]" style={{ opacity: act ? 1 : 0.25 }}>
              {act ? (props.sort.dir > 0 ? "▲" : "▼") : "▼"}
            </span>
          </button>
        );
      })}
    </div>
  );
}

export function LeadList(props: {
  leads: Lead[];
  viewLabel: string;
  selectedId: number | null;
  worked: Record<number, Disposition>;
  onSelect: (id: number) => void;
  picked: Set<number>;
  onToggle: (id: number) => void;
  onToggleAllInView: (ids: number[], checked: boolean) => void;
  onClearPicked: () => void;
  onDialQueue: () => void;
  onPowerDialer: () => void;
  onSmsDrop: () => void;
  sort: LeadSort;
  onSort: (k: SortKey) => void;
}) {
  // `leads` arrives already ordered by the parent (single source of truth for sort
  // order, so keyboard nav + the dial queue match exactly what's on screen).
  const sorted = props.leads;
  const ids = sorted.map((l) => l.podio_item_id);
  const callableCount = sorted.filter(
    (l) => props.picked.has(l.podio_item_id) && (l.compliance?.callable ?? true),
  ).length;
  const selecting = props.picked.size > 0;
  const allChecked = sorted.length > 0 && ids.every((id) => props.picked.has(id));

  return (
    <section className="flex min-w-0 flex-1 flex-col">
      {/* section header — view name + count, selection actions, or the sort hint */}
      <div className="mb-2 flex items-center gap-2 px-1">
        <h2 className="text-sm font-semibold text-gray-900">{props.viewLabel}</h2>
        <span className="text-xs font-semibold tnum text-gray-400">{sorted.length}</span>
        {selecting && <span className="text-xs font-medium text-blue-600">· {props.picked.size} selected</span>}
        {selecting ? (
          <div className="ml-auto flex items-center gap-1.5">
            <button
              onClick={props.onDialQueue}
              disabled={callableCount === 0}
              className="rounded-md bg-blue-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-blue-700 disabled:bg-gray-300"
            >
              ● Dial queue ({callableCount})
            </button>
            <button
              onClick={props.onPowerDialer}
              disabled={callableCount === 0}
              className="rounded-md bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-emerald-700 disabled:bg-gray-300"
            >
              ⚡ Power Dialer ({callableCount})
            </button>
            <button
              onClick={props.onSmsDrop}
              className="rounded-md bg-violet-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-violet-700"
            >
              SMS drop
            </button>
            <button
              onClick={props.onClearPicked}
              className="rounded-md border border-gray-300 bg-white px-2 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50"
            >
              Clear
            </button>
          </div>
        ) : (
          <span className="ml-auto text-[11px] text-gray-400">↕ click a column to sort · synced from Podio</span>
        )}
      </div>

      {/* the grid card — one horizontal scroll keeps all 12 columns next to the detail panel */}
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-gray-200 bg-white shadow-sm">
        <div className="scroll min-h-0 flex-1 overflow-auto">
          <div style={{ minWidth: "1240px" }}>
            <LeadGridHeader
              sort={props.sort}
              onSort={props.onSort}
              allChecked={allChecked}
              onToggleAll={() => props.onToggleAllInView(ids, allChecked)}
            />
            {sorted.map((l) => (
              <LeadGridRow
                key={l.podio_item_id}
                lead={l}
                selected={props.selectedId === l.podio_item_id}
                checked={props.picked.has(l.podio_item_id)}
                worked={!!props.worked[l.podio_item_id]}
                onSelect={props.onSelect}
                onToggle={props.onToggle}
              />
            ))}
            {sorted.length === 0 && (
              <div className="px-10 py-12 text-center text-sm text-gray-400">
                Queue clear · nothing to work in this view.
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}

/* ============================ COMMS ACTIVITY ============================ */
function commTone(t?: string | null) {
  const k = (t || "").toLowerCase();
  if (k.includes("text") || k.includes("sms")) return { dot: "bg-violet-500", label: "Text" };
  if (k.includes("voicemail") || k.includes("vm")) return { dot: "bg-amber-500", label: "Voicemail" };
  if (k.includes("incoming")) return { dot: "bg-emerald-500", label: "Inbound call" };
  if (k.includes("call") || k.includes("outgoing")) return { dot: "bg-blue-500", label: "Outbound call" };
  return { dot: "bg-gray-400", label: t || "Activity" };
}
function durStr(sec?: number | null) {
  if (!sec) return null;
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}
function whenStr(iso?: string | null) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(+d) ? "" : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function CommsActivity({ leadId }: { leadId: number }) {
  // Paint cached comms instantly (no spinner) when we've seen this lead recently —
  // prefetched neighbors and revisits show up immediately; still refresh in the bg.
  const [comms, setComms] = useState<Comm[]>(() => cachedComms(leadId) ?? []);
  const [loading, setLoading] = useState(() => cachedComms(leadId) === null);
  useEffect(() => {
    let alive = true;
    const cached = cachedComms(leadId);
    setComms(cached ?? []);
    setLoading(cached === null);
    fetchLeadComms(leadId).then((c) => {
      if (alive) {
        setComms(c);
        setLoading(false);
      }
    });
    return () => {
      alive = false;
    };
  }, [leadId]);

  return (
    <div className="border-t border-gray-100 px-5 py-4">
      <div className="mb-2 flex items-center gap-2">
        <p className="text-[10px] font-medium uppercase tracking-wide text-gray-400">Activity</p>
        {!loading && <span className="text-[11px] font-semibold tnum text-gray-400">{comms.length}</span>}
      </div>
      {loading && <p className="text-xs text-gray-400">Loading…</p>}
      {!loading && comms.length === 0 && <p className="text-xs text-gray-400">No calls or texts on file.</p>}
      <div className="space-y-3">
        {comms.slice(0, 12).map((c, i) => {
          const tone = commTone(c.comm_type);
          const status = c.outbound_status || c.inbound_status;
          const body = c.transcription || c.call_notes || c.text_message || c.voicemail || c.ai_notes;
          return (
            <div key={i} className="flex gap-2.5">
              <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${tone.dot}`} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 text-xs">
                  <span className="font-medium text-gray-700">{tone.label}</span>
                  {durStr(c.duration) && <span className="font-mono text-gray-400">{durStr(c.duration)}</span>}
                  {status && <span className="text-gray-400">· {status}</span>}
                  <span className="ml-auto text-gray-400">{whenStr(c.podio_created)}</span>
                </div>
                <div className="text-[11px] text-gray-400">{c.call_owner_name || "—"}</div>
                {body && <p className="mt-0.5 line-clamp-2 text-[12px] leading-snug text-gray-500">{body}</p>}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/* ============================ LEAD DETAIL ============================ */
function fmtInline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).map((p, i) =>
    p.startsWith("**") && p.endsWith("**") ? (
      <strong key={i} className="font-semibold text-gray-900">{p.slice(2, -2)}</strong>
    ) : (
      <span key={i}>{p}</span>
    ),
  );
}

function AiPanel({ lead }: { lead: Lead }) {
  const [kind, setKind] = useState<AiKind>("Auto");
  const [content, setContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const run = () => {
    setLoading(true);
    setErr(null);
    postAi(lead.podio_item_id, kind)
      .then((r) => setContent(r.content))
      .catch((e) => setErr(String(e?.message || e)))
      .finally(() => setLoading(false));
  };

  return (
    <div className="border-b border-gray-100 px-5 pb-5">
      <div className="flex items-center gap-2">
        <span className="rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold text-violet-700">AI</span>
        <p className="text-[10px] font-medium uppercase tracking-wide text-gray-400">Call prep</p>
        <select
          value={kind}
          onChange={(e) => setKind(e.target.value as AiKind)}
          className="ml-auto rounded border border-gray-200 bg-white px-1.5 py-1 text-[11px] text-gray-600 focus:outline-none"
        >
          {AI_KINDS.map((k) => (
            <option key={k} value={k}>{k}</option>
          ))}
        </select>
        <button
          onClick={run}
          disabled={loading}
          className="rounded-lg bg-violet-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-violet-700 disabled:cursor-not-allowed disabled:bg-gray-300"
        >
          {loading ? "Thinking…" : content ? "Regenerate" : "Generate"}
        </button>
      </div>
      {err && <p className="mt-2 rounded-lg bg-rose-50 px-3 py-2 text-[11px] text-rose-600">{err}</p>}
      {content ? (
        <div className="scroll mt-2 max-h-72 space-y-0.5 overflow-y-auto rounded-lg border border-violet-100 bg-violet-50/40 p-3 text-[12px] leading-relaxed text-gray-700">
          {content.split("\n").map((line, i) =>
            line.trim() === "---" ? (
              <hr key={i} className="my-1.5 border-violet-100" />
            ) : line.trim() === "" ? (
              <div key={i} className="h-1.5" />
            ) : (
              <p key={i}>{fmtInline(line)}</p>
            ),
          )}
        </div>
      ) : !loading && !err ? (
        <p className="mt-2 text-[11px] text-gray-400">
          Grounded script, likely objections &amp; next-best-action for this lead.
        </p>
      ) : null}
    </div>
  );
}

/** "Call from" picker — choose which owned Twilio number outbound calls show as
 *  caller ID. Reads the account's numbers from the dialer store (loaded once); hidden
 *  when Twilio isn't configured. The pick is per-browser and applies to every call. */
export function CallerIdPicker() {
  const { callerIds, callerId } = useDialer();
  useEffect(() => {
    loadCallerIds();
  }, []);
  const nums = Object.keys(callerIds);
  if (nums.length === 0) return null;
  return (
    <label className="mb-3 flex items-center gap-2">
      <span className="text-[10px] font-medium uppercase tracking-wide text-gray-400">Call from</span>
      <select
        value={callerId ?? ""}
        onChange={(e) => setCallerId(e.target.value)}
        title="The number your outbound calls will show as caller ID"
        className="ml-auto max-w-[230px] truncate rounded-md border border-gray-200 bg-white px-2 py-1 font-mono text-[11px] text-gray-800 focus:border-blue-400 focus:outline-none"
      >
        {nums.map((n) => (
          <option key={n} value={n}>
            {callerIds[n] ? `${n} · ${callerIds[n]}` : n}
          </option>
        ))}
      </select>
    </label>
  );
}

export function LeadDetail(props: {
  lead: Lead | null;
  dispo?: Disposition;
  calling: boolean;
  callTimer: string;
  onCall: () => void;
  onHangup: () => void;
  onDispose: (d: Disposition) => void;
}) {
  const { lead: l } = props;
  const [smsOpen, setSmsOpen] = useState(false);
  if (!l) {
    return (
      <aside className="grid w-[400px] shrink-0 place-items-center rounded-lg border border-dashed border-gray-300 bg-white text-center">
        <div>
          <p className="text-sm font-medium text-gray-500">No lead selected</p>
          <p className="mt-1 text-xs text-gray-400">Use J / K to move, Enter to open.</p>
        </div>
      </aside>
    );
  }
  const t = tempMeta(l.lead_temperature);
  const phone = firstPhone(l);
  const due = dueLabel(l.follow_up_date);
  const comp = l.compliance;
  const callable = comp?.callable ?? true;
  return (
    <>
    <aside className="scroll flex w-[400px] shrink-0 flex-col overflow-y-auto rounded-lg border border-gray-200 bg-white">
      {/* identity */}
      <div className="border-b border-gray-100 p-5">
        <div className="mb-2 flex flex-wrap items-center gap-1.5">
          <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${t.badge}`}><span className={`h-1.5 w-1.5 rounded-full ${t.dot}`} />{t.label}</span>
          {l.lead_status && (
            <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium text-gray-600">{l.lead_status}</span>
          )}
          <span className="ml-auto font-mono text-[11px] text-gray-400">#{l.app_item_id ?? "—"}</span>
        </div>
        <h2 className="text-lg font-semibold text-gray-900">{displayName(l)}</h2>
        <p className="mt-0.5 text-xs text-gray-500">{place(l)}</p>
      </div>

      {/* call card */}
      <div className="p-5">
        <div className="rounded-2xl border border-gray-200 bg-gray-50 p-4">
          <CallerIdPicker />
          <div className="flex items-center justify-between">
            <div>
              <p className="text-[10px] font-medium uppercase tracking-wide text-gray-400">
                {props.calling ? "On call" : "Primary line"}
              </p>
              <p className="mt-0.5 font-mono text-lg tnum text-gray-900">{phone || "no number"}</p>
            </div>
            {props.calling ? (
              <div className="flex items-center gap-2">
                <span className="font-mono text-sm tnum text-emerald-600">{props.callTimer}</span>
                <button
                  onClick={props.onHangup}
                  className="rounded-lg bg-rose-600 px-3 py-2 text-xs font-semibold text-white hover:bg-rose-700"
                >
                  End
                </button>
              </div>
            ) : (
              // Plain button (NOT a tel: anchor) so the smrtPhone extension never
              // mutates it — keeps the UI clean. onCall dials via the off-screen
              // anchor App maintains for the selected lead. Disabled = compliance gate.
              <button
                onClick={props.onCall}
                disabled={!phone || !callable}
                title={callable ? "Dials through the smrtPhone extension" : "Can't contact now — outside the calling window or on the DNC/suppression list"}
                className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-gray-300"
              >
                <span className="text-[10px]">●</span> Call
              </button>
            )}
          </div>
          <div className="mt-3 grid grid-cols-3 gap-2">
            <button
              onClick={() => phone && callable && setSmsOpen(true)}
              disabled={!callable || !phone}
              title={callable ? "Send an SMS through smrtPhone" : undefined}
              className="rounded-lg border border-gray-200 bg-white py-1.5 text-xs font-medium text-gray-600 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40"
            >
              Text
            </button>
            {(["VM Drop", "Email"] as const).map((a) => {
              const vm = a === "VM Drop"; // smrtPhone has no ringless-VM API — honestly disabled
              return (
                <button
                  key={a}
                  disabled
                  title={
                    vm
                      ? "Ringless VM drop needs a voice provider (Twilio) — not available on smrtPhone"
                      : "Email isn't wired up yet"
                  }
                  className="rounded-lg border border-gray-200 bg-white py-1.5 text-xs font-medium text-gray-600 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {a}
                </button>
              );
            })}
          </div>
          {comp && !callable ? (
            <div className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-[11px] font-medium text-amber-700">
              ⛔ Can't contact now — {comp.reasons.join("; ")}
            </div>
          ) : comp?.local_time ? (
            <div className="mt-3 text-[11px] text-gray-400">
              ✓ {comp.local_time} their time · clear to contact
            </div>
          ) : null}
        </div>
      </div>

      {/* AI call prep */}
      <AiPanel key={l.podio_item_id} lead={l} />

      {/* facts */}
      <div className="grid grid-cols-2 gap-2.5 px-5 py-4">
        <Fact label="Market" value={l.market_state || "—"} />
        <Fact label="Source" value={l.lead_source || "—"} />
        <Fact label="Assigned" value={l.assigned_to?.title || "Unassigned"} />
        <Fact label="Next" value={fmtDate(l.follow_up_date) || "Unscheduled"} red={due?.overdue} />
      </div>

      {/* notes */}
      {(l.ai_summary || l.latest_conv_notes) && (
        <div className="p-5">
          <div className="mb-1.5 flex items-center gap-2">
            <p className="text-[10px] font-medium uppercase tracking-wide text-gray-400">Last conversation</p>
            {l.ai_summary && (
              <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold text-blue-600">AI</span>
            )}
          </div>
          <p className="rounded-lg bg-gray-50 p-3 text-[13px] leading-relaxed text-gray-600">
            {l.ai_summary || l.latest_conv_notes}
          </p>
        </div>
      )}

      <CommsActivity leadId={l.podio_item_id} />

      {/* disposition */}
      <div className="mt-auto border-t border-gray-100 bg-gray-50 p-5">
        <div className="mb-2 flex items-center justify-between">
          <p className="text-[10px] font-medium uppercase tracking-wide text-gray-400">Disposition</p>
          {props.dispo ? (
            <span className="text-xs font-medium text-emerald-600">✓ Logged · {props.dispo}</span>
          ) : (
            <span className="text-xs text-gray-400">required to advance →</span>
          )}
        </div>
        <div className="grid grid-cols-4 gap-1.5">
          {DISPOSITIONS.map((d) => (
            <button
              key={d}
              onClick={() => props.onDispose(d)}
              className={`rounded-lg border px-2 py-2 text-[11px] font-medium transition-colors ${dispoBtn(d, props.dispo === d)}`}
            >
              {d}
            </button>
          ))}
        </div>
        <div className="mt-3 flex items-center gap-3">
          <SlackPunchout key={l.podio_item_id} leadId={l.podio_item_id} />
          {l.link && (
            <a
              href={l.link}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-[11px] text-gray-400 transition-colors hover:text-blue-600"
            >
              Open in Podio ↗
            </a>
          )}
        </div>
      </div>
    </aside>
    {smsOpen && phone && (
      <SmsComposeModal lead={l} phone={phone} onClose={() => setSmsOpen(false)} />
    )}
    </>
  );
}

function SmsComposeModal({ lead, phone, onClose }: { lead: Lead; phone: string; onClose: () => void }) {
  const first = displayName(lead).split(" ")[0] || "there";
  const [msg, setMsg] = useState(
    `Hi ${first}, this is 360HomeOffers following up about your property. Is now a good time to chat?`,
  );
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const send = () => {
    setSending(true);
    setErr(null);
    postSms(lead.podio_item_id, phone, msg)
      .then(() => setSent(true))
      .catch((e) => setErr(String(e?.message || e)))
      .finally(() => setSending(false));
  };

  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-gray-900/30 p-4" onClick={onClose}>
      <div className="w-full max-w-md rounded-xl border border-gray-200 bg-white shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2 border-b border-gray-100 px-5 py-3">
          <span className="rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold text-violet-700">SMS</span>
          <h2 className="truncate text-sm font-semibold text-gray-900">Text {displayName(lead)}</h2>
          <span className="ml-auto shrink-0 font-mono text-[11px] text-gray-400">{phone}</span>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-700">✕</button>
        </div>
        {sent ? (
          <div className="space-y-3 p-5 text-center">
            <div className="text-3xl">✅</div>
            <p className="text-sm font-medium text-gray-700">Message sent to {phone}</p>
            <button onClick={onClose} className="w-full rounded-lg bg-gray-900 py-2 text-sm font-semibold text-white hover:bg-black">
              Done
            </button>
          </div>
        ) : (
          <div className="space-y-3 p-5">
            <textarea
              value={msg}
              onChange={(e) => setMsg(e.target.value)}
              rows={4}
              className="w-full resize-none rounded-lg border border-gray-200 p-3 text-[13px] text-gray-700 focus:border-violet-400 focus:outline-none"
            />
            <p className="text-[11px] text-gray-400">
              A "Reply STOP to opt out" footer is appended automatically. Quiet-hours / DNC are re-checked at send time.
            </p>
            {err && <p className="rounded-lg bg-rose-50 px-3 py-2 text-[11px] text-rose-600">{err}</p>}
            <div className="flex gap-2">
              <button onClick={onClose} className="flex-1 rounded-lg border border-gray-300 bg-white py-2 text-sm font-medium text-gray-600 hover:bg-gray-50">
                Cancel
              </button>
              <button
                onClick={send}
                disabled={sending || !msg.trim()}
                className="flex-1 rounded-lg bg-violet-600 py-2 text-sm font-semibold text-white hover:bg-violet-700 disabled:bg-gray-300"
              >
                {sending ? "Sending…" : "Send SMS"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function SlackPunchout({ leadId }: { leadId: number }) {
  const [state, setState] = useState<"idle" | "posting" | "done" | "err">("idle");
  const go = () => {
    setState("posting");
    postLeadSlack(leadId)
      .then((r) => setState(r.ok ? "done" : "err"))
      .catch(() => setState("err"));
  };
  const label =
    state === "done" ? "✓ Sent to Slack"
    : state === "posting" ? "Posting…"
    : state === "err" ? "⚠ Slack error — retry"
    : "⚡ Punch out → Slack";
  return (
    <button
      onClick={go}
      disabled={state === "posting" || state === "done"}
      title="Escalate this lead to the team Slack channel (@-tags managers)"
      className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition-colors disabled:cursor-default ${
        state === "done"
          ? "border-emerald-200 bg-emerald-50 text-emerald-700"
          : state === "err"
          ? "border-rose-200 bg-rose-50 text-rose-600"
          : "border-gray-200 bg-white text-gray-600 hover:bg-gray-50"
      }`}
    >
      {label}
    </button>
  );
}

function Fact({ label, value, red }: { label: string; value: string; red?: boolean }) {
  return (
    <div className="rounded-xl border border-gray-200 bg-gray-50/60 px-3.5 py-3">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-gray-400">{label}</p>
      <p className={`mt-1 truncate text-sm font-medium ${red ? "text-red-600" : "text-gray-900"}`}>{value}</p>
    </div>
  );
}

/* ============================ FOOTER ============================ */
export function FooterBar({ source, count }: { source: "live" | "demo"; count: number }) {
  return (
    <footer className="flex h-9 shrink-0 items-center justify-between border-t border-gray-200 bg-white px-6 text-[11px] text-gray-400">
      <div className="flex items-center gap-3 font-mono">
        <Legend k="J/K" l="move" />
        <Legend k="C" l="call" />
        <Legend k="⌘K" l="search" />
      </div>
      <div className="flex items-center gap-2">
        <span className={`h-1.5 w-1.5 rounded-full ${source === "live" ? "bg-emerald-500" : "bg-amber-400"}`} />
        <span className="font-medium uppercase tracking-wide">{source === "live" ? "Sync Live" : "Demo Data"}</span>
        <span className="text-gray-300">·</span>
        <span className="font-semibold tnum">{count} in view</span>
      </div>
    </footer>
  );
}
function Legend({ k, l }: { k: string; l: string }) {
  return (
    <span className="flex items-center gap-1.5">
      <kbd className="rounded border border-gray-200 bg-gray-50 px-1.5 py-px text-[10px] text-gray-500">{k}</kbd>
      <span>{l}</span>
    </span>
  );
}

/* ============================ REMINDERS PANEL ============================ */
function notifAge(iso: string): string {
  const mins = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "now";
  if (mins < 60) return `${mins}m`;
  if (mins < 60 * 24) return `${Math.round(mins / 60)}h`;
  return `${Math.round(mins / (60 * 24))}d`;
}

export function RemindersPanel(props: {
  open: boolean;
  reminders: Reminder[];
  hasMore: boolean;
  notifications: CrmNotification[];
  onOpenLead: (id: number) => void;
  onOpenTask: (taskId: number) => void;
  onClose: () => void;
}) {
  if (!props.open) return null;
  return (
    <>
      <div className="fixed inset-0 z-30" onClick={props.onClose} />
      <div className="fixed right-4 top-[60px] z-40 w-[360px] overflow-hidden rounded-xl border border-gray-200 bg-white shadow-xl">
        {props.notifications.length > 0 && (
          <>
            <div className="flex items-center justify-between border-b border-gray-100 px-4 py-2.5">
              <span className="text-sm font-semibold text-gray-900">Notifications</span>
              <span className="text-xs font-semibold tnum text-gray-400">{props.notifications.length}</span>
            </div>
            <div className="scroll max-h-[40vh] overflow-y-auto border-b border-gray-100">
              {props.notifications.map((n) => {
                const p = n.payload || {};
                const assigned = n.kind === "task_assigned";
                return (
                  <button
                    key={n.id}
                    onClick={() => { if (assigned && p.task_id) props.onOpenTask(p.task_id); }}
                    className={`flex w-full items-start gap-3 border-b border-gray-50 px-4 py-2.5 text-left transition-colors ${assigned ? "hover:bg-emerald-50/40" : "hover:bg-gray-50"}`}
                  >
                    <span
                      className={`mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-full text-[13px] ${
                        assigned ? "bg-emerald-50 text-emerald-600" : "bg-blue-50 text-blue-600"
                      }`}
                    >
                      {assigned ? "☎" : "✓"}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className={`text-sm text-gray-900 ${n.read_at ? "" : "font-semibold"}`}>
                        {assigned
                          ? `${p.from || "A manager"} assigned you “${p.task_name || "a task"}”`
                          : `${p.by || "An agent"} completed “${p.task_name || "a task"}”`}
                      </div>
                      <div className="truncate text-[11px] text-gray-400">
                        {p.lead_count ?? "?"} lead{p.lead_count === 1 ? "" : "s"}
                        {p.strategy_name ? ` · ${p.strategy_name}` : ""} · {notifAge(n.created_at)} ago
                      </div>
                    </div>
                    {assigned && <span className="mt-1 whitespace-nowrap text-[11px] font-medium text-emerald-600">Dial →</span>}
                  </button>
                );
              })}
            </div>
          </>
        )}
        <div className="flex items-center justify-between border-b border-gray-100 px-4 py-2.5">
          <span className="text-sm font-semibold text-gray-900">Reminders to clear</span>
          <span className="text-xs font-semibold tnum text-gray-400">
            {props.reminders.length}
            {props.hasMore ? "+" : ""}
          </span>
        </div>
        <div className="scroll max-h-[60vh] overflow-y-auto">
          {props.reminders.length === 0 && (
            <div className="px-4 py-10 text-center text-sm text-gray-400">All clear — nothing overdue.</div>
          )}
          {props.reminders.map((r) => (
            <button
              key={r.podio_item_id}
              onClick={() => props.onOpenLead(r.podio_item_id)}
              className="flex w-full items-center gap-3 border-b border-gray-50 px-4 py-2.5 text-left transition-colors hover:bg-gray-50"
            >
              <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-red-50 text-[10px] font-bold text-red-600">
                {r.days_overdue}d
              </span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium text-gray-900">{r.name || "Lead"}</div>
                <div className="truncate text-[11px] text-gray-400">
                  {r.lead_status} · due {r.follow_up}
                </div>
              </div>
              <span className="text-[11px] font-medium text-blue-600">Work →</span>
            </button>
          ))}
        </div>
        <div className="border-t border-gray-100 px-4 py-2 text-[11px] text-gray-400">
          Reminders clear when you log a disposition.
        </div>
      </div>
    </>
  );
}

/* ============================ PASS-OFF POPUP ============================ */
// Undismissable: no backdrop-click or X close — the agent must acknowledge or open it.
export function PassoffPopup(props: {
  passoff: StreamEvent;
  onOpen: (id: number) => void;
  onDismiss: () => void;
}) {
  const p = props.passoff;
  return (
    <div className="fixed inset-0 z-[60] grid place-items-center bg-gray-900/50 p-4">
      <motion.div
        initial={{ scale: 0.9, opacity: 0, y: 8 }}
        animate={{ scale: 1, opacity: 1, y: 0 }}
        className="w-full max-w-sm overflow-hidden rounded-xl border border-amber-200 bg-white shadow-2xl"
      >
        <div className="flex items-center gap-2 bg-amber-50 px-5 py-3">
          <span className="text-lg">📥</span>
          <h2 className="text-sm font-bold text-amber-900">Lead passed to you</h2>
          <span className="ml-auto flex h-2 w-2 animate-pulse rounded-full bg-amber-500" />
        </div>
        <div className="p-5">
          <p className="text-base font-semibold text-gray-900">{p.lead_name || "New lead"}</p>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-gray-500">
            {p.phone && <span className="font-mono text-gray-700">{p.phone}</span>}
            {p.status && <span>· {p.status}</span>}
            {p.prev_assignee && <span>· from {p.prev_assignee}</span>}
          </div>
          <p className="mt-2 text-[12px] text-gray-400">This was just assigned to you — work it now.</p>
          <div className="mt-4 flex gap-2">
            <button
              onClick={() => p.item_id && props.onOpen(p.item_id)}
              className="flex-1 rounded-lg bg-amber-600 py-2 text-sm font-semibold text-white transition-colors hover:bg-amber-700"
            >
              Open lead now →
            </button>
            <button
              onClick={props.onDismiss}
              className="rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-600 hover:bg-gray-50"
            >
              Acknowledge
            </button>
          </div>
        </div>
      </motion.div>
    </div>
  );
}

/* ============================ DIAL QUEUE HUD ============================ */
export function DialQueueHud(props: {
  pos: number; // 1-based position of the current lead
  total: number;
  onSkip: () => void;
  onStop: () => void;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      className="fixed bottom-6 left-1/2 z-40 flex -translate-x-1/2 items-center gap-3 rounded-full border border-blue-200 bg-white px-4 py-2 shadow-lg"
    >
      <span className="grid h-6 w-6 place-items-center rounded-full bg-blue-600 text-[10px] font-bold text-white">●</span>
      <span className="text-xs font-semibold text-gray-900">Power-dial queue</span>
      <span className="font-mono text-[11px] tnum text-gray-500">
        {props.pos} / {props.total} · {Math.max(0, props.total - props.pos)} left
      </span>
      <span className="text-[10px] text-gray-400">sequential click-to-call</span>
      <button
        onClick={props.onSkip}
        className="rounded-md border border-gray-300 bg-white px-2 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50"
      >
        Skip
      </button>
      <button
        onClick={props.onStop}
        className="rounded-md bg-rose-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-rose-700"
      >
        Stop
      </button>
    </motion.div>
  );
}

/* ============================ AUTO-DIAL ============================ */
const PHASE_META: Record<string, { label: string; dot: string; ring: string }> = {
  dialing: { label: "Dialing", dot: "bg-blue-500", ring: "border-blue-200" },
  ringing: { label: "Ringing", dot: "bg-blue-500", ring: "border-blue-200" },
  connected: { label: "Connected — you're live", dot: "bg-emerald-500", ring: "border-emerald-200" },
  retrying: { label: "No answer", dot: "bg-amber-500", ring: "border-amber-200" },
  texting: { label: "Texting", dot: "bg-violet-500", ring: "border-violet-200" },
  blocked: { label: "Blocked", dot: "bg-rose-500", ring: "border-rose-200" },
  done: { label: "Done", dot: "bg-gray-400", ring: "border-gray-200" },
};

/** Control bar that picks a strategy and launches / stops the desk auto-dialer. */
export function AutoDialBar(props: {
  strategies: Strategy[];
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  readyCount: number;
  running: boolean;
  onStart: () => void;
  onStop: () => void;
  onManage: () => void;
}) {
  const hasStrategies = props.strategies.length > 0;
  return (
    <div className="flex items-center gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2">
      <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-gray-700">
        <span className="text-amber-500">⚡</span> Auto-dial
      </span>
      {hasStrategies ? (
        <>
          <select
            value={props.selectedId ?? ""}
            disabled={props.running}
            onChange={(e) => props.onSelect(e.target.value ? Number(e.target.value) : null)}
            className="rounded-md border border-gray-200 px-2 py-1 text-xs text-gray-700 focus:border-blue-400 focus:outline-none disabled:bg-gray-50"
          >
            <option value="">Choose a strategy…</option>
            {props.strategies.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          {props.running ? (
            <button
              onClick={props.onStop}
              className="rounded-md bg-rose-600 px-3 py-1 text-xs font-semibold text-white hover:bg-rose-700"
            >
              Stop
            </button>
          ) : (
            <button
              onClick={props.onStart}
              disabled={props.selectedId == null || props.readyCount === 0}
              className="rounded-md bg-blue-600 px-3 py-1 text-xs font-semibold text-white hover:bg-blue-700 disabled:bg-gray-300"
            >
              Start ({props.readyCount})
            </button>
          )}
          <span className="text-[11px] text-gray-400">
            {props.running
              ? "running the queue…"
              : "calls each callable lead, texts on no-answer"}
          </span>
        </>
      ) : (
        <span className="text-[11px] text-gray-500">No strategies yet —</span>
      )}
      <button
        onClick={props.onManage}
        className="ml-auto rounded-md border border-gray-300 bg-white px-2 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50"
      >
        {hasStrategies ? "Manage" : "Create one"}
      </button>
    </div>
  );
}

/** Floating live status of the running auto-dialer (replaces the manual queue HUD). */
export function AutoDialHud(props: {
  state: AutoDialState | null;
  strategyName: string;
  pos: number;
  total: number;
  onSkip: () => void;
  onStop: () => void;
}) {
  const phase = props.state?.phase ?? "done";
  const meta = PHASE_META[phase] ?? PHASE_META.done;
  const live = phase === "dialing" || phase === "ringing" || phase === "retrying" || phase === "texting";
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      className={`fixed bottom-6 left-1/2 z-40 flex -translate-x-1/2 items-center gap-3 rounded-2xl border bg-white px-4 py-2.5 shadow-lg ${meta.ring}`}
    >
      <span className="inline-flex items-center gap-1.5">
        <span className={`h-2.5 w-2.5 rounded-full ${meta.dot} ${live ? "animate-pulse" : ""}`} />
        <span className="text-xs font-semibold text-gray-900">⚡ {props.strategyName}</span>
      </span>
      <span className="font-mono text-[11px] tnum text-gray-500">
        {props.pos} / {props.total}
      </span>
      <div className="min-w-0 border-l border-gray-200 pl-3 text-xs">
        <div className="flex items-center gap-1.5">
          <span className="font-semibold text-gray-800">{meta.label}</span>
          {props.state && (phase === "dialing" || phase === "ringing" || phase === "retrying") && (
            <span className="text-gray-400">
              · attempt {props.state.attempt}/{props.state.maxAttempts}
            </span>
          )}
        </div>
        <div className="max-w-[260px] truncate text-[11px] text-gray-500">
          {props.state?.name}
          {props.state?.note ? ` — ${props.state.note}` : ""}
        </div>
      </div>
      <button
        onClick={props.onSkip}
        className="rounded-md border border-gray-300 bg-white px-2 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50"
      >
        Skip
      </button>
      <button
        onClick={props.onStop}
        className="rounded-md bg-rose-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-rose-700"
      >
        Stop
      </button>
    </motion.div>
  );
}

/* ===================== POST-CALL NOTES + DISPOSITION ===================== */
/** Mirrors what the smrtPhone extension prompts after a call: free-text notes + a
 *  disposition status. Saving writes to the smrtPhone call record (→ Podio comms) and,
 *  during an auto-dial run, the chosen status drives advance-vs-redial instantly. */
export function CallNotesCard(props: {
  call: { sid?: string; to: string; name?: string };
  statuses: CallStatusOption[];
  saving?: boolean;
  onSubmit: (status: CallStatusOption, notes: string) => void;
}) {
  const [notes, setNotes] = useState("");
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      className="fixed bottom-6 right-6 z-50 w-80 rounded-xl border border-gray-200 bg-white p-4 shadow-xl"
    >
      <div className="mb-1 flex items-center gap-2">
        <span className="rounded bg-gray-900 px-1.5 py-0.5 text-[10px] font-semibold text-white">CALL ENDED</span>
        <span className="truncate text-sm font-semibold text-gray-900">{props.call.name || props.call.to}</span>
      </div>
      <p className="mb-2 text-[11px] text-gray-500">Notes + disposition — saves to smrtPhone (→ Podio).</p>
      <textarea
        value={notes}
        autoFocus
        onChange={(e) => setNotes(e.target.value)}
        rows={3}
        placeholder="Call notes…"
        className="mb-3 w-full resize-none rounded-lg border border-gray-200 p-2 text-[13px] text-gray-700 focus:border-blue-400 focus:outline-none"
      />
      <div className="flex gap-2">
        {props.statuses.map((s) => {
          const t = s.text.toLowerCase();
          const answered = t.includes("answer") && !t.includes("no answer");
          return (
            <button
              key={s.id}
              disabled={props.saving}
              onClick={() => props.onSubmit(s, notes)}
              className={`flex-1 rounded-lg px-2 py-2 text-xs font-semibold text-white disabled:opacity-50 ${
                answered ? "bg-emerald-600 hover:bg-emerald-700" : "bg-rose-600 hover:bg-rose-700"
              }`}
            >
              {s.text}
            </button>
          );
        })}
      </div>
    </motion.div>
  );
}

/* ====================== CALL TRANSFER / PASS-OFF ======================= */
/** Shown while on a live call: pass it to a teammate (or any number). "Transfer" is a
 *  blind hand-off (you drop); "Warm" adds them so you can brief, then hang up. */
export function TransferControl(props: {
  agents: Agent[];
  busy?: boolean;
  result?: string | null;
  onTransfer: (number: string, warm: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const [num, setNum] = useState("");
  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        className="rounded-md border border-cyan-300 bg-cyan-50 px-2 py-1 text-[11px] font-semibold text-cyan-700 hover:bg-cyan-100"
      >
        ⇄ Transfer
      </button>
    );
  }
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-cyan-200 bg-white p-2">
      {props.agents.length > 0 && (
        <select
          value=""
          onChange={(e) => e.target.value && setNum(e.target.value)}
          className="rounded border border-gray-200 px-2 py-1 text-[11px] text-gray-700"
        >
          <option value="">Pick a teammate…</option>
          {props.agents.map((a) => (
            <option key={a.number} value={a.number}>
              {a.name || a.number}
            </option>
          ))}
        </select>
      )}
      <input
        value={num}
        onChange={(e) => setNum(e.target.value)}
        placeholder="+1 number…"
        className="w-40 rounded border border-gray-200 px-2 py-1 font-mono text-[11px] text-gray-700"
      />
      <div className="flex items-center gap-1">
        <button
          disabled={!num.trim() || props.busy}
          onClick={() => props.onTransfer(num.trim(), false)}
          className="flex-1 rounded bg-cyan-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-cyan-700 disabled:bg-gray-300"
        >
          Transfer
        </button>
        <button
          disabled={!num.trim() || props.busy}
          onClick={() => props.onTransfer(num.trim(), true)}
          className="flex-1 rounded border border-cyan-300 px-2 py-1 text-[11px] font-semibold text-cyan-700 hover:bg-cyan-50 disabled:opacity-50"
        >
          Warm
        </button>
        <button onClick={() => setOpen(false)} className="px-1 text-gray-400 hover:text-gray-700">
          ✕
        </button>
      </div>
      {props.result && <span className="text-[10px] text-gray-500">{props.result}</span>}
    </div>
  );
}

/* ===================== VOICEMAIL DROP ===================== */
/** Manage prerecorded voicemail-drop clips (record in-browser or upload). The call
 *  stays on smrtPhone; these clips get injected into the live call. */
export function VmRecordings(props: {
  recordings: VmRecording[];
  busy?: boolean;
  onUpload: (name: string, blob: Blob) => void;
  onDelete: (id: number) => void;
}) {
  const [recording, setRecording] = useState(false);
  const [name, setName] = useState("");
  const recRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const start = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mr = new MediaRecorder(stream);
      chunksRef.current = [];
      mr.ondataavailable = (e) => e.data.size && chunksRef.current.push(e.data);
      mr.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunksRef.current, { type: "audio/webm" });
        if (blob.size) props.onUpload(name.trim() || `Voicemail ${new Date().toLocaleDateString()}`, blob);
        setName("");
      };
      recRef.current = mr;
      mr.start();
      setRecording(true);
    } catch {
      alert("Microphone access is needed to record a voicemail clip.");
    }
  };
  const stop = () => {
    recRef.current?.stop();
    setRecording(false);
  };
  return (
    <div className="rounded-xl border border-gray-200 bg-white p-4">
      <h2 className="text-sm font-semibold text-gray-900">Voicemail drop clips</h2>
      <p className="mb-3 text-xs text-gray-500">
        Prerecorded messages to drop into a live call when you reach a lead's voicemail. The call
        stays on smrtPhone — we just inject this audio.
      </p>
      <div className="mb-3 flex items-center gap-2">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Clip name…"
          className="flex-1 rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-800 focus:border-blue-400 focus:outline-none"
        />
        {recording ? (
          <button onClick={stop} className="rounded-lg bg-rose-600 px-3 py-2 text-sm font-semibold text-white hover:bg-rose-700">
            ■ Stop
          </button>
        ) : (
          <button onClick={start} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-semibold text-white hover:bg-blue-700">
            ● Record
          </button>
        )}
        <label className="cursor-pointer rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-600 hover:bg-gray-50">
          Upload
          <input
            type="file"
            accept="audio/*"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) props.onUpload(name.trim() || f.name.replace(/\.[^.]+$/, ""), f);
              setName("");
              e.target.value = "";
            }}
          />
        </label>
      </div>
      {props.recordings.length === 0 ? (
        <p className="text-xs text-gray-400">No clips yet — record or upload one.</p>
      ) : (
        <div className="space-y-2">
          {props.recordings.map((r) => (
            <div key={r.id} className="flex items-center gap-2 rounded-lg border border-gray-100 px-3 py-2">
              <span className="truncate text-sm text-gray-800">{r.name}</span>
              <audio controls src={vmAudioUrl(r.id)} className="ml-auto h-8" />
              <button
                onClick={() => props.onDelete(r.id)}
                className="rounded-md border border-rose-200 px-2 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50"
              >
                Delete
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** In-call "Drop VM" picker — appears while on a live call. */
export function VmDropButton(props: {
  recordings: VmRecording[];
  busy?: boolean;
  onDrop: (id: number) => void;
}) {
  const [open, setOpen] = useState(false);
  if (props.recordings.length === 0) return null;
  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        className="rounded-md border border-amber-300 bg-amber-50 px-2 py-1 text-[11px] font-semibold text-amber-700 hover:bg-amber-100"
      >
        ▶ Drop VM
      </button>
    );
  }
  return (
    <div className="flex flex-col gap-1 rounded-lg border border-amber-200 bg-white p-1.5">
      {props.recordings.map((r) => (
        <button
          key={r.id}
          disabled={props.busy}
          onClick={() => {
            setOpen(false);
            props.onDrop(r.id);
          }}
          className="rounded px-2 py-1 text-left text-[11px] font-medium text-gray-700 hover:bg-amber-50 disabled:opacity-50"
        >
          {r.name}
        </button>
      ))}
      <button onClick={() => setOpen(false)} className="px-1 text-right text-[10px] text-gray-400 hover:text-gray-700">
        cancel
      </button>
    </div>
  );
}

/* ============================ SMS DROP MODAL ============================ */
export function SmsDropModal(props: { leads: Lead[]; onClose: () => void }) {
  const [tpl, setTpl] = useState(
    "Hi {first_name}, this is 360HomeOffers following up on your property in {city}. Still open to a cash offer?",
  );
  const [result, setResult] = useState<SmsDropResult | null>(null);
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const withPhone = props.leads.filter((l) => firstPhone(l));
  const sendable = withPhone.filter((l) => l.compliance?.callable ?? true);
  const skipped = props.leads.length - sendable.length;

  const send = () => {
    setSending(true);
    setErr(null);
    // post only the client-sendable set so `requested` matches the previewed count
    // (the server still re-checks each recipient at send time)
    postSmsDrop(sendable.map((l) => l.podio_item_id), tpl)
      .then(setResult)
      .catch((e) => setErr(String(e?.message || e)))
      .finally(() => setSending(false));
  };

  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-gray-900/30 p-4" onClick={props.onClose}>
      <div
        className="w-full max-w-lg rounded-xl border border-gray-200 bg-white shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2 border-b border-gray-100 px-5 py-3">
          <span className="rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold text-violet-700">SMS</span>
          <h2 className="text-sm font-semibold text-gray-900">Bulk SMS drop</h2>
          <span className="ml-auto text-[11px] text-gray-400">{props.leads.length} selected</span>
          <button onClick={props.onClose} className="text-gray-400 hover:text-gray-700">✕</button>
        </div>

        {result ? (
          <div className="space-y-3 p-5">
            <div className="grid grid-cols-3 gap-2 text-center">
              <div className="rounded-lg bg-emerald-50 p-3">
                <div className="text-lg font-bold text-emerald-700">{result.sent.length}</div>
                <div className="text-[10px] uppercase tracking-wide text-emerald-600">Sent</div>
              </div>
              <div className="rounded-lg bg-amber-50 p-3">
                <div className="text-lg font-bold text-amber-700">{result.skipped.length}</div>
                <div className="text-[10px] uppercase tracking-wide text-amber-600">Skipped</div>
              </div>
              <div className="rounded-lg bg-rose-50 p-3">
                <div className="text-lg font-bold text-rose-700">{result.failed.length}</div>
                <div className="text-[10px] uppercase tracking-wide text-rose-600">Failed</div>
              </div>
            </div>
            {result.skipped.length > 0 && (
              <div className="scroll max-h-32 overflow-y-auto rounded-lg bg-gray-50 p-2 text-[11px] text-gray-500">
                {result.skipped.slice(0, 30).map((s) => (
                  <div key={s.id}>
                    #{s.id} — {s.reasons.join("; ")}
                  </div>
                ))}
              </div>
            )}
            <button
              onClick={props.onClose}
              className="w-full rounded-lg bg-gray-900 py-2 text-sm font-semibold text-white hover:bg-black"
            >
              Done
            </button>
          </div>
        ) : (
          <div className="space-y-3 p-5">
            <textarea
              value={tpl}
              onChange={(e) => setTpl(e.target.value)}
              rows={4}
              className="w-full resize-none rounded-lg border border-gray-200 p-3 text-[13px] text-gray-700 focus:border-violet-400 focus:outline-none"
            />
            <p className="text-[11px] text-gray-400">
              Tokens: <code className="text-gray-500">{"{first_name}"}</code> <code className="text-gray-500">{"{city}"}</code>{" "}
              <code className="text-gray-500">{"{state}"}</code>. A "Reply STOP to opt out" footer is appended automatically.
            </p>
            <div className="rounded-lg bg-violet-50/50 px-3 py-2 text-[12px] text-gray-600">
              <span className="font-semibold text-emerald-700">{sendable.length} will send</span> ·{" "}
              <span className="text-amber-700">{skipped} skipped</span> (after-hours / DNC / no phone). Each recipient is
              re-checked at send time on the server.
            </div>
            {err && <p className="rounded-lg bg-rose-50 px-3 py-2 text-[11px] text-rose-600">{err}</p>}
            <div className="flex gap-2">
              <button
                onClick={props.onClose}
                className="flex-1 rounded-lg border border-gray-300 bg-white py-2 text-sm font-medium text-gray-600 hover:bg-gray-50"
              >
                Cancel
              </button>
              <button
                onClick={send}
                disabled={sending || sendable.length === 0 || !tpl.trim()}
                className="flex-1 rounded-lg bg-violet-600 py-2 text-sm font-semibold text-white hover:bg-violet-700 disabled:bg-gray-300"
              >
                {sending ? "Sending…" : `Send to ${sendable.length}`}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
