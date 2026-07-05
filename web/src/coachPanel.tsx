import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { Lead } from "./api";
import { displayName, firstPhone, place, tempMeta } from "./lib";
import { useTyped, type CoachCardData } from "./coach";

/* ============================================================================
 * Live Coach Panel — the dense, standalone full-screen coaching dashboard the
 * Desk and Playlist link out to ("Open full coach ↗"). Left rail = talk-ratio
 * + NEPQ-stage HUD and the active READ/SAY/WHY card; right = a searchable,
 * customizable browser over the lead's Podio fields.
 *
 * Rendered as a centered overlay. Reflects the passed `lead` where the field is
 * in our projection; the richer property/condition/offer fields are demo data
 * (the handoff ships sample values for these until the backend projects them).
 * ========================================================================== */

const Ic = ({ d, s = 16, sw = 1.9, fill = "none" }: { d: ReactNode; s?: number; sw?: number; fill?: string }) => (
  <svg width={s} height={s} viewBox="0 0 24 24" fill={fill} stroke={fill === "none" ? "currentColor" : "none"} strokeWidth={sw} strokeLinecap="round" strokeLinejoin="round" className="block shrink-0">
    {d}
  </svg>
);
const I = {
  mic: <path d="M12 2a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3zM19 10a7 7 0 0 1-14 0M12 17v4" />,
  micOff: (<><path d="M9 9v2a3 3 0 0 0 5.1 2.1M15 9.3V5a3 3 0 0 0-5.9-.7M19 10a7 7 0 0 1-1.8 4.7M5 10a7 7 0 0 0 7 7M12 17v4" /><path d="M3 3l18 18" /></>),
  transfer: <path d="M17 2l4 4-4 4M3 11v-1a4 4 0 0 1 4-4h14M7 22l-4-4 4-4M21 13v1a4 4 0 0 1-4 4H3" />,
  send: <path d="M3 11l18-8-8 18-2-8z" />,
  shield: <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />,
  heart: <path d="M19 14c1.5-1.5 3-3.3 3-5.5A4.5 4.5 0 0 0 12 6 4.5 4.5 0 0 0 2 8.5C2 10.7 3.5 12.5 5 14l7 7z" />,
  bolt: <path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" />,
  pin: <path d="M9 4v6L7 13v2h4v6l1 1 1-1v-6h4v-2l-2-3V4z" />,
  check: <path d="M5 13l4 4L19 7" />,
  clock: (<><circle cx="12" cy="12" r="9" /><path d="M12 7v5l2.5 2" /></>),
  help: (<><path d="M12 3a7 7 0 0 0-4 12.7V18h8v-2.3A7 7 0 0 0 12 3z" /><path d="M9 21h6" /></>),
  search: (<><circle cx="11" cy="11" r="7" /><path d="m21 21-4.3-4.3" /></>),
  sliders: <path d="M3 5h18l-7 8v6l-4-2v-4z" />,
  sort: <path d="M3 6h12M3 12h8M3 18h5M17 6v12M17 18l3-3M17 18l-3-3" />,
  star: <path d="M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z" />,
  eyeOff: (<><path d="M9.9 5.2A9 9 0 0 1 12 5c6.5 0 10 7 10 7a18 18 0 0 1-3 3.8M6 6.3A18 18 0 0 0 2 12s3.5 7 10 7a9 9 0 0 0 3.3-.6" /><path d="M3 3l18 18" /></>),
  x: <path d="M6 6l12 12M18 6 6 18" />,
  history: <path d="M3 12a9 9 0 1 0 3-6.7M3 5v4h4" />,
  phone: <path d="M11 5 6 9H2v6h4l5 4z" />,
};

const fmt = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

