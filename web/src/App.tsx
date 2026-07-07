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
  postTemplateSms,
  postCallLog,
  prefetchLeadComms,
  logout,
  type Agent,
  type VmRecording,
  type Bucket,
  type CrmNotification,
  type Lead,
  type Reminder,
  type StreamEvent,
  type Strategy,
  type AutoDialState,
  type User,
} from "./api";
import { useAuth, Login } from "./auth";
import { ManualDialer } from "./manualDialer";
import {
  Sidebar,
  TopNav,
  StatsRow,
  FilterBar,
  LeadList,
  LeadDetail,
  FooterBar,
  ResumeBar,
  RemindersPanel,
  DialQueueHud,
  AutoDialBar,
  AutoDialHud,
  TransferControl,
  VmDropButton,
  SmsDropModal,
  PassoffPopup,
} from "./components";
import { CommandPalette } from "./palette";
import { CoachStack, CoachToggle, useCoach, useCoachEnabled } from "./coach";
import { LiveCoachPanel } from "./coachPanel";
import { CoachPreview, PlaylistPreview } from "./coachPreview";
import { PlaylistView, type PlaylistRun } from "./playlist";
import { LeadsPage } from "./leadsPage";
import { TeamDashboard } from "./teamDashboard";
import { ChatRail } from "./chatRail";
import { PowerDialerBoard } from "./powerdialer";
import { Reports } from "./reports";
import { InboundView } from "./inbound";
import { InboxView } from "./inbox";
import { MonitorView } from "./monitor";
import { AdminApp } from "./admin";
import { fetchInboxUnread } from "./phoneApi";
import { StrategyManager } from "./strategy";
import {
  useDialer,
  dialForRunner,
  hangup as dialerHangup,
  armVoicemailDetection,
  setArmedVmClip,
  getLastCallOutcome,
  initDialer,
} from "./dialer";
import { IncomingCallBanner, IncomingCallPreview } from "./incomingCall";
import { BUCKETS, ASC_SORT_KEYS, sortLeads, type Disposition, type LeadSort, type SortKey } from "./lib";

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
        user={{ name: "Tony Reyes", email: "acquisitions@360homeoffers.com", is_manager: true } as User}
      />
    );
  }
  // DEV-ONLY: preview the live-call coach surfaces without a real Twilio call.
  if (import.meta.env.DEV && params.has("coachui")) {
    return <CoachPreview which={params.get("coachui") === "stack" ? "stack" : "panel"} />;
  }
  // DEV-ONLY: preview the incoming-call banner without a real inbound call.
  if (import.meta.env.DEV && params.has("ringui")) {
    return <IncomingCallPreview />;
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

const rand = (min: number, max: number) => min + Math.random() * Math.max(0, max - min);

// A sleep that resolves early when the auto-dialer is cancelled (within ~200ms).
function cancelableSleep(ms: number, ctl: { cancelled: boolean }) {
  return new Promise<void>((resolve) => {
    const start = Date.now();
    const tick = () => {
      if (ctl.cancelled || Date.now() - start >= ms) resolve();
      else setTimeout(tick, Math.min(200, ms));
    };
    tick();
  });
}

function AppInner({ user }: { user: User }) {
  const [passoff, setPassoff] = useState<StreamEvent | null>(null);
  const [notifs, setNotifs] = useState<CrmNotification[]>([]);
  const [notifUnread, setNotifUnread] = useState(0);
  // Team dashboard is the Desk's default face; the lead workspace is one
  // Call-Next (or one click) away and force-shown during a live call.
  const [deskView, setDeskView] = useState<"dashboard" | "workspace">("dashboard");
  const [chatEvent, setChatEvent] = useState<StreamEvent | null>(null);
  const [presenceEvent, setPresenceEvent] = useState<StreamEvent | null>(null);
  const handleStream = useCallback(
    (e: StreamEvent) => {
      // pass-off popup fires only for the agent the lead was assigned to
      if (e.event === "passoff" && e.assignee && nameMatches(e.assignee, user.name)) {
        setPassoff(e);
      }
      // team chat + presence ride the same stream (chat rail / dashboard wall)
      if (e.event === "chat") setChatEvent(e);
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
            ? `New task from ${p.from || "a manager"}: “${p.task_name}” (${p.lead_count} leads) — open the bell to start dialing`
            : `${p.by || "An agent"} completed “${p.task_name}”`,
        );
      }
    },
    [user.name],
  );
  const { agenda, live, source } = useAgenda(handleStream);
  const dialer = useDialer(); // in-browser Twilio Device (real call audio)
  const [agents, setAgents] = useState<Agent[]>([]); // call-transfer targets
  const [xferMsg, setXferMsg] = useState<string | null>(null);
  const [vmRecordings, setVmRecordings] = useState<VmRecording[]>([]); // voicemail-drop clips

  const [view, setView] = useState<Bucket | "all">("all");
  const [sort, setSort] = useState<LeadSort>({ key: "temp", dir: -1 }); // default: hottest first
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [worked, setWorked] = useState<Record<number, Disposition>>({});
  const [desk, setDesk] = useState("Available");
  const [deskSince, setDeskSince] = useState(() => Date.now());
  const [calling, setCalling] = useState(false);
  const [callSince, setCallSince] = useState(0);
  const [callHint, setCallHint] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [queue, setQueue] = useState<number[]>([]);
  const [queueIdx, setQueueIdx] = useState(0);
  const [smsOpen, setSmsOpen] = useState(false);
  const [coachOpen, setCoachOpen] = useState(false); // full-screen live coach panel
  const [coachOn, setCoachOn] = useCoachEnabled(); // rep's coach on/off switch (persisted)
  // --- auto-dial strategy engine ---
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [autoPickId, setAutoPickId] = useState<number | null>(null); // strategy chosen in the bar
  const [autoStrategy, setAutoStrategy] = useState<Strategy | null>(null); // strategy now running
  const [autoState, setAutoState] = useState<AutoDialState | null>(null); // live HUD state
  const leadsRef = useRef<Lead[]>([]); // latest leads, so the runner doesn't re-fire on agenda refresh
  // monotonic token: only the newest runner invocation is "current". Makes the runner
  // immune to StrictMode double-invokes / effect re-fires that would otherwise overlap dials.
  const runTokenRef = useRef(0);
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
  const [tab, setTab] = useState<"desk" | "dialer" | "leads" | "reports" | "inbound" | "inbox" | "monitor" | "strategy" | "playlist" | "powerdialer">(() => {
    const h = typeof location !== "undefined" ? location.hash : "";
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
  // The phone-system admin area lives at #admin/<page> — a separate shell.
  const [adminOpen, setAdminOpen] = useState(
    () => typeof location !== "undefined" && location.hash.startsWith("#admin"),
  );
  useEffect(() => {
    const onHash = () => setAdminOpen(location.hash.startsWith("#admin"));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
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
  leadsRef.current = leads; // keep the runner's lead lookup current without re-firing its effect
  const counts = agenda?.counts ?? { past_due: 0, today: 0, future: 0, none: 0 };
  const filtered = useMemo(
    () => (view === "all" ? leads : leads.filter((l) => l.bucket === view)),
    [leads, view],
  );
  // The on-screen order: the filtered view sorted by the active column. This is the
  // single source of truth the grid renders and that J/K nav + the dial queue follow.
  const visible = useMemo(() => sortLeads(filtered, sort), [filtered, sort]);

  useEffect(() => {
    if (visible.length === 0) return;
    if (selectedId === null || !leads.some((l) => l.podio_item_id === selectedId)) {
      setSelectedId(visible[0].podio_item_id);
    }
  }, [visible, leads, selectedId]);

  const selected = leads.find((l) => l.podio_item_id === selectedId) ?? null;

  // Warm comms for the next few leads in view so advancing the queue / arrow-keying
  // down opens them with no "Loading…" — the fetch is already done by the time you click.
  useEffect(() => {
    if (selectedId == null) return;
    const idx = visible.findIndex((l) => l.podio_item_id === selectedId);
    if (idx < 0) return;
    for (const l of visible.slice(idx + 1, idx + 4)) prefetchLeadComms(l.podio_item_id);
  }, [selectedId, visible]);

  // The smrtPhone extension dials by converting a tel: anchor on the page into its
  // own "Call | Send Text" widget. We keep that anchor OFF-SCREEN and recreate it
  // per selected lead, so the widget never clutters our UI and never stacks from
  // React re-renders (the visible Call button is a plain button the extension
  // ignores). onCallClick just clicks this hidden anchor to dial.
  const dialRef = useRef<HTMLAnchorElement | null>(null);
  const dialNumber = selected?.phones?.[0]?.replace(/[^\d+]/g, "") || null;
  useEffect(() => {
    dialRef.current?.remove();
    dialRef.current = null;
    if (!dialNumber) return;
    const a = document.createElement("a");
    a.setAttribute("data-call-anchor", "");
    a.href = `tel:${dialNumber}`;
    a.textContent = "Call"; // exactly "Call" → extension makes it a CALL control (not Send-Text)
    a.style.cssText = "position:fixed;left:-9999px;top:0;width:1px;height:1px;overflow:hidden;";
    document.body.appendChild(a);
    dialRef.current = a;
    return () => {
      a.remove();
      if (dialRef.current === a) dialRef.current = null;
    };
  }, [dialNumber]);

  const move = useCallback(
    (dir: number) => {
      if (visible.length === 0) return;
      const idx = visible.findIndex((l) => l.podio_item_id === selectedId);
      const next = Math.min(visible.length - 1, Math.max(0, (idx < 0 ? 0 : idx) + dir));
      setSelectedId(visible[next].podio_item_id);
    },
    [visible, selectedId],
  );

  // Single entry point for every call trigger (Call button, keyboard "c", Call
  // Next, palette). Dials by clicking the off-screen smrtPhone-converted anchor
  // (the extension placed its handler on it), then sets desk state, logs the
  // attempt, and re-checks compliance server-side.
  const onCallClick = useCallback(() => {
    setDeskView("workspace"); // Call Next always lands in the lead workspace
    if (!selected || calling) return;
    if (selected.compliance && !selected.compliance.callable) return; // compliance gate
    const phone = selected.phones?.[0];
    if (!phone) return;
    setCallSince(Date.now());
    setDesk("On-Call");
    setCallHint(phone.replace(/[^\d+]/g, ""));
    // dial through our in-browser Twilio Device — real WebRTC audio in this tab
    dialer
      .placeCall(phone, {
        podioItemId: selected.podio_item_id,
        name: selected.full_name || selected.title || undefined,
      })
      .catch((e) => {
      setCallHint(null);
      setDesk("Available");
      setDeskSince(Date.now());
      setNotice("Call failed: " + (e?.message || e));
    });
    // log the attempt + server-side compliance re-check (non-blocking)
    postCall(selected.podio_item_id, phone).catch(() => {});
  }, [selected, calling, dialer]);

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

  // The dialer auto-drops the ARMED clip when it hears a voicemail. Outside an auto-dial
  // run, arm the most-recent clip (so a manual call still auto-drops); the runner overrides
  // this per-call with the strategy's chosen clip during a run.
  useEffect(() => {
    if (!autoStrategy) setArmedVmClip(vmRecordings[0] ? vmAudioUrl(vmRecordings[0].id) : null);
  }, [vmRecordings, autoStrategy]);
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

  // --- multi-select + power-dial queue (the realistic "multi-line" on smrtPhone:
  //     sequential click-to-call with auto-advance, NOT server-bridged parallel lines)
  const pickedLeads = useMemo(() => leads.filter((l) => picked.has(l.podio_item_id)), [leads, picked]);
  const togglePick = useCallback((id: number) => {
    setPicked((s) => {
      const n = new Set(s);
      n.has(id) ? n.delete(id) : n.add(id);
      return n;
    });
  }, []);
  const clearPicked = useCallback(() => setPicked(new Set()), []);
  // Select-all over the current view: add every visible id, or clear them if all are already picked.
  const toggleAllInView = useCallback((ids: number[], checked: boolean) => {
    setPicked((prev) => {
      const n = new Set(prev);
      if (checked) ids.forEach((id) => n.delete(id));
      else ids.forEach((id) => n.add(id));
      return n;
    });
  }, []);
  // Column-header sort: flip direction if it's the active key, else apply that key's default direction.
  const onSort = useCallback((k: SortKey) => {
    setSort((s) =>
      s.key === k
        ? { key: k, dir: s.dir === 1 ? -1 : 1 }
        : { key: k, dir: ASC_SORT_KEYS.includes(k) ? 1 : -1 },
    );
  }, []);

  const advanceQueue = useCallback(() => {
    const next = queueIdx + 1;
    if (next >= queue.length) {
      setQueue([]);
      setQueueIdx(0);
      return;
    }
    setQueueIdx(next);
    setSelectedId(queue[next]);
  }, [queue, queueIdx]);
  const advanceRef = useRef(advanceQueue); // stable handle so the runner effect needn't depend on it
  advanceRef.current = advanceQueue;
  const startQueue = useCallback(() => {
    const ids = visible
      .filter((l) => picked.has(l.podio_item_id) && (l.compliance?.callable ?? true))
      .map((l) => l.podio_item_id);
    if (!ids.length) return;
    setQueue(ids);
    setQueueIdx(0);
    setSelectedId(ids[0]);
  }, [visible, picked]);
  // Hand the checked (callable) leads to the multi-line Power Dialer board and jump there.
  const sendToPowerDialer = useCallback(() => {
    const ls = visible.filter((l) => picked.has(l.podio_item_id) && (l.compliance?.callable ?? true));
    if (!ls.length) return;
    setDialerQueue(ls);
    setTab("powerdialer");
  }, [visible, picked]);
  const stopQueue = useCallback(() => {
    setQueue([]);
    setQueueIdx(0);
  }, []);

  // --- Auto-dial strategy runner ---------------------------------------------------
  // Reload strategies whenever the tab changes (so a strategy created on the Set
  // Strategy page is immediately pickable on the desk). Also runs on mount.
  useEffect(() => {
    fetchStrategies().then(setStrategies).catch(() => {});
  }, [tab]);

  // how many leads a "Start" would queue: the picked set, or the whole filtered view
  const autoReadyCount = useMemo(() => {
    const source = picked.size ? visible.filter((l) => picked.has(l.podio_item_id)) : visible;
    return source.filter((l) => l.compliance?.callable ?? true).length;
  }, [picked, visible]);

  // Runs ONE lead through the strategy: dial → poll → retry (random delay) → SMS
  // fallback → advance. On an answered call it stops and hands off to the agent; their
  // disposition advances the queue (dispose() → advanceQueue). Stable (reads refs).
  const runLead = useCallback(async (lead: Lead, strat: Strategy, ctl: { cancelled: boolean }) => {
    // Yield once before doing anything: a StrictMode double-invoke (or rapid re-fire)
    // cancels the stale run on the next tick, so it bails here BEFORE placing any call.
    await Promise.resolve();
    if (ctl.cancelled) return;
    const name = lead.full_name || lead.title || `Lead ${lead.podio_item_id}`;
    const phone = lead.phones?.[0];
    const max = strat.max_attempts;
    const setP = (phase: AutoDialState["phase"], attempt: number, note?: string) =>
      setAutoState({ leadId: lead.podio_item_id, name, phase, attempt, maxAttempts: max, note });
    if (!phone) {
      setP("done", 0, "no phone on file");
      await cancelableSleep(1400, ctl);
      if (!ctl.cancelled) advanceRef.current();
      return;
    }
    // 1) text-before-call: send the template, wait, then dial
    if (strat.sms_before_call && strat.sms_template_id) {
      setP("texting", 0, "texting before the call");
      const sms = await postTemplateSms(lead.podio_item_id, strat.sms_template_id);
      if (ctl.cancelled) return;
      if (sms.blocked) setP("blocked", 0, "text blocked: " + (sms.reasons || []).join(", "));
      const wait = Math.max(0, strat.sms_before_delay_sec || 0);
      if (wait > 0) {
        setP("retrying", 0, `texted — calling in ${wait}s`);
        await cancelableSleep(wait * 1000, ctl);
        if (ctl.cancelled) return;
      }
    }
    // arm this strategy's voicemail clip — the dialer auto-drops it when it hears a VM
    setArmedVmClip(strat.vm_recording_id ? vmAudioUrl(strat.vm_recording_id) : null);
    let answered = false;
    let vmDropped = false;
    for (let attempt = 1; attempt <= max && !ctl.cancelled; attempt++) {
      if (ctl.cancelled) return;
      setP("dialing", attempt);
      setDesk("On-Call");
      let handle: { getSid: () => string | undefined; ended: Promise<void> };
      console.log(`[runner] dial #${attempt}/${max} → ${phone} (${name})`);
      try {
        // dial through the in-browser Twilio Device — you're on the call, hearing it ring
        handle = await dialForRunner(phone, { podioItemId: lead.podio_item_id, name });
      } catch (e) {
        const msg = String((e as Error)?.message || e);
        if (msg.startsWith("blocked")) {
          setP("blocked", attempt, msg);
          break; // can't legally call — fall through to the SMS step
        }
        setP("retrying", attempt, "dial failed: " + msg.slice(0, 60));
        if (attempt < max) await cancelableSleep(rand(strat.delay_min_sec, strat.delay_max_sec) * 1000, ctl);
        continue;
      }
      if (ctl.cancelled) {
        dialerHangup();
        return;
      }
      setP("ringing", attempt, phone.replace(/[^\d+]/g, ""));
      // wait for the call to end (you talked, or it rang out) — or a Stop/Skip
      await Promise.race([handle.ended, cancelableSleep(15 * 60000, ctl)]);
      if (ctl.cancelled) {
        dialerHangup();
        return;
      }
      // the call ended → classify the outcome from what AssemblyAI heard. Fully hands-off,
      // no disposition card: voicemail / human-answered / no-answer.
      setDesk("Available");
      setDeskSince(Date.now());
      const outcome = getLastCallOutcome(); // "voicemail" | "human" | "noanswer"
      const sid = handle.getSid();
      console.log(`[runner] outcome for ${name}: ${outcome}`);
      // auto-log the disposition to smrtPhone (→ Podio) so there's still a record
      if (sid) {
        const st = outcome === "human" ? { id: 2, text: "Answered" } : { id: 1, text: "Busy / No Answer" };
        postCallLog(sid, { status_id: st.id, status_text: st.text }).catch(() => {});
      }
      if (outcome === "voicemail") {
        vmDropped = true;
        setP("done", attempt, "voicemail dropped ✓");
        break;
      }
      if (outcome === "human") {
        answered = true;
        setP("done", attempt, "answered ✓");
        break;
      }
      // no answer → redial after the random delay
      if (attempt < max) {
        const d = rand(strat.delay_min_sec, strat.delay_max_sec);
        setP("retrying", attempt, `no answer — redialing in ${d.toFixed(1)}s`);
        await cancelableSleep(d * 1000, ctl);
      }
    }
    if (ctl.cancelled) return;
    if (vmDropped) {
      // left a voicemail — final state already shown ("voicemail dropped ✓")
    } else if (answered) {
      setP("done", max, "answered ✓");
    } else if (strat.sms_enabled && strat.sms_template_id) {
      setP("texting", max, "sending the fallback text");
      const sms = await postTemplateSms(lead.podio_item_id, strat.sms_template_id);
      if (ctl.cancelled) return;
      setP(
        sms.ok ? "done" : "blocked",
        max,
        sms.ok
          ? "texted — no answer"
          : sms.blocked
          ? "text blocked: " + (sms.reasons || []).join(", ")
          : sms.error || "text failed",
      );
    } else {
      setP("done", max, "no answer");
    }
    console.log(`[runner] lead ${name} finished (answered=${answered}) → advancing`);
    await cancelableSleep(1600, ctl);
    if (!ctl.cancelled) advanceRef.current();
  }, []);

  const startAutoQueue = useCallback(() => {
    const strat = strategies.find((s) => s.id === autoPickId);
    if (!strat) return;
    const source = picked.size ? visible.filter((l) => picked.has(l.podio_item_id)) : visible;
    const ids = source.filter((l) => l.compliance?.callable ?? true).map((l) => l.podio_item_id);
    if (!ids.length) return;
    setQueue(ids);
    setQueueIdx(0);
    setSelectedId(ids[0]);
    setAutoStrategy(strat); // flips the desk into auto mode → the runner effect fires
  }, [strategies, autoPickId, picked, visible]);

  const stopAuto = useCallback(() => {
    runTokenRef.current += 1; // invalidate any in-flight runner loop
    dialerHangup(); // drop a live call if one is up
    setAutoStrategy(null);
    setAutoState(null);
    setQueue([]);
    setQueueIdx(0);
    setCalling(false);
    setDesk("Available");
    setDeskSince(Date.now());
  }, []);

  // The runner effect: fires once per queued lead (keyed on queueIdx). Cleanup cancels
  // the in-flight lead when we advance/stop. NOT keyed on `leads` (uses leadsRef) so an
  // agenda refresh mid-call never restarts the dial.
  useEffect(() => {
    if (!autoStrategy || queue.length === 0) return;
    const lead = leadsRef.current.find((l) => l.podio_item_id === queue[queueIdx]);
    if (!lead) return;
    const myToken = (runTokenRef.current += 1);
    // cancelled === true the moment ANY newer run starts (or stopAuto bumps the token),
    // so an overlapping/stale loop can never place a call
    const ctl = {
      get cancelled() {
        return runTokenRef.current !== myToken;
      },
    };
    runLead(lead, autoStrategy, ctl);
    return () => {
      runTokenRef.current += 1; // invalidate this run on cleanup (advance/stop/re-fire)
    };
  }, [autoStrategy, queue, queueIdx, runLead]);

  // Queue drained while auto mode is on → finished. Clear and notify.
  useEffect(() => {
    if (autoStrategy && queue.length === 0) {
      setAutoState(null);
      setNotice(`Auto-dial "${autoStrategy.name}" finished`);
      setAutoStrategy(null);
    }
  }, [autoStrategy, queue.length]);

  const dispose = useCallback(
    (d: Disposition) => {
      if (!selected) return;
      const id = selected.podio_item_id;
      setWorked((w) => ({ ...w, [id]: d }));
      if (calling) endCall();
      // persist: crm.dispositions always; Podio comment when the user token exists
      postDisposition(id, { disposition: d })
        .then((res) => {
          refreshReminders(); // working a lead clears its reminder
          if (res?.auto_text?.sent) setNotice(`Auto-texted ${res.auto_text.phone} — no-answer follow-up sent`);
        })
        .catch(() => {});
      if (queue.length > 0) {
        advanceQueue(); // in a power-dial queue, disposing advances to the next queued lead
        return;
      }
      const idx = visible.findIndex((l) => l.podio_item_id === id);
      const after = visible.slice(idx + 1).find((l) => !worked[l.podio_item_id]);
      setSelectedId(after ? after.podio_item_id : visible[Math.min(idx + 1, visible.length - 1)]?.podio_item_id ?? id);
    },
    [selected, visible, worked, calling, endCall, refreshReminders, queue, advanceQueue],
  );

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
  // The Playlist queue: the picked leads, or the whole current view when nothing is picked.
  const playlistLeads = useMemo(
    () => (picked.size ? visible.filter((l) => picked.has(l.podio_item_id)) : visible),
    [picked, visible],
  );
  // A queue handed over from the Leads Database ("Send to Power Dialer") — takes
  // precedence over the desk view until cleared by leaving the dialer tab.
  const [dialerQueue, setDialerQueue] = useState<Lead[] | null>(null);
  // Strategy riding along with an assigned task (pre-seeds the PD board config).
  const [taskStrategy, setTaskStrategy] = useState<Strategy | null>(null);
  useEffect(() => {
    if (tab !== "powerdialer" && dialerQueue) {
      setDialerQueue(null);
      setTaskStrategy(null);
    }
  }, [tab, dialerQueue]);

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

  // Assigned-task notification clicked → load its leads + strategy into the PD board.
  const openTask = useCallback(async (taskId: number) => {
    const t = await fetchTask(taskId);
    if (!t?.leads?.length) {
      setNotice("Couldn’t load that task — its leads may have been closed");
      return;
    }
    setDialerQueue(t.leads);
    setTaskStrategy(t.strategy ?? null);
    setRemOpen(false);
    setTab("powerdialer");
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((o) => !o);
        return;
      }
      if (paletteOpen) return;
      if (e.key === "j" || e.key === "ArrowDown") { e.preventDefault(); move(1); }
      else if (e.key === "k" || e.key === "ArrowUp") { e.preventDefault(); move(-1); }
      else if (e.key.toLowerCase() === "c") onCallClick();
      else if (e.key.toLowerCase() === "a") setView("all");
      else if (["1", "2", "3", "4"].includes(e.key))
        setView((["past_due", "today", "future", "none"] as Bucket[])[+e.key - 1]);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [move, onCallClick, paletteOpen]);

  const openLead = useCallback((id: number) => {
    setTab("desk");
    setDeskView("workspace");
    setView("all");
    setSelectedId(id);
  }, []);

  const viewLabel = view === "all" ? "All Leads" : BUCKETS.find((b) => b.key === view)?.label ?? "Leads";
  const clock = new Date(now).toLocaleTimeString("en-US", { hour12: false });
  const dm = deskMeta(desk);
  // Seconds into the current live call — drives the NEPQ coach card timeline.
  const callSecs = calling ? Math.max(0, Math.floor((now - callSince) / 1000)) : 0;
  // Ground the coach in whoever the call is actually TO — the Manual Dialer can call
  // someone other than the selected Desk lead, or a raw number with no lead at all.
  const callTarget = dialer.callTarget;
  const coachLead = useMemo<Lead | null>(() => {
    if (!calling || !callTarget || callTarget.pd) return selected;
    if (callTarget.podioItemId)
      return (
        leads.find((l) => l.podio_item_id === callTarget.podioItemId) ??
        { podio_item_id: callTarget.podioItemId, full_name: callTarget.name, bucket: "none" }
      );
    return callTarget.name ? { podio_item_id: 0, full_name: callTarget.name, bucket: "none" } : null;
  }, [calling, callTarget, leads, selected]);
  // During a Playlist run the run page hosts its own live coach, and during a Power
  // Dialer session the PD board does — keep the Desk coach (and its CoachStack overlay)
  // dormant then, otherwise both mount, opening two transcription streams and showing
  // the same guidance twice.
  const coachCards = useCoach({
    active: calling && !playlistRun?.active && !callTarget?.pd && coachOn,
    lead: coachLead,
    callSecs,
  });

  // The /admin shell replaces the whole desk while open (its own nav + pages).
  if (adminOpen) {
    if (!user.is_admin) {
      return (
        <div className="grid h-full place-items-center bg-gray-50">
          <div className="rounded-2xl border border-gray-200 bg-white p-8 text-center shadow-sm">
            <div className="mb-2 text-2xl">🔒</div>
            <p className="text-sm font-bold text-gray-900">Phone administration is restricted</p>
            <p className="mt-1 text-xs text-gray-400">Ask a phone admin to add you to CRM_ADMIN_EMAILS.</p>
            <button
              onClick={() => (location.hash = "#desk")}
              className="mt-4 rounded-lg bg-gray-900 px-4 py-2 text-xs font-semibold text-white hover:bg-gray-800"
            >
              Back to the Desk
            </button>
          </div>
        </div>
      );
    }
    return (
      <>
        <AdminApp user={user} onExit={() => (location.hash = "#desk")} />
        {/* Inbound calls still reach an admin working in #admin; answering bounces
            back to the Desk, where the in-call controls + live coach live. */}
        <IncomingCallBanner onAnswered={() => (location.hash = "#desk")} />
      </>
    );
  }

  return (
    <div className="flex h-full bg-canvas">
      <Sidebar
        tab={tab}
        onTab={(t) => (t === "dialer" ? setDialerOpen(true) : setTab(t))}
        runActive={!!playlistRun?.active}
        inboxUnread={inboxUnread}
        isAdmin={!!user.is_admin}
        onAdmin={() => (location.hash = "#admin/numbers")}
      />
      <ChatRail user={user} chatEvent={chatEvent} />
      <div className="relative flex min-w-0 flex-1 flex-col">
      <TopNav
        agent={{ label: desk, dot: dm.dot, ring: dm.ring, timer: mmss(now - deskSince) }}
        live={live}
        clock={clock}
        onCallNext={onCallClick}
        tab={tab}
        onTab={setTab}
        user={{ name: user.name, avatar: user.avatar, isManager: user.is_manager }}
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
      {/* ALWAYS-ON kill bar: whenever any call is live (or the auto-dialer is running)
          this floats above every view, so the agent can end the call in ANY state —
          including mid-VM-drop — and stop the runner. No orphan dialing, ever. */}
      {(dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall" || autoStrategy) && (
        <div className="fixed bottom-5 left-1/2 z-[9999] flex -translate-x-1/2 items-center gap-3 rounded-full bg-gray-900/95 px-5 py-2.5 text-sm text-white shadow-2xl ring-1 ring-white/10">
          <span className="flex items-center gap-2">
            <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-red-500" />
            {dialer.status === "oncall"
              ? "On call"
              : dialer.status === "ringing"
              ? "Ringing"
              : dialer.status === "connecting"
              ? "Connecting"
              : "Auto-dialer active"}
            {dialer.active ? ` · ${dialer.active}` : ""}
            {dialer.voicemailDetected ? " · dropping voicemail…" : ""}
          </span>
          {dialer.status !== "ready" && dialer.status !== "offline" && (
            <button
              className="rounded-full bg-red-600 px-4 py-1 font-semibold hover:bg-red-500"
              onClick={() => dialerHangup()}
            >
              End call
            </button>
          )}
          {autoStrategy && (
            <button
              className="rounded-full bg-amber-400 px-4 py-1 font-semibold text-gray-900 hover:bg-amber-300"
              onClick={stopAuto}
            >
              Stop dialer
            </button>
          )}
        </div>
      )}
      {tab === "leads" ? (
        <LeadsPage
          onOpenLead={openLead}
          onSendToDialer={(ls) => {
            setDialerQueue(ls);
            setTab("powerdialer");
          }}
        />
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
          {/* board playlist = Leads-Database handoff, else desk picks, else the whole view */}
          <PowerDialerBoard leads={dialerQueue ?? playlistLeads} strategy={taskStrategy} />
        </div>
      ) : tab === "strategy" ? (
        <StrategyManager />
      ) : tab === "playlist" ? null : deskView === "dashboard" && !calling ? (
        <TeamDashboard
          user={user}
          desk={desk}
          onDesk={(s) => {
            postDeskStatus(s, desk); // manual punch — Slack mirror stays loud
            setDesk(s);
            setDeskSince(Date.now());
          }}
          presenceEvent={presenceEvent}
          onOpenWorkspace={() => setDeskView("workspace")}
        />
      ) : (
        <div className="min-h-0 flex-1">
          <div className="mx-auto flex h-full w-full max-w-[1440px] flex-col gap-4 px-6 py-5">
            {playlistRun?.active && <ResumeBar run={playlistRun} onResume={() => setTab("playlist")} />}
            <button
              onClick={() => setDeskView("dashboard")}
              className="-mb-2 inline-flex items-center gap-1.5 self-start rounded-full px-3 py-1 text-[11.5px] font-semibold text-gray-500 transition-colors hover:bg-white/70 hover:text-gray-900"
            >
              ← Team dashboard
            </button>
            <StatsRow total={leads.length} counts={counts} worked={Object.keys(worked).length} />
            <FilterBar
              view={view}
              onView={setView}
              counts={counts}
              total={leads.length}
              desk={desk}
              onDesk={(s) => {
                postDeskStatus(s, desk); // mirror the clock-out to Slack (best-effort)
                setDesk(s);
                setDeskSince(Date.now());
              }}
            />
            <AutoDialBar
              strategies={strategies}
              selectedId={autoPickId}
              onSelect={setAutoPickId}
              readyCount={autoReadyCount}
              running={!!autoStrategy}
              onStart={startAutoQueue}
              onStop={stopAuto}
              onManage={() => setTab("strategy")}
            />
            <div className="flex min-h-0 flex-1 gap-5">
              <LeadList
                leads={visible}
                viewLabel={viewLabel}
                selectedId={selectedId}
                worked={worked}
                onSelect={setSelectedId}
                picked={picked}
                onToggle={togglePick}
                onToggleAllInView={toggleAllInView}
                onClearPicked={clearPicked}
                onDialQueue={startQueue}
                onPowerDialer={sendToPowerDialer}
                onSmsDrop={() => setSmsOpen(true)}
                sort={sort}
                onSort={onSort}
              />
              <LeadDetail
                lead={selected}
                dispo={selected ? worked[selected.podio_item_id] : undefined}
                calling={calling}
                callTimer={calling ? mmss(now - callSince) : "00:00"}
                onCall={onCallClick}
                onHangup={endCall}
                onDispose={dispose}
              />
            </div>
          </div>
        </div>
      )}
      {/* Playlist stays mounted across tabs so a live run keeps progressing and
          Resume → returns mid-run (the prototype used localStorage for this). */}
      <div className={tab === "playlist" ? "flex min-h-0 flex-1 flex-col" : "hidden"}>
        <PlaylistView
          strategies={strategies}
          pickStrategyId={autoPickId}
          onPickStrategy={setAutoPickId}
          leads={playlistLeads}
          worked={worked}
          onDispose={disposeLead}
          onBackToDesk={() => setTab("desk")}
          onRunChange={setPlaylistRun}
          onOpenFullCoach={() => setCoachOpen(true)}
        />
      </div>
      {tab !== "playlist" && tab !== "leads" && <FooterBar source={source} count={filtered.length} />}
      <CommandPalette open={paletteOpen} setOpen={setPaletteOpen} leads={leads} onSelect={setSelectedId} onCall={onCallClick} onView={setView} />
      {autoStrategy ? (
        <AutoDialHud
          state={autoState}
          strategyName={autoStrategy.name}
          pos={queueIdx + 1}
          total={queue.length}
          onSkip={advanceQueue}
          onStop={stopAuto}
        />
      ) : (
        queue.length > 0 && (
          <DialQueueHud pos={queueIdx + 1} total={queue.length} onSkip={advanceQueue} onStop={stopQueue} />
        )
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
      {calling && !playlistRun?.active && !callTarget?.pd && !dialerOpen && (
        <CoachStack cards={coachCards} onOpenFullCoach={() => setCoachOpen(true)} />
      )}
      {coachOpen && (
        <LiveCoachPanel cards={coachCards} lead={coachLead} callSecs={callSecs} live={calling && coachOn} onClose={() => setCoachOpen(false)} />
      )}
      {smsOpen && <SmsDropModal leads={pickedLeads} onClose={() => setSmsOpen(false)} />}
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
