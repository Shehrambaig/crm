import { useEffect, useRef, useState, type ReactNode } from "react";
import { motion } from "framer-motion";
import { ArrowUpRight, Sparkle } from "@phosphor-icons/react";
import { AgentAvatar } from "./avatar";
import logo360 from "./assets/360-logo.webp";
import type { CrmNotification } from "./api";
import {
  vmAudioUrl,
  type Reminder,
  type StreamEvent,
  type CallStatusOption,
  type Agent,
  type VmRecording,
} from "./api";
import { useDialer, loadCallerIds, setCallerId } from "./dialer";

/* ============================ TOP NAV ============================ */
export function TopNav(props: {
  agent: { label: string; dot: string; ring: string; timer: string };
  coachOn: boolean;
  onCoachToggle: (on: boolean) => void;
  onOpenCoach: () => void;
  tab: Tab;
  onTab: (t: Tab) => void;
  /** big header title when the content area isn't a Tab (embedded #admin pages) */
  titleOverride?: string;
  user: { name: string; email?: string | null; avatar?: string | null; isManager: boolean };
  onLogout: () => void;
  reminders: number;
  notifications: number;
  onReminders: () => void;
}) {
  const { agent } = props;
  const TITLES: Record<string, string> = {
    desk: "AI Voice Call Center",
    leads: "Seller Leads",
    agendas: "Manage Agendas",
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
        {props.titleOverride ?? TITLES[props.tab] ?? "AI Voice Call Center"}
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
          <AgentAvatar
            email={props.user.email}
            name={props.user.name}
            size={40}
            className="border-2 border-white shadow-[0_1px_2px_rgba(16,24,40,0.05)]"
          />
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
type Tab = "desk" | "dialer" | "leads" | "agendas" | "reports" | "inbound" | "inbox" | "monitor" | "strategy" | "playlist" | "powerdialer";
type NavItem = { key: Tab; label: string; icon: ReactNode; runDot?: boolean; badge?: number };

// The Twilio group's children — every page of the #admin Phone System shell,
// keyed by its AdminPage hash segment (admin.tsx owns the pages themselves).
const TWILIO_PAGES: { page: string; label: string; icon: ReactNode }[] = [
  { page: "numbers", label: "Numbers Hub", icon: <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" /> },
  { page: "buy", label: "Buy Numbers", icon: (<><circle cx="11" cy="11" r="7" /><path d="m21 21-4.35-4.35M11 8v6M8 11h6" /></>) },
  { page: "assign", label: "Assign & Route", icon: (<><path d="M4 7h9M4 12h6M4 17h9" /><path d="m16 9 4 3-4 3" /></>) },
  { page: "users", label: "Users & Caller IDs", icon: (<><circle cx="9" cy="8" r="3.2" /><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M17 4.5a3.2 3.2 0 0 1 0 7M21 20c0-2.6-1.7-4.9-4-5.7" /></>) },
  { page: "dnc", label: "DNC / Suppression", icon: (<><circle cx="12" cy="12" r="9" /><path d="m5.5 5.5 13 13" /></>) },
  { page: "settings", label: "Settings", icon: (<><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></>) },
];

const NavIcon = ({ icon, small = false }: { icon: ReactNode; small?: boolean }) => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.8}
    strokeLinecap="round"
    strokeLinejoin="round"
    className={small ? "h-4 w-4 shrink-0" : "h-[18px] w-[18px] shrink-0"}
  >
    {icon}
  </svg>
);

export function Sidebar(props: {
  tab: Tab;
  onTab: (t: Tab) => void;
  runActive?: boolean;
  inboxUnread?: number;
  /** the Manual Dialer panel is open (docked beside its row) — row shows pressed */
  dialerOpen?: boolean;
  /** shows the Twilio group (the #admin phone-system pages) — backend 403s non-admins */
  isAdmin?: boolean;
  /** the embedded #admin page currently on screen (null when a normal tab is) */
  adminPage?: string | null;
  /** open the live-box-safe On-Call cockpit demo (dummy multi-line call page) */
  onDemo?: () => void;
}) {
  // The team reads labels, not icons (user request 2026-07-08) — the rail is always
  // expanded with every destination written out. Order follows an agent's day
  // (2026-07-09): overview → leads → outbound dialing → incoming comms, with the
  // supervision/config surfaces below a "Manage" divider. The outbound surfaces
  // live in one collapsible "Dialing" group; Manual Dialer stays top-level right
  // beneath it (it's a panel toggle, not a page — grouping it would make one
  // group item behave differently from its siblings).
  const [dialingOpen, setDialingOpen] = useState(
    () => localStorage.getItem("crm-nav-dialing") !== "0",
  );
  const toggleDialing = () =>
    setDialingOpen((o) => {
      localStorage.setItem("crm-nav-dialing", o ? "0" : "1");
      return !o;
    });
  // Icon-only pin (user request 2026-07-13, refining 2026-07-08's always-labeled
  // rail): collapsing frees width for the chat rail; labels come back on demand
  // and the choice persists. Expanded stays the default.
  const [mini, setMini] = useState(() => localStorage.getItem("crm-rail-min") === "1");
  const toggleMini = () =>
    setMini((m) => {
      localStorage.setItem("crm-rail-min", m ? "0" : "1");
      return !m;
    });
  // the Manual Dialer panel docks beside the rail (fixed-positioned) — publish the
  // live rail width so it never floats over a collapsed rail's empty space
  useEffect(() => {
    document.documentElement.style.setProperty("--railw", mini ? "68px" : "224px");
  }, [mini]);

  const main: NavItem[] = [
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
      key: "leads",
      label: "Seller Leads",
      icon: (
        <>
          <ellipse cx="12" cy="5.5" rx="8" ry="3" />
          <path d="M4 5.5V12c0 1.7 3.6 3 8 3s8-1.3 8-3V5.5" />
          <path d="M4 12v6.5c0 1.7 3.6 3 8 3s8-1.3 8-3V12" />
        </>
      ),
    },
    {
      key: "agendas",
      label: "Manage Agendas",
      icon: (
        <>
          <rect x="3.5" y="4.5" width="17" height="16" rx="2.5" />
          <path d="M3.5 9h17M8 3v3M16 3v3" />
          <path d="M7.5 13h3M13.5 13h3M7.5 16.5h3M13.5 16.5h3" />
        </>
      ),
    },
  ];
  const dialing: NavItem[] = [
    {
      key: "playlist",
      label: "Playlist",
      runDot: true,
      icon: <path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" />,
    },
    // "Set Strategy" retired from the rail 2026-07-14 — dialing patterns are now
    // authored on the Manage Agendas → Dialing Patterns tab (#strategy still routes).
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
  const manualDialer: NavItem = {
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
  };
  const comms: NavItem[] = [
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
      key: "inbound",
      label: "Inbound Calls",
      icon: (
        <>
          <path d="M12 3v10m0 0 4-4m-4 4-4-4" />
          <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
        </>
      ),
    },
  ];
  const manage: NavItem[] = [
    {
      key: "monitor",
      label: "Live Monitoring",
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
  ];

  const row = (it: NavItem, child = false) => {
    // an embedded admin page owns the content area — no Tab row is "current" then
    const on =
      (!props.adminPage && props.tab === it.key) || (it.key === "dialer" && !!props.dialerOpen);
    return (
      <button
        key={it.key}
        onClick={() => props.onTab(it.key)}
        aria-label={it.label}
        title={mini ? it.label : undefined}
        className={`relative flex items-center rounded-full font-semibold transition-all ${
          mini
            ? `${child ? "h-9 w-9" : "h-11 w-11"} shrink-0 justify-center self-center`
            : `w-full gap-2.5 text-left ${child ? "h-9 px-3 text-[12.5px]" : "h-11 px-3.5 text-[13px]"}`
        } ${
          on
            ? "bg-gray-900 text-white shadow-[0_8px_18px_-6px_rgba(16,24,40,0.55)]"
            : "text-gray-600 hover:bg-white/80 hover:text-gray-900"
        }`}
      >
        <NavIcon icon={it.icon} small={child} />
        {!mini && <span className="truncate">{it.label}</span>}
        {it.runDot && props.runActive && (
          <span
            title="Run in progress"
            className={`shrink-0 rounded-full bg-emerald-500 ${
              mini ? "absolute -right-0.5 -top-0.5 h-2.5 w-2.5 ring-2 ring-canvas" : "ml-auto h-2.5 w-2.5"
            }`}
          />
        )}
        {!!it.badge && (
          <span
            title={`${it.badge} unread`}
            className={`grid shrink-0 place-items-center rounded-full font-bold tabular-nums ${
              mini
                ? "absolute -right-1 -top-1 h-4 min-w-[16px] px-0.5 text-[8px]"
                : "ml-auto h-[18px] min-w-[18px] px-1 text-[9px]"
            } ${on ? "bg-white text-rose-600 ring-1 ring-gray-900" : "bg-rose-500 text-white"}`}
          >
            {it.badge > 99 ? "99+" : it.badge}
          </span>
        )}
      </button>
    );
  };

  const dialingChildActive = dialing.some((c) => c.key === props.tab);

  return (
    <aside
      className={`flex shrink-0 flex-col gap-4 py-5 transition-[width] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] ${
        mini ? "w-[68px] px-2" : "w-[224px] px-3"
      }`}
    >
      <div className={`flex items-center ${mini ? "flex-col gap-2" : "gap-2.5 px-1"}`}>
        <img
          src={logo360}
          alt="360 Home Offers"
          className="h-11 w-11 shrink-0 rounded-full border border-white bg-white/80 object-contain p-1 shadow-[0_1px_2px_rgba(16,24,40,0.05)]"
        />
        {!mini && (
          <div className="min-w-0 leading-tight">
            <div className="whitespace-nowrap text-[12.5px] font-bold text-gray-900">360 Home Offers</div>
            <div className="text-[10px] font-medium text-gray-400">Acquisitions Desk</div>
          </div>
        )}
        <button
          onClick={toggleMini}
          aria-expanded={!mini}
          title={mini ? "Expand the menu" : "Collapse the menu to icons"}
          className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-gray-400 transition-colors hover:bg-white/80 hover:text-gray-900 ${
            mini ? "" : "ml-auto"
          }`}
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={2}
            strokeLinecap="round"
            strokeLinejoin="round"
            className={`h-3.5 w-3.5 transition-transform duration-300 ${mini ? "rotate-180" : ""}`}
          >
            <path d="m11 7-5 5 5 5M18 7l-5 5 5 5" />
          </svg>
        </button>
      </div>

      <nav className="flex flex-1 flex-col gap-1">
        {main.map((it) => row(it))}

        {/* Dialing group (outbound) — collapsed, the parent carries the active state + run dot */}
        <button
          onClick={toggleDialing}
          aria-expanded={dialingOpen}
          aria-label={dialingOpen ? "Collapse the Dialing group" : "Expand the Dialing group"}
          title={mini ? "Dialing" : undefined}
          className={`relative flex items-center rounded-full text-[13px] font-semibold transition-all ${
            mini ? "h-11 w-11 shrink-0 justify-center self-center" : "h-11 w-full gap-2.5 px-3.5 text-left"
          } ${
            !dialingOpen && dialingChildActive
              ? "bg-gray-900 text-white shadow-[0_8px_18px_-6px_rgba(16,24,40,0.55)]"
              : "text-gray-600 hover:bg-white/80 hover:text-gray-900"
          }`}
        >
          <NavIcon icon={<path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />} />
          {!mini && <span className="truncate">Dialing</span>}
          {props.runActive && !dialingOpen && (
            <span
              title="Run in progress"
              className={`shrink-0 rounded-full bg-emerald-500 ${
                mini ? "absolute -right-0.5 -top-0.5 h-2.5 w-2.5 ring-2 ring-canvas" : "h-2.5 w-2.5"
              }`}
            />
          )}
          {!mini && (
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              className={`ml-auto h-3.5 w-3.5 shrink-0 transition-transform ${dialingOpen ? "rotate-180" : ""}`}
            >
              <path d="m6 9 6 6 6-6" />
            </svg>
          )}
        </button>
        {dialingOpen && (
          <div
            className={
              mini
                ? "flex flex-col items-center gap-1"
                : "ml-[22px] flex flex-col gap-1 border-l border-gray-300/70 pl-2"
            }
          >
            {dialing.map((it) => row(it, true))}
          </div>
        )}
        {row(manualDialer)}

        <div className="h-1.5 shrink-0" />
        {comms.map((it) => row(it))}

        {/* Manage — supervision & config, visually set apart for everyone */}
        {mini ? (
          <span className="mx-auto mb-0.5 mt-3 h-px w-7 shrink-0 bg-gray-300/60" title="Manage" />
        ) : (
          <div className="flex items-center gap-2 px-3.5 pb-0.5 pt-3">
            <span className="text-[10px] font-bold uppercase tracking-[0.14em] text-gray-400">Manage</span>
            <span className="h-px flex-1 bg-gray-300/60" />
          </div>
        )}

        {/* Twilio — one rail entry for the whole phone admin; its 7 pages live in
            the TwilioSubNav column that appears beside the rail while the section
            is open (user sketch 2026-07-11). Hidden for non-admins (backend 403s). */}
        {props.isAdmin && (
          <button
            onClick={() =>
              (location.hash = `#admin/${localStorage.getItem("crm-twilio-last") || "numbers"}`)
            }
            aria-label="Twilio phone system"
            title={mini ? "Twilio" : undefined}
            className={`flex items-center rounded-full text-[13px] font-semibold transition-all ${
              mini ? "h-11 w-11 shrink-0 justify-center self-center" : "h-11 w-full gap-2.5 px-3.5 text-left"
            } ${
              props.adminPage
                ? "bg-gray-900 text-white shadow-[0_8px_18px_-6px_rgba(16,24,40,0.55)]"
                : "text-gray-600 hover:bg-white/80 hover:text-gray-900"
            }`}
          >
            <NavIcon
              icon={
                <>
                  <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />
                  <path d="M15 6.5a6 6 0 0 1 2.5 2.5M17.5 3.5a10 10 0 0 1 3 3" />
                </>
              }
            />
            {!mini && (
              <>
                <span className="truncate">Twilio</span>
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth={2}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  className="ml-auto h-3.5 w-3.5 shrink-0"
                >
                  <path d="m9 6 6 6-6 6" />
                </svg>
              </>
            )}
          </button>
        )}

        {manage.map((it) => row(it))}
      </nav>

      {props.onDemo && (
        <button
          onClick={props.onDemo}
          aria-label="Open the On-Call cockpit demo"
          title="A dummy multi-line call cockpit — safe to show the team (no real calls placed)"
          className={`flex items-center rounded-full border border-dashed border-gray-300 text-[13px] font-semibold text-gray-500 transition-all hover:border-gray-400 hover:bg-white/80 hover:text-gray-900 ${
            mini ? "h-11 w-11 shrink-0 justify-center self-center" : "h-11 w-full gap-2.5 px-3.5 text-left"
          }`}
        >
          <NavIcon
            icon={
              <>
                <rect x="3" y="4" width="18" height="13" rx="2" />
                <path d="M8 21h8M12 17v4" />
                <circle cx="8" cy="10.5" r="1.2" /><circle cx="12" cy="10.5" r="1.2" /><circle cx="16" cy="10.5" r="1.2" />
              </>
            }
          />
          {!mini && (
            <>
              <span className="truncate">On-Call Demo</span>
              <span className="ml-auto rounded-full bg-gray-100 px-1.5 py-px text-[9px] font-bold uppercase tracking-wide text-gray-400">demo</span>
            </>
          )}
        </button>
      )}

    </aside>
  );
}

