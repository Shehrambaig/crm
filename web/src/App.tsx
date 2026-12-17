import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  useAgenda,
  postCall,
  postDisposition,
  postDeskStatus,
  fetchReminders,
  fetchStrategies,
  fetchAgents,
  fetchNotifications,
  fetchTask,
  markNotificationsRead,
  fetchVmRecordings,
  vmAudioUrl,
  logout,
  twilioPdActive,
  twilioPdStop,
  type Agent,
  type VmRecording,
  type CrmNotification,
  type Lead,
  type Reminder,
  type StreamEvent,
  type Strategy,
  type User,
} from "./api";
import { useAuth, Login } from "./auth";
import { ManualDialer } from "./manualDialer";
import {
  Sidebar,
  TopNav,
  TwilioSubNav,
  FooterBar,
  RemindersPanel,
  TransferControl,
  VmDropButton,
  PassoffPopup,
} from "./components";
import { CommandPalette } from "./palette";
import { LeadWorkspace } from "./leadWorkspace";
import { OnCallWorkspace, OnCallPreview } from "./onCallWorkspace";
import { CoachStack, CoachToggle, useCoach, useCoachEnabled } from "./coach";
import { LiveCoachPanel } from "./coachPanel";
import { CoachPreview, PlaylistPreview } from "./coachPreview";
import { PlaylistView, type PlaylistRun } from "./playlist";
import { LeadsPage } from "./leadsPage";
import { ManageAgendasPage } from "./manageAgendas";
import { TeamDashboard } from "./teamDashboard";
import { ChatRail } from "./chatRail";
import { PowerDialerBoard } from "./powerdialer";
import { Reports } from "./reports";
import { InboundView } from "./inbound";
import { InboxView } from "./inbox";
import { MonitorView } from "./monitor";
import { AdminApp, AdminEmbed, ADMIN_TITLES, adminPageFromHash, type AdminPage } from "./admin";
import { fetchInboxUnread } from "./phoneApi";
import { StrategyManager } from "./strategy";
import {
  useDialer,
  hangup as dialerHangup,
  armVoicemailDetection,
  setArmedVmClip,
  initDialer,
} from "./dialer";
import { IncomingCallBanner, IncomingCallPreview } from "./incomingCall";
import { HandoffPreview } from "./handoffControls";
import { sortLeads, type Disposition } from "./lib";

export default function App() {
  const { user, loading } = useAuth();
  const params =
    typeof location !== "undefined" ? new URLSearchParams(location.search) : new URLSearchParams();
  const authError = params.has("auth_error");
  // DEV-ONLY visual harness: `?devui` renders the desk with a stub user so the UI can be
  // iterated/screenshotted without a live Podio session. Hard-gated to dev builds —
  // import.meta.env.DEV compiles to `false` in any production build, so this can never ship.
  if (import.meta.env.DEV && (params.has("devui") || params.has("leadsui"))) {
    // `?leadsui` = devui landing on the Leads Database tab
    if (params.has("leadsui") && !location.hash) location.hash = "#leads";
    return (
      <AppInner
        user={{ name: "Tony Reyes", email: "acquisitions@360homeoffers.com", is_manager: true, is_admin: true } as User}
      />
    );
  }
  // DEV-ONLY: preview the live-call coach surfaces without a real Twilio call.
  if (import.meta.env.DEV && params.has("coachui")) {
    return <CoachPreview which={params.get("coachui") === "stack" ? "stack" : "panel"} />;
  }
  // DEV-ONLY: the full Lead Workspace for one lead (real backend data via the vite
  // proxy) — `?workspaceui=<podio_item_id>`; defaults to a known seller lead.
  if (import.meta.env.DEV && params.has("workspaceui")) {
    const wsId = Number(params.get("workspaceui")) || 3309405616;
    return (
      <div className="flex h-full flex-col bg-canvas">
        <div className="h-3" />
        <LeadWorkspace id={wsId} onBack={() => history.back()} />
      </div>
    );
  }
  // DEV-ONLY: the On-Call Workspace cockpit for one lead (real backend data via the
  // vite proxy) with mock concurrent lines — `?oncallui=<podio_item_id>`.
  if (import.meta.env.DEV && params.has("oncallui")) {
    return <OnCallPreview id={Number(params.get("oncallui")) || 3309405616} />;
  }
  // LIVE-BOX-SAFE On-Call cockpit DEMO — a dummy multi-line call page for showing the
  // team (works in production; every write no-ops via onCallDemo(), no real call/SMS).
  // Points at the 🧪 TEST LEAD by default; ?oncalldemo=<podio_item_id> features another.
  if (params.has("oncalldemo")) {
    return <OnCallPreview id={Number(params.get("oncalldemo")) || 3330086349} />;
  }
  // DEV-ONLY: preview the incoming-call banner without a real inbound call.
  if (import.meta.env.DEV && params.has("ringui")) {
    return <IncomingCallPreview />;
  }
  // DEV-ONLY: the pass-off (warm transfer) panel with seeded state.
  if (import.meta.env.DEV && params.has("passoffui")) {
    return <HandoffPreview />;
  }
  if (import.meta.env.DEV && params.has("playlistui")) {
    return <PlaylistPreview run={params.get("playlistui") === "run"} />;
  }
  // DEV-ONLY: the 4-line power-dialer board over stub leads (no live Podio/smrtPhone).
  if (import.meta.env.DEV && params.has("powerdialer")) {
    return (
      <div className="h-full overflow-auto bg-gray-50">
        <PowerDialerBoard devStub />
      </div>
    );
  }
  // DEV-ONLY: phone-system surfaces over canned data (phoneApi serves stubs when
  // these flags are present — see PHONE_STUB).
  if (import.meta.env.DEV && params.has("adminui")) {
    return (
      <AdminApp
        user={{ name: "Shehram Baig", email: "dev@360homeoffers.com" }}
        onExit={() => (location.hash = "#desk")}
      />
    );
  }
  if (import.meta.env.DEV && params.has("inboxui")) {
    return (
      <div className="flex h-full flex-col bg-gray-50">
        <InboxView onOpenLead={() => {}} />
      </div>
    );
  }
  if (import.meta.env.DEV && params.has("monitorui")) {
    return (
      <div className="flex h-full flex-col bg-gray-50">
        <MonitorView />
      </div>
    );
  }
  // DEV-ONLY: Manage Agendas over the localStorage stub (agenda/pattern/publish
  // flow is fully drivable offline; the strip on the Playlist page reads the same store).
  if (import.meta.env.DEV && params.has("agendasui")) {
    return (
      <div className="flex h-full flex-col bg-canvas pt-1">
        <ManageAgendasPage />
      </div>
    );
  }
  if (loading)
    return <div className="grid h-full place-items-center bg-gray-50 text-sm text-gray-400">Loading…</div>;
  if (!user) return <Login error={authError} />;
  return <AppInner user={user} />;
}