interface ScriptCard {
  at: number;
  trig: string;
  icon: ReactNode;
  stage: string;
  label: string;
  read: string;
  say: string;
  tone: string;
  why: string;
  ref: string;
}
const SCRIPT: ScriptCard[] = [
  { at: 3, trig: "motivation", icon: I.heart, stage: "Problem", label: "Motivation revealed",
    read: "Owner is out-of-state and the vacancy is costing him monthly.",
    say: "That empty place is costing you every month — how much longer can you realistically carry it?",
    tone: "concerned", why: "Make the cost of waiting felt.", ref: "§5.3" },
  { at: 16, trig: "signal", icon: I.bolt, stage: "Solution", label: "Buying signal",
    read: "He asked how fast you could actually close.",
    say: "If the number and the timing both worked, when would you want this off your plate by?",
    tone: "curious", why: "Lock a timeline before price.", ref: "§9.1" },
  { at: 30, trig: "objection", icon: I.shield, stage: "Solution", label: "Objection · price pushback",
    read: "Brother introduced as a new decision-maker after price pushback.",
    say: "Of course — is your brother going through the same headaches with the tenant and the distance, or is he less involved in all this?",
    tone: "concerned", why: "Test if the objection is real or a smokescreen.", ref: "§8.3" },
];
const HELP_CARD: ScriptCard = {
  at: -1, trig: "manual", icon: I.help, stage: "Solution", label: "You asked for help",
  read: "Seller went quiet after you floated a range.",
  say: "I get that it's a lot to weigh — what's the part that's giving you the most pause right now?",
  tone: "concerned", why: "Re-open the conversation without pressure.", ref: "§7.2",
};

type ActiveCard = ScriptCard & { _id: number; _stream: boolean; _used?: boolean };

// Map a LIVE backend coach card (coach.py shape) onto the panel's card shape. `_stream:false`
// so the streamed text grows in place (no typewriter restart per token — that's glitchy).
const LIVE_TRIG: Record<string, { label: string; icon: ReactNode }> = {
  objection: { label: "Objection", icon: I.shield },
  motivation: { label: "Motivation", icon: I.heart },
  buying_signal: { label: "Buying signal", icon: I.bolt },
  stage_shift: { label: "Stage shift", icon: I.transfer },
};
function liveToCard(c: CoachCardData): ActiveCard {
  const m = LIVE_TRIG[c.trigger] ?? LIVE_TRIG.objection;
  return {
    at: 0,
    trig: c.trigger,
    icon: m.icon,
    stage: c.stage || "",
    label: m.label,
    read: c.read || "",
    say: c.say || "",
    tone: c.tone || "",
    why: c.why || "",
    ref: c.section || "",
    _id: typeof c.id === "number" ? c.id : Number(c.id) || Date.now(),
    _stream: false,
    _used: false,
  };
}

const STAGES = ["Connect", "Problem", "Solution", "Conseq.", "Commit"];
const GROUPS = ["Seller", "Property", "Condition", "Offer", "History"] as const;
type Group = (typeof GROUPS)[number];
interface Field {
  id: string;
  g: Group;
  k: string;
  v: string;
  pin?: boolean;
  hidden?: boolean;
  mono?: boolean;
  badge?: "hot";
}
const FIELDS0: Field[] = [
  { id: "temp", g: "History", k: "Temperature", v: "HOT · Attempt 6", pin: true, badge: "hot" },
  { id: "occ", g: "Property", k: "Occupancy", v: "Vacant · tenant left", pin: true },
  { id: "want", g: "Offer", k: "Seller wants", v: "$185,000", pin: true, mono: true },
  { id: "mao", g: "Offer", k: "Your max (MAO)", v: "$128,000", pin: true, mono: true },
  { id: "name", g: "Seller", k: "Full name", v: "Derrek Shipley" },
  { id: "dm", g: "Seller", k: "Decision makers", v: "Derrek + brother (new)" },
  { id: "best", g: "Seller", k: "Best time", v: "Afternoons" },
  { id: "src", g: "Seller", k: "Source", v: "Google Adwords" },
  { id: "assign", g: "Seller", k: "Assigned", v: "O. Martinez" },
  { id: "addr", g: "Property", k: "Address", v: "400 N Martha St, Angola IN 46703" },
  { id: "type", g: "Property", k: "Type", v: "SFR · 3bd / 2ba" },
  { id: "sqft", g: "Property", k: "Sqft", v: "1,480", mono: true },
  { id: "year", g: "Property", k: "Year built", v: "1968", mono: true },
  { id: "lot", g: "Property", k: "Lot", v: "0.21 ac", mono: true },
  { id: "overall", g: "Condition", k: "Overall", v: "Cosmetic + roof" },
  { id: "roof", g: "Condition", k: "Roof / HVAC", v: "Aging · older" },
  { id: "found", g: "Condition", k: "Foundation", v: "Sound" },
  { id: "repair", g: "Condition", k: "Repair est.", v: "$38,000", mono: true },
  { id: "arv", g: "Offer", k: "ARV", v: "$210,000", mono: true },
  { id: "owed", g: "Offer", k: "Mortgage owed", v: "$60,000", mono: true },
  { id: "tax", g: "Offer", k: "Taxes owed", v: "$4,200", mono: true },
  { id: "last", g: "History", k: "Last outcome", v: "Connection made" },
  { id: "lastc", g: "History", k: "Last contacted", v: "217d ago" },
  { id: "came", g: "History", k: "Lead came in", v: "Mar 19, 2025" },
];