/* ============================ TWILIO SUB-NAV ============================ */
// The second-level column for the phone system: appears between the rail and the
// content while an #admin page is open, listing every Twilio page (user sketch
// 2026-07-11 — the rail keeps a single "Twilio" entry, the pages open beside it).
export function TwilioSubNav({ page }: { page: string }) {
  // Same icon-only pin as the main rail (user request 2026-07-13), remembered
  // separately — e.g. rail collapsed but the Twilio pages kept labeled.
  const [mini, setMini] = useState(() => localStorage.getItem("crm-twilio-min") === "1");
  const toggleMini = () =>
    setMini((m) => {
      localStorage.setItem("crm-twilio-min", m ? "0" : "1");
      return !m;
    });
  return (
    <aside
      className={`flex shrink-0 flex-col gap-1 border-l border-gray-300/40 py-5 transition-[width] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] ${
        mini ? "w-[64px] px-2" : "w-[196px] px-3"
      }`}
    >
      <div className={`flex items-center pb-1.5 ${mini ? "justify-center" : "gap-2 px-3"}`}>
        {!mini && (
          <>
            <span className="text-[10px] font-bold uppercase tracking-[0.14em] text-gray-400">Twilio</span>
            <span className="h-px flex-1 bg-gray-300/60" />
          </>
        )}
        <button
          onClick={toggleMini}
          aria-expanded={!mini}
          title={mini ? "Expand the Twilio menu" : "Collapse the Twilio menu to icons"}
          className="grid h-6 w-6 shrink-0 place-items-center rounded-full text-gray-400 transition-colors hover:bg-white/80 hover:text-gray-900"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={2}
            strokeLinecap="round"
            strokeLinejoin="round"
            className={`h-3 w-3 transition-transform duration-300 ${mini ? "rotate-180" : ""}`}
          >
            <path d="m11 7-5 5 5 5M18 7l-5 5 5 5" />
          </svg>
        </button>
      </div>
      {TWILIO_PAGES.map((p) => (
        <button
          key={p.page}
          onClick={() => (location.hash = `#admin/${p.page}`)}
          aria-label={p.label}
          title={mini ? p.label : undefined}
          className={`flex items-center rounded-full text-[12.5px] font-semibold transition-all ${
            mini ? "h-10 w-10 shrink-0 justify-center self-center" : "h-10 w-full gap-2.5 px-3 text-left"
          } ${
            page === p.page
              ? "bg-gray-900 text-white shadow-[0_8px_18px_-6px_rgba(16,24,40,0.55)]"
              : "text-gray-600 hover:bg-white/80 hover:text-gray-900"
          }`}
        >
          <NavIcon icon={p.icon} small />
          {!mini && <span className="truncate">{p.label}</span>}
        </button>
      ))}
    </aside>
  );
}