const pad = (n: number) => String(n).padStart(2, "0");
const mmss = (ms: number) => {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${pad(Math.floor(s / 60))}:${pad(s % 60)}`;
};
const nameMatches = (a: string, b: string) => {
  const norm = (s: string) => (s || "").trim().toLowerCase();
  return norm(a) === norm(b) || norm(a).split(" ")[0] === norm(b).split(" ")[0];
};
const deskMeta = (d: string) =>
  d === "On-Call"
    ? { dot: "bg-blue-500", ring: "border-blue-200 bg-blue-50" }
    : d === "Break"
    ? { dot: "bg-amber-500", ring: "border-amber-200 bg-amber-50" }
    : d === "Lunch"
    ? { dot: "bg-blue-500", ring: "border-blue-200 bg-blue-50" }
    : { dot: "bg-emerald-500", ring: "border-emerald-200 bg-emerald-50" };

function AppInner({ user }: { user: User }) {
  const [passoff, setPassoff] = useState<StreamEvent | null>(null);
  const [notifs, setNotifs] = useState<CrmNotification[]>([]);
  const [notifUnread, setNotifUnread] = useState(0);
  const [chatEvent, setChatEvent] = useState<StreamEvent | null>(null);
  const [slackEvent, setSlackEvent] = useState<StreamEvent | null>(null);
  const [presenceEvent, setPresenceEvent] = useState<StreamEvent | null>(null);
  const handleStream = useCallback(
    (e: StreamEvent) => {
      // pass-off popup fires only for the agent the lead was assigned to
      if (e.event === "passoff" && e.assignee && nameMatches(e.assignee, user.name)) {
        setPassoff(e);
      }
      // team chat + slack bridge + presence ride the same stream (chat rail / dashboard wall)
      if (e.event === "chat") setChatEvent(e);
      if (e.event === "slack") setSlackEvent(e);
      if (e.event === "presence") setPresenceEvent(e);
      // task/bell notifications land live for their recipient only
      if (e.event === "notification" && e.user && nameMatches(e.user, user.name) && e.notification) {
        const n = e.notification;
        const p = n.payload || {};
        setNotifs((ns) => [n, ...ns]);
        setNotifUnread((c) => c + 1);
        setNotice(
          n.kind === "chat_mention"
            ? `${p.from} tagged you in team chat: “${p.snippet}”`
            : n.kind === "task_assigned"
            ? `New playlist from ${p.from || "a manager"}: “${p.task_name}” (${p.lead_count} leads) — open the bell to start dialing`
            : `${p.by || "An agent"} completed “${p.task_name}”`,
        );
      }
    },
    [user.name],
  );
  const { agenda, source } = useAgenda(handleStream);
  const dialer = useDialer(); // in-browser Twilio Device (real call audio)
  const [agents, setAgents] = useState<Agent[]>([]); // call-transfer targets
  const [xferMsg, setXferMsg] = useState<string | null>(null);
  const [vmRecordings, setVmRecordings] = useState<VmRecording[]>([]); // voicemail-drop clips

  // Full-page Lead Workspace (the whole Podio item, editable). Set by openLead
  // from every screen-pop path — inbox, reminders, passoff, inbound answer.
  const [wsLead, setWsLead] = useState<number | null>(null);
  // Seller Leads keeps its own workspace in a POPUP over the grid — clicking a
  // row must never navigate away from the page (user request 2026-07-09).
  const [leadPopup, setLeadPopup] = useState<number | null>(null);
  // On-Call Workspace cockpit: takes over the desk while a lead call is live.
  // `true` = the operator clicked ← to step out mid-call; reset on the next dial.
  const [cockpitHidden, setCockpitHidden] = useState(false);
  const [worked, setWorked] = useState<Record<number, Disposition>>({});
  const [desk, setDesk] = useState("Available");
  const [deskSince, setDeskSince] = useState(() => Date.now());
  const [calling, setCalling] = useState(false);
  const [callSince, setCallSince] = useState(0);
  const [callHint, setCallHint] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [coachOpen, setCoachOpen] = useState(false); // full-screen live coach panel
  const [coachOn, setCoachOn] = useCoachEnabled(); // rep's coach on/off switch (persisted)
  // dialing strategies/patterns (feed the Playlist run's pattern picker)
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [autoPickId, setAutoPickId] = useState<number | null>(null); // pattern picked for a Playlist run
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const [remHasMore, setRemHasMore] = useState(false);
  const [remOpen, setRemOpen] = useState(
    typeof location !== "undefined" && new URLSearchParams(location.search).has("reminders"),
  );
  const refreshReminders = useCallback(() => {
    fetchReminders().then((d) => {
      setReminders(d.reminders);
      setRemHasMore(d.has_more);
    });
  }, []);
  useEffect(() => {
    refreshReminders();
  }, [refreshReminders]);
  useEffect(() => {
    fetchNotifications().then((d) => {
      setNotifs(d.notifications);
      setNotifUnread(d.unread);
    });
  }, []);
  const [tab, setTab] = useState<"desk" | "dialer" | "leads" | "agendas" | "reports" | "inbound" | "inbox" | "monitor" | "strategy" | "playlist" | "powerdialer">(() => {
    const h = typeof location !== "undefined" ? location.hash : "";
    const qs = typeof location !== "undefined" ? location.search : "";
    if (h === "#agendas" || /[?&]agendasui\b/.test(qs)) return "agendas";
    return h === "#leads"
      ? "leads"
      : h === "#reports"
      ? "reports"
      : h === "#inbound"
      ? "inbound"
      : h === "#inbox"
      ? "inbox"
      : h === "#monitor"
      ? "monitor"
      : h === "#strategy"
      ? "strategy"
      : h === "#playlist"
      ? "playlist"
      : h === "#powerdialer"
      ? "powerdialer"
      : "desk";
  });
  const [dialerOpen, setDialerOpen] = useState(false); // floating Manual Dialer popup
  // The phone-system admin pages live at #admin/<page> and render EMBEDDED in the
  // content area (rail + TopNav stay put — the old full-screen AdminApp takeover
  // read as "opens a new window"; user request 2026-07-11).
  const readAdminPage = (): AdminPage | null =>
    typeof location !== "undefined" && location.hash.startsWith("#admin")
      ? adminPageFromHash(location.hash)
      : null;
  const [adminPage, setAdminPage] = useState<AdminPage | null>(readAdminPage);
  useEffect(() => {
    const onHash = () => setAdminPage(readAdminPage());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    // the rail's single "Twilio" entry reopens the page the admin last worked in
    if (adminPage) localStorage.setItem("crm-twilio-last", adminPage);
  }, [adminPage]);
  // Inbox unread badge for the sidebar (cheap count; refreshed on a slow poll)
  const [inboxUnread, setInboxUnread] = useState(0);
  useEffect(() => {
    const load = () =>
      fetchInboxUnread()
        .then((d) => setInboxUnread((d.sms_threads || 0) + (d.voicemails || 0)))
        .catch(() => {});
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, []);
  const [playlistRun, setPlaylistRun] = useState<PlaylistRun | null>(null); // live Playlist progress
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  // auto-dismiss the call hint — but keep it up while a call is live
  useEffect(() => {
    if (!callHint) return;
    if (dialer.status !== "ready" && dialer.status !== "offline" && dialer.status !== "error") return;
    const t = setTimeout(() => setCallHint(null), 7000);
    return () => clearTimeout(t);
  }, [callHint, dialer.status]);

  // auto-dismiss the auto-text / general notice
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(t);
  }, [notice]);

  const leads = useMemo(() => agenda?.leads ?? [], [agenda]);

  // Call straight from the Seller Leads grid. The live-call auto-shift below
  // then brings up the On-Call Workspace as usual.
  const callFromGrid = useCallback(
    (lead: Lead) => {
      if (calling) return;
      if (lead.compliance && !lead.compliance.callable) return;
      const phone = lead.phones?.[0];
      if (!phone) return;
      setCallSince(Date.now());
      setDesk("On-Call");
      setCallHint(phone.replace(/[^\d+]/g, ""));
      dialer
        .placeCall(phone, {
          podioItemId: lead.podio_item_id,
          name: lead.full_name || lead.title || undefined,
          state: lead.market_state,
        })
        .catch((e) => {
          setCallHint(null);
          setDesk("Available");
          setDeskSince(Date.now());
          setNotice("Call failed: " + (e?.message || e));
        });
      postCall(lead.podio_item_id, phone).catch(() => {});
    },
    [calling, dialer],
  );

  const endCall = useCallback(() => {
    dialer.hangup();
    setDesk("Available");
    setDeskSince(Date.now());
  }, [dialer]);

  // reflect the Twilio call lifecycle into the existing call UI (timer, On-Call pill)
  useEffect(() => {
    const active =
      dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall";
    setCalling(active);
    if (active) setCallSince((s) => s || Date.now());
    else setXferMsg(null); // clear any transfer message once the call is over
  }, [dialer.status]);

  // Auto-shift into the On-Call Workspace the moment a lead call goes live —
  // whichever tab the operator is on, the cockpit becomes the working surface.
  // (PD conference legs are excluded: the Power Dialer board hosts its own cockpit.)
  useEffect(() => {
    if (
      (dialer.status === "connecting" || dialer.status === "oncall") &&
      dialer.callTarget?.podioItemId &&
      !dialer.callTarget.pd
    ) {
      setCockpitHidden(false);
      setTab("desk");
    }
  }, [dialer.status, dialer.callTarget]);

  // Register the Twilio Device at app start so INBOUND calls can reach this browser —
  // the server simul-rings agents' Devices, and only a registered Device gets the leg.
  // Quiet failure: on a box without Twilio configured the dialer just stays lazy.
  useEffect(() => {
    initDialer().catch(() => {});
  }, []);

  // Presence sync: mirror every desk-state change (incl. the automatic On-Call
  // flips around calls) onto the team dashboard wall. Silent — the Slack punch
  // message still fires only from the manual status buttons.
  useEffect(() => {
    postDeskStatus(desk, undefined, true).catch(() => {});
  }, [desk]);

  // load transfer targets (teammates with a smrtPhone number) once
  useEffect(() => {
    fetchAgents().then(setAgents).catch(() => {});
  }, []);

  // load voicemail-drop clips; refresh when returning to the desk (clips made on Set Strategy)
  useEffect(() => {
    if (tab === "desk") fetchVmRecordings().then(setVmRecordings).catch(() => {});
  }, [tab]);

  const handleDropVm = useCallback(
    (id: number) => {
      setNotice("Dropping voicemail…");
      dialer
        .dropVoicemail(vmAudioUrl(id))
        .then(() => {
          setNotice("Voicemail dropped");
          dialer.hangup(); // end the call → post-call card for disposition
        })
        .catch((e) => setNotice("VM drop failed: " + (e?.message || e)));
    },
    [dialer],
  );

  // arm live VM detection only when there are clips to drop (it costs per-minute STT)
  useEffect(() => {
    armVoicemailDetection(vmRecordings.length > 0);
  }, [vmRecordings.length]);

  // The dialer auto-drops the ARMED clip when it hears a voicemail — arm the
  // most-recent clip so a manual call still auto-drops.
  useEffect(() => {
    setArmedVmClip(vmRecordings[0] ? vmAudioUrl(vmRecordings[0].id) : null);
  }, [vmRecordings]);
  useEffect(() => {
    if (dialer.voicemailDetected) setNotice("Voicemail detected — dropping your message…");
  }, [dialer.voicemailDetected]);

  const handleTransfer = useCallback(
    (number: string, warm: boolean) => {
      setXferMsg("transferring…");
      dialer
        .transfer(number, { warm })
        .then((r) =>
          setXferMsg(
            r.ok
              ? warm
                ? "added — brief them, then hang up to complete"
                : "transferred ✓"
              : r.blocked
              ? "blocked: " + (r.reasons || []).join(", ")
              : "failed: " + (r.error || "see console"),
          ),
        )
        .catch((e) => setXferMsg("error: " + (e?.message || e)));
    },
    [dialer],
  );

  // Reload strategies whenever the tab changes (so a strategy created on the Set
  // Strategy page is immediately pickable in a Playlist run). Also runs on mount.
  useEffect(() => {
    fetchStrategies().then(setStrategies).catch(() => {});
  }, [tab]);

  // Disposition logging for a specific lead from the Playlist run (it manages its
  // own advance, so this just records + persists — no desk navigation side-effects).
  const disposeLead = useCallback(
    (id: number, d: Disposition) => {
      setWorked((w) => ({ ...w, [id]: d }));
      postDisposition(id, { disposition: d })
        .then((res) => {
          refreshReminders();
          if (res?.auto_text?.sent) setNotice(`Auto-texted ${res.auto_text.phone} — no-answer follow-up sent`);
        })
        .catch(() => {});
    },
    [refreshReminders],
  );
  // The Playlist queue when no assigned playlist is loaded: the whole agenda, hottest first.
  const playlistLeads = useMemo(() => sortLeads(leads, { key: "temp", dir: -1 }), [leads]);
  // A queue handed over from Seller Leads ("Send to Power Dialer") or a parallel
  // playlist run — takes precedence over the desk view until the dialer tab is left.
  const [dialerQueue, setDialerQueue] = useState<Lead[] | null>(null);
  // the dialing pattern driving a parallel handoff (lines + caller pool + VM/SMS)
  const [dialerStrategy, setDialerStrategy] = useState<Strategy | null>(null);
  useEffect(() => {
    if (tab !== "powerdialer" && dialerQueue) {
      setDialerQueue(null);
      setDialerStrategy(null);
    }
  }, [tab, dialerQueue]);
  // ALWAYS a way back to a live dialing session: poll the server for this agent's
  // PD session; while one exists and the user is on ANY other tab, a fixed banner
  // offers Return-to-cockpit (the board reattaches on mount via the same probe)
  // and End session. UI half of the runaway-session fix — the server half is the
  // dead-man switch in app/twilio_dialer.py.
  const [pdLive, setPdLive] = useState<{
    session_id: string;
    state?: string;
    queued?: number;
    completed?: number;
  } | null>(null);
  useEffect(() => {
    let gone = false;
    const probe = () =>
      twilioPdActive()
        .then((a) => {
          if (!gone) setPdLive(a.session_id ? { ...a, session_id: a.session_id } : null);
        })
        .catch(() => {});
    probe(); // keyed on tab: every tab switch re-probes instantly, then keeps polling
    const t = setInterval(probe, 5000);
    return () => {
      gone = true;
      clearInterval(t);
    };
  }, [tab]);
  const endPdSession = useCallback(() => {
    if (!pdLive) return;
    twilioPdStop(pdLive.session_id).catch(() => {});
    dialerHangup(); // drop the parked audio leg too
    setPdLive(null);
  }, [pdLive]);
  // The lead popup closes on Escape and doesn't follow tab switches (a call
  // placed from the grid shifts to the cockpit; coming back starts clean).
  useEffect(() => {
    if (leadPopup == null) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setLeadPopup(null);
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [leadPopup]);
  useEffect(() => {
    if (tab !== "leads" && leadPopup != null) setLeadPopup(null);
  }, [tab, leadPopup]);
  // Leads handed over from an assigned playlist (bell notification) — takes
  // precedence over the desk picks until the tab is left outside a live run.
  const [taskPlaylist, setTaskPlaylist] = useState<Lead[] | null>(null);
  // per-lead pattern map for that run (mixed-pattern playlists) — lives and dies with it
  const [taskLeadStrategies, setTaskLeadStrategies] = useState<Record<string, number> | null>(null);
  useEffect(() => {
    if (tab !== "playlist" && taskPlaylist && !playlistRun?.active) {
      setTaskPlaylist(null);
      setTaskLeadStrategies(null);
    }
  }, [tab, taskPlaylist, playlistRun]);

  // Bell panel: opening it marks everything read server-side (badge clears);
  // closing it drops the unread styling for the next open. The ref gates the
  // close branch to real open→close transitions, so unread state survives mount.
  const remWasOpen = useRef(false);
  useEffect(() => {
    if (remOpen) {
      remWasOpen.current = true;
      const ids = notifs.filter((n) => !n.read_at).map((n) => n.id);
      if (ids.length) {
        markNotificationsRead(ids);
        setNotifUnread(0);
      }
    } else if (remWasOpen.current) {
      remWasOpen.current = false;
      setNotifs((ns) =>
        ns.some((n) => !n.read_at) ? ns.map((n) => (n.read_at ? n : { ...n, read_at: new Date().toISOString() })) : ns,
      );
    }
  }, [remOpen, notifs]);

  // Assigned-playlist notification clicked → load its leads + strategy into the Playlist.
  const openTask = useCallback(async (taskId: number) => {
    const t = await fetchTask(taskId);
    if (!t?.leads?.length) {
      setNotice("Couldn’t load that playlist — its leads may have been closed");
      return;
    }
    setTaskPlaylist(t.leads);
    setTaskLeadStrategies(t.lead_strategies && Object.keys(t.lead_strategies).length ? t.lead_strategies : null);
    if (t.strategy) setAutoPickId(t.strategy.id);
    setRemOpen(false);
    setTab("playlist");
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const openLead = useCallback((id: number) => {
    setTab("desk");
    setWsLead(id); // full Lead Workspace takeover — the operator works the lead here
  }, []);

  // Command palette (⌘K) → open the picked lead on the Seller Leads tab with its
  // workspace popped open over the grid (no full-page takeover, no lost place).
  const openLeadFromSearch = useCallback((id: number) => {
    setTab("leads");
    setLeadPopup(id);
  }, []);

  const dm = deskMeta(desk);
  // Seconds into the current live call — drives the NEPQ coach card timeline.
  const callSecs = calling ? Math.max(0, Math.floor((now - callSince) / 1000)) : 0;
  // Ground the coach in whoever the call is actually TO — the Manual Dialer can call
  // someone other than the selected Desk lead, or a raw number with no lead at all.
  const callTarget = dialer.callTarget;
  const coachLead = useMemo<Lead | null>(() => {
    if (!calling || !callTarget || callTarget.pd) return null;
    if (callTarget.podioItemId)
      return (
        leads.find((l) => l.podio_item_id === callTarget.podioItemId) ??
        { podio_item_id: callTarget.podioItemId, full_name: callTarget.name, bucket: "none" }
      );
    return callTarget.name ? { podio_item_id: 0, full_name: callTarget.name, bucket: "none" } : null;
  }, [calling, callTarget, leads]);
  // During a Playlist run the run page hosts its own live coach, and during a Power
  // Dialer session the PD board does — keep the Desk coach (and its CoachStack overlay)
  // dormant then, otherwise both mount, opening two transcription streams and showing
  // the same guidance twice.
  const coachCards = useCoach({
    active: calling && !playlistRun?.active && !callTarget?.pd && coachOn,
    lead: coachLead,
    callSecs,
  });
  // The manual-call cockpit is on screen (the desk ternary reaches it): suppresses
  // the corner CoachStack, which would duplicate the cockpit's own coach rail.
  const cockpitOnScreen =
    tab === "desk" && calling && !!callTarget?.podioItemId && !callTarget?.pd && !cockpitHidden;

  // Leaving the embedded admin view: a rail/TopNav tab click must also clear the
  // #admin hash, or the content area would stay pinned to the admin page.
  const goTab = (t: typeof tab) => {
    if (t === "dialer") {
      setDialerOpen((o) => !o);
      return;
    }
    if (adminPage) location.hash = "#" + t;
    setTab(t);
  };

  return (
    <div className="flex h-full bg-canvas">
      <Sidebar
        tab={tab}
        onTab={goTab}
        adminPage={adminPage}
        runActive={!!playlistRun?.active}
        inboxUnread={inboxUnread}
        dialerOpen={dialerOpen}
        isAdmin={!!user.is_admin}
        onDemo={() => { location.search = "?oncalldemo"; }}
      />
      <ChatRail user={user} chatEvent={chatEvent} slackEvent={slackEvent} />
      {adminPage && user.is_admin && <TwilioSubNav page={adminPage} />}
      <div className="relative flex min-w-0 flex-1 flex-col">
      <TopNav
        agent={{ label: desk, dot: dm.dot, ring: dm.ring, timer: mmss(now - deskSince) }}
        coachOn={coachOn}
        onCoachToggle={setCoachOn}
        onOpenCoach={() => setCoachOpen(true)}
        tab={tab}
        onTab={goTab}
        titleOverride={adminPage ? ADMIN_TITLES[adminPage][0] : undefined}
        user={{ name: user.name, email: user.email, avatar: user.avatar, isManager: user.is_manager }}
        onLogout={() => logout().then(() => location.reload())}
        reminders={reminders.length}
        notifications={notifUnread}
        onReminders={() => setRemOpen((o) => !o)}
      />
      <RemindersPanel
        open={remOpen}
        reminders={reminders}
        hasMore={remHasMore}
        notifications={notifs}
        onOpenLead={(id) => {
          openLead(id);
          setRemOpen(false);
        }}
        onOpenTask={openTask}
        onClose={() => setRemOpen(false)}
      />
      {dialerOpen && (
        <ManualDialer
          onClose={() => setDialerOpen(false)}
          coachCards={coachCards}
          coachOn={coachOn}
          onCoachToggle={setCoachOn}
        />
      )}
      {/* ALWAYS-ON kill bar: whenever any call is live this floats above every view,
          so the agent can end the call in ANY state — including mid-VM-drop. */}
      {(dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall") && (
        <div className="fixed bottom-5 left-1/2 z-[9999] flex -translate-x-1/2 items-center gap-3 rounded-full bg-gray-900/95 px-5 py-2.5 text-sm text-white shadow-2xl ring-1 ring-white/10">
          <span className="flex items-center gap-2">
            <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-red-500" />
            {dialer.status === "oncall" ? "On call" : dialer.status === "ringing" ? "Ringing" : "Connecting"}
            {dialer.active ? ` · ${dialer.active}` : ""}
            {dialer.voicemailDetected ? " · dropping voicemail…" : ""}
          </span>
          <button
            className="rounded-full bg-red-600 px-4 py-1 font-semibold hover:bg-red-500"
            onClick={() => dialerHangup()}
          >
            End call
          </button>
        </div>
      )}
      {adminPage ? (
        user.is_admin ? (
          <AdminEmbed page={adminPage} />
        ) : (
          <div className="grid flex-1 place-items-center">
            <div className="rounded-2xl border border-gray-200 bg-white p-8 text-center shadow-sm">
              <div className="mb-2 text-2xl">🔒</div>
              <p className="text-sm font-bold text-gray-900">Phone administration is restricted</p>
              <p className="mt-1 text-xs text-gray-400">Ask a phone admin to add you to CRM_ADMIN_EMAILS.</p>
            </div>
          </div>
        )
      ) : tab === "leads" ? (
        <>
          <LeadsPage
            onOpenLead={setLeadPopup}
            onCall={callFromGrid}
            onSendToDialer={(ls) => {
              setDialerQueue(ls);
              setTab("powerdialer");
            }}
          />
          {/* row click → the full Lead Workspace as a popup OVER the grid; backdrop
              or ← closes it and the grid is exactly where the operator left it */}
          {leadPopup != null && (
            <div
              className="fixed inset-0 z-40 flex flex-col bg-gray-900/45 p-4 backdrop-blur-[2px]"
              onClick={() => setLeadPopup(null)}
            >
              <div
                className="mx-auto flex min-h-0 w-full max-w-[1360px] flex-1 flex-col rounded-[36px] bg-canvas pt-2.5 shadow-[0_40px_120px_-20px_rgba(0,0,0,0.5)]"
                onClick={(e) => e.stopPropagation()}
              >
                <LeadWorkspace
                  id={leadPopup}
                  dispo={worked[leadPopup]}
                  onWorked={disposeLead}
                  onBack={() => setLeadPopup(null)}
                />
              </div>
            </div>
          )}
        </>
      ) : tab === "agendas" ? (
        <ManageAgendasPage />
      ) : tab === "reports" ? (
        <Reports />
      ) : tab === "inbound" ? (
        <InboundView onOpenLead={openLead} />
      ) : tab === "inbox" ? (
        <InboxView onOpenLead={openLead} />
      ) : tab === "monitor" ? (
        <MonitorView />
      ) : tab === "powerdialer" ? (
        <div className="scroll min-h-0 flex-1 overflow-y-auto">
          {/* board playlist = Leads-Database / parallel-playlist handoff, else the agenda */}
          <PowerDialerBoard leads={dialerQueue ?? playlistLeads} strategy={dialerStrategy} agentName={user.name} />
        </div>
      ) : tab === "strategy" ? (
        <StrategyManager />
      ) : tab === "playlist" ? null : cockpitOnScreen && callTarget?.podioItemId ? (
        <OnCallWorkspace
          id={callTarget.podioItemId}
          lines={[
            {
              key: "manual",
              podioItemId: callTarget.podioItemId,
              name:
                callTarget.name ||
                leads.find((l) => l.podio_item_id === callTarget.podioItemId)?.full_name ||
                "",
              phone: dialer.active,
              state: dialer.voicemailDetected
                ? "vm" // AssemblyAI heard a machine — the armed clip is dropping
                : dialer.status === "oncall"
                ? "connected"
                : dialer.status === "ringing"
                ? "ringing"
                : "dialing",
              secs: callSecs,
            },
          ]}
          coachCards={coachCards}
          coachOn={coachOn}
          onCoachToggle={setCoachOn}
          onOpenFullCoach={() => setCoachOpen(true)}
          agentName={user.name}
          dispo={worked[callTarget.podioItemId]}
          onWorked={disposeLead}
          onBack={() => setCockpitHidden(true)}
        />
      ) : wsLead != null ? (
        <LeadWorkspace
          id={wsLead}
          dispo={worked[wsLead]}
          onWorked={disposeLead}
          onBack={() => setWsLead(null)}
        />
      ) : (
        <TeamDashboard
          user={user}
          desk={desk}
          onDesk={(s) => {
            postDeskStatus(s, desk); // manual punch — Slack mirror stays loud
            setDesk(s);
            setDeskSince(Date.now());
          }}
          presenceEvent={presenceEvent}
        />
      )}
      {/* Playlist stays mounted across tabs so a live run keeps progressing and
          Resume → returns mid-run (the prototype used localStorage for this). */}
      <div className={tab === "playlist" ? "flex min-h-0 flex-1 flex-col" : "hidden"}>
        <PlaylistView
          strategies={strategies}
          pickStrategyId={autoPickId}
          onPickStrategy={setAutoPickId}
          leadStrategies={taskPlaylist ? taskLeadStrategies ?? undefined : undefined}
          leads={taskPlaylist ?? playlistLeads}
          worked={worked}
          onDispose={disposeLead}
          onBackToDesk={() => setTab("desk")}
          onRunChange={setPlaylistRun}
          onOpenFullCoach={() => setCoachOpen(true)}
          onOpenAgenda={openTask}
          onParallelRun={(ls, strat) => {
            // parallel pattern → the multi-line Power Dialer hosts the run
            setDialerQueue(ls);
            setDialerStrategy(strat);
            setTab("powerdialer");
          }}
          meName={user.name}
        />
      </div>
      {tab !== "playlist" && tab !== "leads" && <FooterBar source={source} count={leads.length} />}
      <CommandPalette open={paletteOpen} setOpen={setPaletteOpen} leads={leads} onSelect={openLeadFromSearch} />
      {pdLive && tab !== "powerdialer" && (
        <div className="fixed bottom-6 left-1/2 z-[70] flex -translate-x-1/2 items-center gap-4 rounded-2xl border border-emerald-300 bg-white px-5 py-3 shadow-xl">
          <span className="relative flex h-2.5 w-2.5 shrink-0">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-75" />
            <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-emerald-500" />
          </span>
          <div className="text-xs leading-tight">
            <div className="font-bold text-gray-900">Live dialing session</div>
            <div className="text-gray-500">
              {pdLive.queued ?? 0} in queue · {pdLive.completed ?? 0} done
              {pdLive.state === "waiting_agent" ? " · paused — return to resume" : ""}
            </div>
          </div>
          <button
            onClick={() => setTab("powerdialer")}
            className="rounded-lg bg-emerald-600 px-3.5 py-1.5 text-[12px] font-bold text-white hover:bg-emerald-700"
          >
            Return to cockpit
          </button>
          <button
            onClick={endPdSession}
            className="rounded-lg border border-rose-200 bg-white px-3.5 py-1.5 text-[12px] font-bold text-rose-600 hover:bg-rose-50"
          >
            End session
          </button>
        </div>
      )}
      {callHint && (
        <div className="fixed bottom-24 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-xl border border-emerald-200 bg-white px-4 py-2.5 shadow-lg">
          <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-emerald-100 text-emerald-700">📞</span>
          <div className="text-xs leading-tight">
            <div className="font-semibold text-gray-900">
              {dialer.status === "initializing" ? (
                "Starting dialer… (allow mic access)"
              ) : dialer.status === "ringing" ? (
                <>Ringing <span className="font-mono tnum">{callHint}</span>…</>
              ) : dialer.status === "oncall" ? (
                <>On call with <span className="font-mono tnum">{callHint}</span></>
              ) : dialer.status === "error" ? (
                "Dialer error"
              ) : (
                <>Calling <span className="font-mono tnum">{callHint}</span>…</>
              )}
            </div>
            <div className="text-gray-500">
              {dialer.status === "error"
                ? dialer.error || "see console"
                : "In-browser call (Twilio) · this tab handles the audio"}
            </div>
          </div>
          {dialer.status === "oncall" && !playlistRun?.active && (
            <CoachToggle on={coachOn} onChange={setCoachOn} />
          )}
          {dialer.status === "oncall" && (
            <VmDropButton recordings={vmRecordings} onDrop={handleDropVm} />
          )}
          {dialer.status === "oncall" && (
            <TransferControl agents={agents} onTransfer={handleTransfer} result={xferMsg} />
          )}
          {(dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall") && (
            <button
              onClick={endCall}
              className="ml-1 rounded-md bg-rose-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-rose-700"
            >
              Hang up
            </button>
          )}
          <button
            onClick={() => setCallHint(null)}
            className="ml-1 text-gray-400 transition-colors hover:text-gray-700"
          >
            ✕
          </button>
        </div>
      )}
      {notice && (
        <div className="fixed bottom-40 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-xl border border-violet-200 bg-white px-4 py-2.5 shadow-lg">
          <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-violet-100 text-violet-700">📨</span>
          <div className="text-xs font-medium text-gray-800">{notice}</div>
          <button onClick={() => setNotice(null)} className="ml-1 text-gray-400 transition-colors hover:text-gray-700">
            ✕
          </button>
        </div>
      )}
      {/* Inbound call ringing this browser — answer/decline + lead screen-pop */}
      <IncomingCallBanner onAnswered={(lead) => lead && openLead(lead.podio_item_id)} />
      {/* dialerOpen: the Manual Dialer popup shows the live card itself (the corner
          stack would sit dimmed behind its backdrop, duplicated) */}
      {calling && !playlistRun?.active && !callTarget?.pd && !dialerOpen && !cockpitOnScreen && (
        <CoachStack cards={coachCards} onOpenFullCoach={() => setCoachOpen(true)} />
      )}
      {coachOpen && (
        <LiveCoachPanel cards={coachCards} lead={coachLead} callSecs={callSecs} live={calling && coachOn} onClose={() => setCoachOpen(false)} />
      )}
      {passoff && (
        <PassoffPopup
          passoff={passoff}
          onOpen={(id) => {
            openLead(id);
            setPassoff(null);
          }}
          onDismiss={() => setPassoff(null)}
        />
      )}
      </div>
    </div>
  );
}