// Seed the demo field set with the real values we actually have for this lead.
function seedFields(lead?: Lead | null): Field[] {
  const fields = FIELDS0.map((f) => ({ ...f }));
  if (!lead) return fields;
  const set = (id: string, v?: string | null) => {
    if (!v) return;
    const f = fields.find((x) => x.id === id);
    if (f) f.v = v;
  };
  set("name", displayName(lead));
  set("src", lead.lead_source);
  set("assign", lead.assigned_to?.title);
  set("addr", place(lead));
  const tm = tempMeta(lead.lead_temperature);
  const temp = fields.find((f) => f.id === "temp");
  if (temp) {
    temp.v = `${tm.label.toUpperCase()}${lead.attempt_count ? ` · Attempt ${lead.attempt_count}` : ""}`;
    temp.badge = /hot/i.test(tm.label) ? "hot" : undefined;
  }
  return fields;
}

function PanelBtn({ children, onClick, ink, active, ghost }: { children: ReactNode; onClick?: () => void; ink?: boolean; active?: boolean; ghost?: boolean }) {
  const cls = ink
    ? "border-gray-900 bg-gray-900 text-white hover:bg-black"
    : active
    ? "border-blue-200 bg-blue-50 text-blue-700"
    : ghost
    ? "border-transparent bg-transparent text-gray-500 hover:text-gray-800"
    : "border-gray-200 bg-white text-gray-700 hover:bg-gray-50";
  return (
    <button onClick={onClick} className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 py-1.5 text-[12px] font-semibold transition-colors ${cls}`}>
      {children}
    </button>
  );
}

function PanelCoachCard({ card, pinned, onPin, onUsed }: { card: ActiveCard; pinned: boolean; onPin: () => void; onUsed: () => void }) {
  const typed = useTyped(card.say, card._stream);
  const done = typed.length >= card.say.length;
  return (
    <div className="px-4 py-3.5">
      <div className="mb-3 flex items-center gap-2">
        <span className="inline-flex items-center gap-1.5 text-[11.5px] font-bold text-gray-700">
          <Ic d={card.icon} s={14} /> {card.label}
        </span>
        {pinned && (
          <span className="inline-flex items-center gap-1 text-[10px] font-bold text-blue-600">
            <Ic d={I.pin} s={11} fill="currentColor" /> PINNED
          </span>
        )}
      </div>
      <p className="m-0 mb-3 text-[12.5px] leading-relaxed text-gray-500">
        <span className="font-bold text-gray-700">READ&nbsp;</span>
        {card.read}
      </p>
      <div className="rounded-r-[10px] border-l-[3px] border-gray-900 bg-gray-50 px-3.5 py-3">
        <div className="mb-1.5 flex items-center gap-1.5">
          <Ic d={I.send} s={11} sw={2} />
          <span className="text-[10px] font-bold uppercase tracking-wide text-gray-400">Say · {card.tone} tone</span>
        </div>
        <p className="m-0 text-[16.5px] font-semibold leading-snug -tracking-[0.01em] text-gray-900">
          "{typed}"
          {!done && <span className="ml-0.5 inline-block h-[1.05em] w-[7px] -translate-y-px animate-pulse bg-gray-900 align-middle" />}
        </p>
      </div>
      <div className="mt-3 flex items-start gap-1.5 text-[12px] text-gray-500">
        <span>💡</span>
        <span>
          <span className="font-semibold text-gray-700">Why&nbsp;</span>
          {card.why} <span className="font-mono text-gray-400">{card.ref}</span>
        </span>
      </div>
      <div className="mt-3 flex items-center gap-1.5">
        <PanelBtn onClick={onPin} active={pinned}>
          <Ic d={I.pin} s={13} fill={pinned ? "currentColor" : "none"} /> {pinned ? "Pinned" : "Pin"}
        </PanelBtn>
        <PanelBtn onClick={onUsed}>
          <Ic d={I.check} s={13} sw={2.3} /> Used
        </PanelBtn>
      </div>
    </div>
  );
}

export function LiveCoachPanel({
  lead,
  callSecs = 0,
  live = true,
  cards,
  onClose,
}: {
  lead?: Lead | null;
  callSecs?: number;
  live?: boolean;
  /** Live coach cards from useCoach; when present they drive the panel (else the demo SCRIPT). */
  cards?: CoachCardData[];
  onClose: () => void;
}) {
  const [secs, setSecs] = useState(callSecs);
  const [muted, setMuted] = useState(false);
  const [ratio, setRatio] = useState(38);
  const [active, setActive] = useState<ActiveCard | null>(null);
  const [pinnedCard, setPinnedCard] = useState<ActiveCard | null>(null);
  const [hist, setHist] = useState<ActiveCard[]>([]);
  const [snoozeUntil, setSnoozeUntil] = useState(0);
  const [showHist, setShowHist] = useState(false);
  const fired = useRef<Set<number>>(new Set());
  const seq = useRef(0);

  const [fields, setFields] = useState<Field[]>(() => seedFields(lead));
  const [group, setGroup] = useState<"All" | Group>("All");
  const [q, setQ] = useState("");
  const [customize, setCustomize] = useState(false);

  useEffect(() => setFields(seedFields(lead)), [lead]);

  // call timer + talk-ratio drift (self-contained while the panel is open)
  useEffect(() => {
    const t = setInterval(() => setSecs((s) => s + 1), 1000);
    const r = setInterval(() => setRatio((x) => Math.max(24, Math.min(58, x + (Math.random() * 8 - 4)))), 1400);
    return () => {
      clearInterval(t);
      clearInterval(r);
    };
  }, []);
  // close on Escape
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  function pushCard(c: ScriptCard) {
    seq.current += 1;
    const id = seq.current;
    setActive((prev) => {
      if (prev && prev._id !== pinnedCard?._id) setHist((h) => [{ ...prev, _used: false }, ...h].slice(0, 8));
      return { ...c, _id: id, _stream: true };
    });
  }
  // coach script — DEMO ONLY. When live `cards` are supplied we drive off those (below).
  useEffect(() => {
    if (cards) return; // live mode: real coach cards drive the panel
    if (secs < snoozeUntil) return;
    SCRIPT.forEach((c) => {
      if (secs >= c.at && !fired.current.has(c.at)) {
        fired.current.add(c.at);
        pushCard(c);
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [secs, cards]);

  // LIVE coach cards (from useCoach): surface the current streamed card; archive the
  // previous one to History when a NEW key moment (id change) arrives. Guarded by object
  // identity so we don't re-map the same card on every parent re-render.
  const lastCardRef = useRef<CoachCardData | null>(null);
  const lastLiveId = useRef<number | null>(null);
  useEffect(() => {
    if (!cards) return;
    const c = cards[0];
    if (!c || c === lastCardRef.current) return;
    lastCardRef.current = c;
    const mapped = liveToCard(c);
    setActive((prev) => {
      if (prev && lastLiveId.current !== null && lastLiveId.current !== mapped._id && prev._id !== pinnedCard?._id) {
        setHist((h) => [{ ...prev, _used: false }, ...h].slice(0, 8));
      }
      return mapped;
    });
    lastLiveId.current = mapped._id;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards]);

  const onUsed = () => {
    if (!active) return;
    setHist((h) => [{ ...active, _used: true }, ...h].slice(0, 8));
    if (pinnedCard?._id === active._id) setPinnedCard(null);
    setActive(null);
  };
  const onPin = () => {
    if (!active) return;
    setPinnedCard((p) => (p?._id === active._id ? null : active));
  };
  const helpMe = () => pushCard(HELP_CARD);
  const snooze = () => {
    setSnoozeUntil(secs + 60);
    setActive(null);
  };

  const over = ratio > 42;
  const stageIdx = 2;

  const shown = useMemo(
    () =>
      fields.filter(
        (f) =>
          !f.hidden &&
          (group === "All" || f.g === group) &&
          (!q || f.k.toLowerCase().includes(q.toLowerCase()) || f.v.toLowerCase().includes(q.toLowerCase())),
      ),
    [fields, group, q],
  );
  const pinned = shown.filter((f) => f.pin);
  const bySec = GROUPS.map((g) => ({ g, items: shown.filter((f) => f.g === g && !f.pin) })).filter((s) => s.items.length);
  const togglePin = (id: string) => setFields((fs) => fs.map((f) => (f.id === id ? { ...f, pin: !f.pin } : f)));
  const toggleHide = (id: string) => setFields((fs) => fs.map((f) => (f.id === id ? { ...f, hidden: !f.hidden } : f)));
  const hiddenCount = fields.filter((f) => f.hidden).length;

  const shownCard = active ?? pinnedCard;
  const name = lead ? displayName(lead) : "Derrek Shipley";
  const phone = (lead && firstPhone(lead)) || "+1 (602) 503-3011";
  const where = lead ? place(lead) : "Angola, IN";

  return (
    <div className="fixed inset-0 z-[80] grid place-items-center bg-gray-900/40 p-7" onMouseDown={onClose}>
      <div
        className="max-h-full w-[920px] max-w-full overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        {/* dialer strip */}
        <div className="flex items-center gap-3 bg-gray-900 px-4 py-3 text-white">
          <span className="grid h-8 w-8 place-items-center rounded-[9px] bg-white/10">
            <Ic d={I.phone} s={16} />
          </span>
          <div className="min-w-0 leading-tight">
            <div className="text-[13.5px] font-bold">{name}</div>
            <div className="font-mono text-[11px] text-white/50">{phone} · {where}</div>
          </div>
          <span className="ml-3.5 inline-flex items-center gap-1.5 text-[11.5px] font-semibold text-white/85">
            <span className={`h-[7px] w-[7px] rounded-full ${live ? "bg-emerald-500" : "bg-gray-400"}`} /> {live ? "Live" : "Idle"}
          </span>
          <span className="ml-auto font-mono text-[14px] text-white/90">{fmt(secs)}</span>
          <button onClick={() => setMuted((m) => !m)} title={muted ? "Unmute" : "Mute"} className={`grid h-8 w-8 place-items-center rounded-[9px] ${muted ? "bg-amber-500" : "bg-white/10"} text-white`}>
            <Ic d={muted ? I.micOff : I.mic} s={16} />
          </button>
          <button title="Transfer" className="grid h-8 w-8 place-items-center rounded-[9px] bg-white/10 text-white">
            <Ic d={I.transfer} s={16} />
          </button>
          <button onClick={onClose} title="Close panel" className="grid h-8 w-8 place-items-center rounded-[9px] bg-rose-600 text-white hover:bg-rose-700">
            <Ic d={I.x} s={16} sw={2.4} />
          </button>
        </div>

        <div className="grid grid-cols-[330px_1fr]">
          {/* LEFT — coach */}
          <div className="flex min-h-[560px] flex-col border-r border-gray-200">
            {/* metrics */}
            <div className="flex gap-4 border-b border-gray-100 px-4 py-3.5">
              <div className="flex flex-col items-center gap-1.5">
                <div className="relative flex h-[76px] w-2 flex-col-reverse overflow-hidden rounded-full bg-gray-200">
                  <div className={`w-full ${over ? "bg-amber-400" : "bg-gray-500"} transition-[height] duration-500`} style={{ height: `${ratio}%` }} />
                  <div className="absolute -left-[3px] -right-[3px] h-0.5 bg-gray-900" style={{ bottom: "30%" }} />
                </div>
                <span className={`text-[10px] font-bold uppercase tracking-wider ${over ? "text-amber-700" : "text-gray-400"}`}>{Math.round(ratio)}%</span>
              </div>
              <div className="flex-1">
                <div className="text-[10px] font-bold uppercase tracking-wider text-gray-400">Talk ratio</div>
                <p className={`m-0 mb-2.5 mt-0.5 text-[11.5px] ${over ? "text-amber-700" : "text-gray-500"}`}>
                  {over ? "You're talking too much — ask, then listen." : "Good balance · aim ~30%"}
                </p>
                <div className="mb-1.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">NEPQ stage</div>
                <div className="flex gap-1">
                  {STAGES.map((s, i) => (
                    <div key={s} className="flex-1 text-center">
                      <div className={`h-1 rounded-full ${i <= stageIdx ? "bg-gray-900" : "bg-gray-200"}`} />
                      <div className={`mt-1 text-[8.5px] ${i === stageIdx ? "font-bold text-gray-900" : "font-medium text-gray-400"}`}>{s}</div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* active card / idle */}
            <div className="min-h-0 flex-1">
              {shownCard ? (
                <PanelCoachCard
                  card={shownCard}
                  pinned={pinnedCard?._id === shownCard._id}
                  onPin={active ? onPin : () => setPinnedCard(null)}
                  onUsed={active ? onUsed : () => setPinnedCard(null)}
                />
              ) : (
                <div className="px-4 py-7 text-center text-gray-400">
                  <div className="mb-2.5 inline-grid h-10 w-10 place-items-center rounded-full bg-gray-100">
                    <span className="h-[9px] w-[9px] rounded-full bg-emerald-500" />
                  </div>
                  <p className="m-0 text-[12.5px] font-semibold text-gray-500">{secs < snoozeUntil ? "Coaching snoozed" : "Listening…"}</p>
                  <p className="m-0 mt-0.5 text-[11.5px]">{secs < snoozeUntil ? `Resumes in ${snoozeUntil - secs}s` : "A card appears at the next key moment."}</p>
                </div>
              )}
            </div>

            {/* footer toolbar */}
            <div className="flex items-center gap-1.5 border-t border-gray-100 bg-gray-50 px-4 py-2.5">
              <PanelBtn ink onClick={helpMe}>
                <Ic d={I.help} s={13} sw={2} /> Help me now
              </PanelBtn>
              <PanelBtn onClick={snooze}>
                <Ic d={I.clock} s={13} /> Snooze
              </PanelBtn>
              <PanelBtn ghost onClick={() => setShowHist(true)}>
                <span className="ml-auto inline-flex items-center gap-1.5">
                  <Ic d={I.history} s={13} /> History <b className="text-gray-900">{hist.length}</b>
                </span>
              </PanelBtn>
            </div>
          </div>

          {/* RIGHT — filterable data */}
          <div className="relative flex flex-col">
            <div className="flex items-center gap-2 border-b border-gray-100 px-4 py-2.5">
              <div className="flex h-8 flex-1 items-center gap-2 rounded-lg border border-gray-200 px-2.5">
                <Ic d={I.search} s={14} sw={2.1} />
                <input
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  placeholder="Search 40+ Podio fields…"
                  className="flex-1 border-none bg-transparent text-[12.5px] text-gray-900 outline-none"
                />
                {q && (
                  <button onClick={() => setQ("")} className="text-gray-400">
                    <Ic d={I.x} s={13} sw={2.2} />
                  </button>
                )}
              </div>
              <IconBtn d={I.sort} title="Sort fields" />
              <IconBtn d={I.sliders} title="Customize layout" on={customize} onClick={() => setCustomize((c) => !c)} />
            </div>

            <div className="flex flex-wrap gap-1.5 border-b border-gray-100 px-4 py-2.5">
              {(["All", ...GROUPS] as const).map((g) => {
                const on = group === g;
                const n = g === "All" ? null : fields.filter((f) => f.g === g && !f.hidden).length;
                return (
                  <button
                    key={g}
                    onClick={() => setGroup(g)}
                    className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-semibold transition-colors ${
                      on ? "border-gray-900 bg-gray-900 text-white" : "border-gray-200 bg-white text-gray-500 hover:bg-gray-50"
                    }`}
                  >
                    {g}
                    {n != null && <span className="opacity-55">{n}</span>}
                  </button>
                );
              })}
            </div>

            {customize && (
              <div className="flex items-center gap-2 border-b border-gray-100 bg-blue-50 px-4 py-2 text-[11.5px] text-blue-700">
                <Ic d={I.sliders} s={13} /> Customize mode — star to pin, eye to hide.
                {hiddenCount > 0 && <b>{hiddenCount} hidden</b>}
                <button onClick={() => setCustomize(false)} className="ml-auto font-bold text-blue-700">
                  Done
                </button>
              </div>
            )}

            <div className="scroll max-h-[486px] flex-1 overflow-y-auto">
              {pinned.length > 0 && (
                <Section title="Pinned" starred>
                  <FieldGrid items={pinned} customize={customize} onPin={togglePin} onHide={toggleHide} />
                </Section>
              )}
              {bySec.map((s) => (
                <Section key={s.g} title={s.g}>
                  <FieldGrid items={s.items} customize={customize} onPin={togglePin} onHide={toggleHide} />
                </Section>
              ))}
              {shown.length === 0 && <p className="px-8 py-8 text-center text-[12.5px] text-gray-400">No fields match "{q}".</p>}
            </div>

            {showHist && (
              <div className="absolute inset-0 z-[5] flex flex-col bg-white">
                <div className="flex items-center gap-2 border-b border-gray-100 px-4 py-3">
                  <Ic d={I.history} s={15} />
                  <span className="text-[13px] font-bold">Coaching this call</span>
                  <span className="text-[10px] font-bold uppercase tracking-wider text-gray-400">{hist.length}</span>
                  <button onClick={() => setShowHist(false)} className="ml-auto rounded-lg border border-gray-200 p-1 text-gray-500">
                    <Ic d={I.x} s={14} sw={2.2} />
                  </button>
                </div>
                <div className="flex-1 overflow-y-auto px-4 pb-4 pt-1.5">
                  {hist.length === 0 && <p className="px-8 py-8 text-center text-[12.5px] text-gray-400">No earlier cards yet.</p>}
                  {hist.map((c, i) => (
                    <div key={i} className={`flex gap-2.5 py-2.5 ${i ? "border-t border-gray-100" : ""}`}>
                      <span className="mt-px grid h-6 w-6 shrink-0 place-items-center rounded-[7px] bg-gray-100 text-gray-500">
                        <Ic d={c.icon} s={13} />
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <b className="text-[11px] font-bold text-gray-700">{c.label}</b>
                          {c._used && (
                            <span className="inline-flex items-center gap-1 text-[9px] font-bold text-emerald-700">
                              <Ic d={I.check} s={10} sw={2.6} /> USED
                            </span>
                          )}
                        </div>
                        <p className="m-0 mt-0.5 text-[12px] leading-snug text-gray-500">"{c.say}"</p>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function IconBtn({ d, title, on, onClick }: { d: ReactNode; title: string; on?: boolean; onClick?: () => void }) {
  return (
    <button
      title={title}
      onClick={onClick}
      className={`grid h-8 w-8 place-items-center rounded-lg border ${on ? "border-gray-900 bg-gray-900 text-white" : "border-gray-200 bg-white text-gray-500"}`}
    >
      <Ic d={d} s={15} />
    </button>
  );
}

function Section({ title, starred, children }: { title: string; starred?: boolean; children: ReactNode }) {
  return (
    <div className="border-b border-gray-100 px-4 py-3">
      <h4 className="m-0 mb-2 flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider">
        {starred && <Ic d={I.star} s={11} fill="var(--color-blue-600,#2563eb)" />}
        <span className={starred ? "text-blue-700" : "text-gray-400"}>{title}</span>
        <span className="h-px flex-1 bg-gray-100" />
      </h4>
      {children}
    </div>
  );
}

function FieldGrid({ items, customize, onPin, onHide }: { items: Field[]; customize: boolean; onPin: (id: string) => void; onHide: (id: string) => void }) {
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-2.5">
      {items.map((f) => (
        <div key={f.id} className="min-w-0">
          <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wide text-gray-400">
            <span className="truncate">{f.k}</span>
            {customize && (
              <span className="ml-auto inline-flex gap-1">
                <button onClick={() => onPin(f.id)} title="Pin" className={f.pin ? "text-blue-600" : "text-gray-300"}>
                  <Ic d={I.star} s={12} fill={f.pin ? "currentColor" : "none"} />
                </button>
                <button onClick={() => onHide(f.id)} title="Hide" className="text-gray-300">
                  <Ic d={I.eyeOff} s={12} />
                </button>
              </span>
            )}
          </div>
          <div className={`mt-0.5 text-[13px] font-semibold text-gray-900 ${f.mono ? "font-mono" : ""}`}>
            {f.badge === "hot" ? (
              <span className="inline-flex items-center rounded-full bg-red-100 px-2 py-0.5 text-[11px] font-bold text-red-800">{f.v}</span>
            ) : (
              f.v
            )}
          </div>
        </div>
      ))}
    </div>
  );
}