/** "Call from" picker — choose which owned Twilio number outbound calls show as
 *  caller ID. Reads the account's numbers from the dialer store (loaded once); hidden
 *  when Twilio isn't configured. The pick is per-browser and applies to every call. */
export function CallerIdPicker({ className = "" }: { className?: string }) {
  const { callerIds, callerId } = useDialer();
  useEffect(() => {
    loadCallerIds();
  }, []);
  const nums = Object.keys(callerIds);
  if (nums.length === 0) return null;
  return (
    <label className={`flex items-center gap-2 ${className}`}>
      <span className="shrink-0 text-[10px] font-medium uppercase tracking-wide text-gray-400">Call from</span>
      <select
        value={callerId ?? ""}
        onChange={(e) => setCallerId(e.target.value)}
        title="The number your outbound calls will show as caller ID"
        className="ml-auto max-w-[210px] truncate rounded-md border border-gray-200 bg-white px-2 py-1 font-mono text-[11px] text-gray-800 focus:border-blue-400 focus:outline-none"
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

/* ============================ FOOTER ============================ */
export function FooterBar({ source, count }: { source: "live" | "demo"; count: number }) {
  return (
    <footer className="flex h-9 shrink-0 items-center justify-between border-t border-gray-200 bg-white px-6 text-[11px] text-gray-400">
      <div className="flex items-center gap-3 font-mono">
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
/** Browser recordings are webm/opus, which Twilio <Play> can't decode — and the
 *  Power Dialer drops voicemail SERVER-side. Decode + resample to 8 kHz mono and
 *  pack a 16-bit PCM WAV so every clip works in both drop paths. */
export async function toTelephonyWav(blob: Blob): Promise<Blob> {
  const probe = new AudioContext();
  const decoded = await probe.decodeAudioData(await blob.arrayBuffer());
  probe.close();
  const rate = 8000;
  const off = new OfflineAudioContext(1, Math.ceil(decoded.duration * rate), rate);
  const src = off.createBufferSource();
  src.buffer = decoded;
  src.connect(off.destination);
  src.start();
  const pcm = (await off.startRendering()).getChannelData(0);
  const buf = new ArrayBuffer(44 + pcm.length * 2);
  const dv = new DataView(buf);
  const str = (o: number, s: string) => { for (let i = 0; i < s.length; i++) dv.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); dv.setUint32(4, 36 + pcm.length * 2, true); str(8, "WAVE");
  str(12, "fmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
  dv.setUint32(24, rate, true); dv.setUint32(28, rate * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
  str(36, "data"); dv.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) {
    const s = Math.max(-1, Math.min(1, pcm[i]));
    dv.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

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
      mr.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunksRef.current, { type: "audio/webm" });
        if (blob.size) {
          // store as WAV so the server-side (PD) voicemail drop can play it too
          const wav = await toTelephonyWav(blob).catch(() => blob);
          props.onUpload(name.trim() || `Voicemail ${new Date().toLocaleDateString()}`, wav);
        }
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
            onChange={async (e) => {
              const f = e.target.files?.[0];
              if (f) {
                // uploaded webm/ogg gets the same telephony-WAV treatment as recordings
                const blob = /webm|ogg|opus/.test(f.type) ? await toTelephonyWav(f).catch(() => f) : f;
                props.onUpload(name.trim() || f.name.replace(/\.[^.]+$/, ""), blob);
              }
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

