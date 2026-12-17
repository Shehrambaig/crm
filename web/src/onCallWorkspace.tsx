import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  cachedComms,
  fetchLeadComms,
  fetchLeadComments,
  fetchLeadFull,
  postDisposition,
  postLeadComment,
  postLeadSlack,
  type CatValue,
  type Comm,
  type LeadComment,
  type LeadField,
  type LeadFull,
} from "./api";
import { useDialer } from "./dialer";
import { CoachCard, CoachToggle, type CoachCardData } from "./coach";
import { HandoffControls } from "./handoffControls";
import {
  CARD,
  PANEL,
  DateEditor,
  DispositionCard,
  FieldRow,
  I,
  Ic,
  SaveDot,
  chipStyle,
  cx,
  fmtPhone,
  hasValue,
  renderable,
  useFieldSaver,
  type SaveState,
} from "./leadWorkspace";
import { displayName, tempMeta, type Disposition } from "./lib";

/* ============================================================================
 * On-Call Workspace — the concurrent-dialing cockpit (design: On-Call
 * Workspace v2). Every live line is a tab in the call bar; the active tab is
 * that lead's full working surface: left essentials rail, center curated
 * collapsible sections written back to Podio, right NEPQ co-pilot rail.
 * The Power Dialer session and the manual dialer both render through this —
 * whoever picks up, the operator lands on that lead automatically.
 * ========================================================================== */

export type CockpitLineState = "connected" | "ringing" | "dialing" | "queued" | "vm" | "ended" | "idle";

export interface CockpitLine {
  key: string;
  /** 0 = no CRM lead behind this line (tab renders, but can't be worked) */
  podioItemId: number;
  name: string;
  phone?: string | null;
  state: CockpitLineState;
  secs?: number;
  callSid?: string | null;
}

export interface CockpitPlaylist {
  name: string;
  total: number;
  dialed: number;
  picked: number;
  vm: number;
  /** text-first SMS sent before dialing (PD sessions) */
  texted?: number;
}

const LINE_META: Record<CockpitLineState, { dot: string; label: string; pulse?: boolean }> = {
  connected: { dot: "bg-emerald-500", label: "connected", pulse: true },
  ringing: { dot: "bg-amber-500", label: "ringing…", pulse: true },
  dialing: { dot: "bg-sky-500", label: "dialing…", pulse: true },
  queued: { dot: "bg-gray-300", label: "queued" },
  vm: { dot: "bg-violet-500", label: "vm drop" },
  ended: { dot: "bg-gray-300", label: "ended" },
  idle: { dot: "bg-gray-300", label: "idle" },
};
const STATE_LABEL: Record<CockpitLineState, string> = {
  connected: "Connected",
  ringing: "Ringing…",
  dialing: "Dialing…",
  queued: "Queued — next up",
  vm: "Dropping voicemail",
  ended: "Call ended",
  idle: "Idle",
};

const secStr = (s?: number) =>
  s == null ? "—" : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const fmtMoney = (n: number) => "$" + Math.round(n).toLocaleString("en-US");

/* --------------------------------------------------- curated field mapping --
 * The design's cockpit sections bound to the REAL Seller-Leads external_ids
 * (option lists come from the Podio app template via /full — never hardcoded).
 */
const PC_FIELDS = [
  "motivation-what-is-the-reason-the-seller-wants-to-sell",
  "influencers",
  "discomfort",
  "asking-price-2",
];
const PC_CHIPS = ["selling-time-frame", "process-call-status"];
const PC_GATE = [...PC_FIELDS, ...PC_CHIPS]; // → "Process call n/6"
const COND_GATE = [
  "roof-age",
  "air-conditioning",
  "flooring",
  "structural-issues-you-know-of",
  "garage",
  "occupancy",
  "hoa",
  "property-details",
]; // → "Conditions n/8"

const SEC_PROCESS = [
  ...PC_FIELDS,
  "asking-price-notes",
  ...PC_CHIPS,
  "property-paid-off",
  "missed-mtg-payments",
  "process-made-date",
  "process-call-attempted-by",
];
const SEC_LEAD = [
  "lead-status",
  "lead-temperature",
  "date-lead-came-in",
  "last-contacted-date-4",
  "acquisition-manager-2",
  "email-address",
  "lead-source",
  "dialed",
];
const SEC_OFFER = [
  "arv-5",
  "total-repair-cost",
  "mao-2",
  "offer-status",
  "made-offer",
  "who-made-the-offer",
  "offer-amount",
  "offer-created-date",
  "offer-notes",
];
const SEC_CONDITION = [
  "roof",
  "roof-age",
  "roof-notes",
  "air-conditioning",
  "garage",
  "window-age",
  "flooring",
  "structural-issues-you-know-of",
  "if-yes-what-issues",
  "add-ons-or-structural-modifications",
  "light-fixtures",
  "last-time-kitchen-was-updated-2",
  "last-time-bathrooms-were-updated-2",
  "hoa",
  "if-hoa",
  "property-details",
  "misc-property-needs",
];
const SEC_PROPERTY = [
  "address-map",
  "campaigns",
  "property-type",
  "bedroom-count",
  "bathroom-count",
  "sqft",
  "year-built",
  "years-owned",
  "occupancy",
  "mortgage-amount",
  "mortgage-monthly-payment",
  "subject-to-questions",
  "subject-to-answers",
  "zillow-link-v2",
  "dropbox-link",
  "comp-links-with-pictures",
];
const SEC_PRICEDROP = [
  "renegotiated",
  "renegotiated-amount",
  "date-renegotiated",
  "closed-lost-details",
  "lost-deal-date",
];
const SEC_CONTRACT = [
  "contract-price",
  "contract-type",
  "exit-stategy",
  "title-company-2",
  "emd",
  "option-fee",
  "purchase-ratification-date",
  "inspection-period-date",
  "closing-date",
  "contract-delivery",
  "additional-term-condition",
  "push-to-agent",
  "note-for-agent",
];
const SEC_PASSOFF = [
  "who-made-the-pass-off",
  "passed-off-from-campaignlead-status",
  "pass-offs",
  "follow-up-assigned-to",
  "follow-up-status",
  "why",
  "last-pass-off-date",
  "offer-presentation",
];
const SEC_DRIP = [
  "followup-status",
  "followup-sequence-actions",
  "current-lead-followup-sequence",
  "drip-sequence",
  "action",
  "sequence-start-date",
];
const SEC_UW = ["underwriting-status"];
const RAIL_EXTS = ["task", "ballpark-price", "generate-seller-photos-link", "foreclosure-date"];
const AI_EXTS = ["ai-summary", "ai-summary-v2", "ai-motivation-text", "ai-timeline", "ai-motivation-rating"];
const CONSUMED = new Set([
  ...SEC_PROCESS, ...SEC_LEAD, ...SEC_OFFER, ...SEC_CONDITION, ...SEC_PROPERTY,
  ...SEC_PRICEDROP, ...SEC_CONTRACT, ...SEC_PASSOFF, ...SEC_DRIP, ...SEC_UW,
  ...RAIL_EXTS, ...AI_EXTS,
]);

/* the operator's mental default: qualify/notes open, paperwork collapsed */
const DEFAULT_OPEN: Record<string, boolean> = {
  process: true, lead: true, offer: true, uw: true, notes: true,
};

/* ---------------------------------------------------------------- helpers -- */

const catText = (f?: LeadField) => (((f?.value as CatValue[]) || [])[0]?.text ?? null);

function Pill({ tone, children }: { tone: "ok" | "warn" | "info" | "muted"; children: ReactNode }) {
  const cls =
    tone === "ok"
      ? "bg-emerald-50 text-emerald-700"
      : tone === "warn"
      ? "bg-amber-50 text-amber-700"
      : tone === "info"
      ? "bg-blue-50 text-blue-700"
      : "bg-gray-100 text-gray-500";
  return (
    <span className={cx("max-w-[220px] truncate rounded-full px-2 py-[3px] text-[10px] font-bold tabular-nums", cls)}>
      {children}
    </span>
  );
}

function SectionCard(props: {
  title: string;
  meta?: ReactNode;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  return (
    <section className="mb-3 break-inside-avoid overflow-hidden rounded-[22px] bg-white/85 shadow-[0_10px_30px_-15px_rgba(30,40,80,0.15)] backdrop-blur-md">
      <button onClick={props.onToggle} className="flex w-full items-center gap-2.5 px-4 py-3 text-left">
        <span className={cx("text-gray-300 transition-transform", props.open && "rotate-90")}>
          <Ic d={<path d="M9 6l6 6-6 6" />} s={13} sw={2.2} />
        </span>
        <span className="text-[12.5px] font-bold text-gray-900">{props.title}</span>
        <span className="flex-1" />
        {props.meta}
      </button>
      {props.open && <div className="border-t border-gray-100/80 px-4 pb-4 pt-1">{props.children}</div>}
    </section>
  );
}

/* ----------------------------------------------------------- notes section -- */

const PFX_TINT: Record<string, string> = {
  AN: "bg-blue-50 text-blue-700",
  LN: "bg-violet-50 text-violet-700",
  FN: "bg-amber-50 text-amber-700",
};

function NotesSection(props: {
  leadId: number;
  agentName?: string;
  byExt: Map<string, LeadField>;
  open: boolean;
  onToggle: () => void;
}) {
  const [comments, setComments] = useState<LeadComment[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [filter, setFilter] = useState<"ALL" | "AN" | "LN" | "FN">("ALL");
  const [showSystem, setShowSystem] = useState(false);
  const [prefix, setPrefix] = useState<"AN" | "LN" | "FN">("AN");
  const [draft, setDraft] = useState("");
  const [posting, setPosting] = useState(false);

  useEffect(() => {
    let alive = true;
    setComments(null);
    setErr(null);
    fetchLeadComments(props.leadId)
      .then((cs) => alive && setComments(cs))
      .catch((e) => {
        if (alive) {
          setComments([]);
          setErr(String(e?.message || e));
        }
      });
    return () => {
      alive = false;
    };
  }, [props.leadId]);

  const add = () => {
    const text = draft.trim();
    if (!text || posting) return;
    setPosting(true);
    postLeadComment(props.leadId, text, prefix, props.agentName)
      .then((r) => {
        if (!r.ok) throw new Error(r.error || "comment failed");
        setComments((cs) => [
          { id: r.comment?.id ?? Date.now(), who: props.agentName || "You", when: "just now", prefix, text },
          ...(cs ?? []),
        ]);
        setDraft("");
      })
      .catch((e) => setErr(String(e?.message || e)))
      .finally(() => setPosting(false));
  };

  const isSystem = (c: LeadComment) => !c.prefix && /^\s*\[INFO\]/i.test(c.text);
  const visible = (comments ?? [])
    .filter((c) => (showSystem ? true : !isSystem(c)))
    .filter((c) => (filter === "ALL" ? true : c.prefix === filter));

  const ai = props.byExt.get("ai-summary-v2") ?? props.byExt.get("ai-summary");
  const aiText = typeof ai?.value === "string" ? ai.value : null;
  const aiMotiv = props.byExt.get("ai-motivation-text");
  const aiTimeline = props.byExt.get("ai-timeline");
  const aiRating = props.byExt.get("ai-motivation-rating");

  return (
    <SectionCard
      title="Notes"
      meta={aiText ? <Pill tone="info">✦ AI summary</Pill> : <Pill tone="muted">{visible.length}</Pill>}
      open={props.open}
      onToggle={props.onToggle}
    >
      <div className="mt-2 flex items-center gap-1.5">
        {(["ALL", "AN", "LN", "FN"] as const).map((t) => (
          <button
            key={t}
            onClick={() => setFilter(t)}
            className={cx(
              "rounded-lg border px-2.5 py-1 text-[10.5px] font-bold transition-colors",
              filter === t
                ? "border-gray-900 bg-gray-900 text-white"
                : "border-gray-200 bg-white text-gray-500 hover:border-gray-400",
            )}
          >
            {t}
          </button>
        ))}
        <button
          onClick={() => setShowSystem((s) => !s)}
          title="Include the automation ([INFO]) comments"
          className={cx(
            "ml-auto rounded-lg px-2 py-1 text-[10px] font-bold transition-colors",
            showSystem ? "bg-gray-200 text-gray-700" : "bg-gray-50 text-gray-400 hover:text-gray-600",
          )}
        >
          system
        </button>
      </div>

      <div className="scroll mt-2 flex max-h-[210px] flex-col gap-1.5 overflow-y-auto">
        {comments === null ? (
          <p className="py-2 text-[11.5px] text-gray-400">Loading Podio comments…</p>
        ) : visible.length === 0 ? (
          <p className="py-2 text-[11.5px] text-gray-400">
            {filter === "ALL" ? "No notes on this lead yet." : `No ${filter} notes on this lead.`}
          </p>
        ) : (
          visible.map((c, i) => (
            <div key={c.id ?? i} className="rounded-xl border border-gray-100 bg-gray-50/60 px-3 py-2">
              <div className="flex items-center gap-1.5">
                {c.prefix && (
                  <span className={cx("rounded px-1.5 py-px text-[9.5px] font-extrabold tracking-wide", PFX_TINT[c.prefix])}>
                    {c.prefix}
                  </span>
                )}
                <span className="truncate text-[10.5px] font-semibold text-gray-500">{c.who || "—"}</span>
                <span className="ml-auto shrink-0 text-[10px] text-gray-300">{(c.when || "").slice(0, 16)}</span>
              </div>
              <p className="mt-1 whitespace-pre-wrap text-[12px] leading-snug text-gray-700">{c.text}</p>
            </div>
          ))
        )}
      </div>
      {err && <p className="mt-1 text-[10.5px] text-rose-500">{err}</p>}

      <div className="mt-2 flex items-center gap-1.5">
        {(["AN", "LN", "FN"] as const).map((p) => (
          <button
            key={p}
            onClick={() => setPrefix(p)}
            className={cx(
              "rounded-lg border px-2 py-1 text-[10.5px] font-extrabold transition-colors",
              prefix === p ? cx("border-current", PFX_TINT[p]) : "border-gray-200 bg-white text-gray-400",
            )}
          >
            {p}
          </button>
        ))}
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && add()}
          placeholder="Leave a note — Enter to save to Podio"
          className="min-w-0 flex-1 rounded-xl border border-gray-200 bg-white px-3 py-2 text-[12px] text-gray-800 outline-none placeholder:text-gray-300 focus:border-gray-400"
        />
        <button
          onClick={add}
          disabled={posting || !draft.trim()}
          className="rounded-xl bg-gray-900 px-3 py-2 text-[11.5px] font-semibold text-white transition-colors hover:bg-black disabled:opacity-35"
        >
          {posting ? "…" : "Log"}
        </button>
      </div>
      <p className="mt-1.5 text-[10px] leading-snug text-gray-400">
        AN = closers · LN = follow-up specialists · FN = 4 days no-answer — the only note smrtPhone shows while campaign dialing.
      </p>

      {aiText && (
        <div className="mt-2.5 rounded-xl border border-violet-100 bg-violet-50/60 px-3 py-2.5">
          <p className="text-[9.5px] font-bold uppercase tracking-wider text-violet-600">✦ AI notes — from call transcripts</p>
          <p className="mt-1 whitespace-pre-wrap text-[12px] leading-snug text-gray-700">{aiText}</p>
          <p className="mt-1.5 text-[10.5px] font-semibold text-violet-700">
            {typeof aiMotiv?.value === "string" && aiMotiv.value && <>Motivation: {aiMotiv.value}</>}
            {typeof aiTimeline?.value === "string" && aiTimeline.value && <> · Timeline: {aiTimeline.value}</>}
            {typeof aiRating?.value === "string" && aiRating.value && <> · Rating: {aiRating.value}/10</>}
          </p>
        </div>
      )}
    </SectionCard>
  );
}

/* ------------------------------------------------------------- coach rail -- */

const STAGES = ["Connect", "Problem", "Solution", "Conseq.", "Commit"];
const stageIdx = (s?: string) => {
  const k = (s || "").toLowerCase();
  if (k.includes("connect")) return 0;
  if (k.includes("problem")) return 1;
  if (k.includes("solution")) return 2;
  if (k.includes("conseq")) return 3;
  if (k.includes("commit")) return 4;
  return -1;
};

function CoachRail(props: {
  cards: CoachCardData[];
  live: boolean;
  coachOn?: boolean;
  onCoachToggle?: (on: boolean) => void;
  onOpenFullCoach?: () => void;
}) {
  const card = props.cards[0];
  // retire the previous key moment into a dimmed history stack (max 2)
  const prevRef = useRef<CoachCardData | null>(null);
  const [history, setHistory] = useState<CoachCardData[]>([]);
  useEffect(() => {
    const prev = prevRef.current;
    if (card && prev && prev.id !== card.id) {
      setHistory((h) => [prev, ...h.filter((x) => x.id !== prev.id && x.id !== card.id)].slice(0, 2));
    }
    prevRef.current = card ?? prevRef.current;
  });
  const ratio = card?.talkRatio;
  const cur = stageIdx(card?.stage);

  return (
    <aside className={cx(CARD, "scroll flex w-[330px] shrink-0 flex-col gap-3 overflow-y-auto p-4")}>
      <div className="flex items-center gap-2">
        <span className="h-2 w-2 rounded-full bg-violet-500" />
        <span className="text-[11px] font-extrabold tracking-[0.09em] text-gray-900">NEPQ CO-PILOT</span>
        <span className="flex-1" />
        {props.live && (
          <span className="rounded-full border border-emerald-100 bg-emerald-50 px-2 py-[2px] text-[9.5px] font-bold tracking-wide text-emerald-700">
            ● LIVE
          </span>
        )}
        {props.onCoachToggle && <CoachToggle on={!!props.coachOn} onChange={props.onCoachToggle} />}
      </div>

      {props.live ? (
        <>
          {ratio != null && (
            <div>
              <div className="flex items-baseline gap-2">
                <span className="text-[9.5px] font-bold uppercase tracking-wider text-gray-400">Talk ratio</span>
                <span className="ml-auto font-mono text-[10.5px] tnum text-gray-500">
                  You {ratio}% · Seller {100 - ratio}%
                </span>
              </div>
              <div className="mt-1.5 flex h-1.5 overflow-hidden rounded-full bg-gray-100">
                <span className={ratio > 50 ? "bg-amber-500" : "bg-blue-500"} style={{ width: `${ratio}%` }} />
                <span className="flex-1 bg-emerald-500" />
              </div>
            </div>
          )}
          <div className="flex flex-wrap gap-1">
            {STAGES.map((s, i) => (
              <span
                key={s}
                className={cx(
                  "rounded-full px-2 py-[3px] text-[9.5px] font-bold tracking-wide",
                  i === cur ? "bg-violet-600 text-white" : "bg-gray-100 text-gray-400",
                )}
              >
                {s}
              </span>
            ))}
          </div>
          {card ? (
            <div className="flex flex-col gap-2.5">
              <CoachCard card={card} fresh />
              {history.map((h) => (
                <div key={h.id} className="opacity-55">
                  <CoachCard card={h} />
                </div>
              ))}
            </div>
          ) : (
            <div className="rounded-2xl border border-dashed border-gray-200 p-5 text-center text-[11.5px] leading-relaxed text-gray-400">
              Listening…
              <br />
              Cards stream in at the next key moment.
            </div>
          )}
          {props.onOpenFullCoach && (
            <button
              onClick={props.onOpenFullCoach}
              className="self-end rounded-full border border-gray-200 bg-white px-2.5 py-1 text-[10.5px] font-semibold text-gray-500 transition-colors hover:text-gray-800"
            >
              Open full coach ↗
            </button>
          )}
        </>
      ) : (
        <div className="rounded-2xl border border-dashed border-gray-200 p-5 text-center text-[11.5px] leading-relaxed text-gray-400">
          Coach is quiet.
          <br />
          Cards stream in when this line connects.
        </div>
      )}
    </aside>
  );
}

/* --------------------------------------------------------- essentials rail -- */

function EssentialsRail(props: {
  full: LeadFull;
  byExt: Map<string, LeadField>;
  save: (ext: string, wire: unknown, optimistic: unknown, revert: unknown) => void;
  saves: Record<string, SaveState>;
  mao: number | null;
  pcDone: number;
  condDone: number;
  uwReady: boolean;
  lastComm: Comm | null;
  agentName?: string;
  dispo?: Disposition;
  onDispose: (d: Disposition) => void;
}) {
  const { full, byExt } = props;
  const lead = full.lead;
  const tm = tempMeta(lead.lead_temperature);
  const statusVal = ((byExt.get("lead-status")?.value as CatValue[]) || [])[0];
  const campaigns = (byExt.get("campaigns")?.value as { title?: string }[]) || [];
  const campaign = campaigns[0]?.title || lead.lead_source || null;
  const preFc =
    /foreclos/i.test(`${campaign ?? ""} ${lead.lead_source ?? ""}`) || hasValue(byExt.get("foreclosure-date") as LeadField);
  const followUp = byExt.get("task");
  const ballpark = byExt.get("ballpark-price");
  const initials = displayName(lead)
    .split(/\s+/)
    .map((w) => w[0])
    .filter(Boolean)
    .slice(0, 2)
    .join("")
    .toUpperCase();

  // Send UW request → set Underwriting Status to the "…Needed ASAP" option
  const uwField = byExt.get("underwriting-status");
  const uwOpt =
    (uwField?.options || []).find((o) => /asap/i.test(o.text)) ??
    (uwField?.options || []).find((o) => /needed/i.test(o.text));
  const uwSet = hasValue(uwField as LeadField);
  const sendUw = () => {
    if (!uwField || !uwOpt) return;
    props.save("underwriting-status", [uwOpt.id], [{ id: uwOpt.id, text: uwOpt.text, color: uwOpt.color }], uwField.value);
  };

  // Send to Dispo / TC → the existing Slack escalation (channel + managers tagged)
  const [dispoSent, setDispoSent] = useState<"idle" | "sending" | "sent" | "error">("idle");
  const sendDispo = () => {
    setDispoSent("sending");
    postLeadSlack(lead.podio_item_id, "Sent to Dispo / TC from the On-Call Workspace")
      .then((r) => setDispoSent(r.ok ? "sent" : "error"))
      .catch(() => setDispoSent("error"));
  };

  // Request seller photos → flip the Podio automation trigger field
  const photosField = byExt.get("generate-seller-photos-link");
  const photosOpt = (photosField?.options || [])[0];
  const photosSet = hasValue(photosField as LeadField);
  const requestPhotos = () => {
    if (!photosField || !photosOpt) return;
    props.save(
      "generate-seller-photos-link",
      [photosOpt.id],
      [{ id: photosOpt.id, text: photosOpt.text, color: photosOpt.color }],
      photosField.value,
    );
  };

  const email = byExt.get("email-address");
  const emailStr = typeof email?.value === "string" ? email.value : null;

  return (
    <aside className={cx(CARD, "scroll flex w-[250px] shrink-0 flex-col gap-3.5 overflow-y-auto p-4")}>
      <div>
        <div className="flex items-center gap-2.5">
          <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-blue-50 text-[12.5px] font-extrabold text-blue-700">
            {initials || "?"}
          </div>
          <div className="min-w-0">
            <p className="truncate text-[13.5px] font-extrabold leading-tight text-gray-900">{displayName(lead)}</p>
            <p className="font-mono text-[11px] tnum text-gray-500">{fmtPhone(lead.phones?.[0])}</p>
          </div>
        </div>
        {emailStr && <p className="mt-1.5 truncate text-[11px] text-gray-500">{emailStr}</p>}
        {lead.property_address?.formatted && (
          <p className="mt-1 text-[11.5px] leading-snug text-gray-600">{lead.property_address.formatted}</p>
        )}
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {lead.lead_temperature && (
            <span className={cx("inline-flex items-center gap-1.5 rounded-full px-2 py-[3px] text-[10px] font-bold", tm.badge)}>
              <span className={cx("h-1.5 w-1.5 rounded-full", tm.dot)} />
              {tm.label}
            </span>
          )}
          {statusVal?.text && (
            <span
              style={chipStyle(statusVal.color, true)}
              className="rounded-full border border-black/10 px-2 py-[3px] text-[10px] font-bold text-gray-900"
            >
              {statusVal.text}
            </span>
          )}
        </div>
        {campaign && (
          <p
            className={cx(
              "mt-2 inline-block rounded-full border px-2.5 py-[3px] text-[10px] font-bold",
              preFc ? "border-rose-100 bg-rose-50 text-rose-700" : "border-gray-200 bg-gray-50 text-gray-600",
            )}
          >
            {campaign}
          </p>
        )}
        {preFc && (
          <p className="mt-1.5 rounded-lg border border-rose-100 bg-rose-50 px-2.5 py-1.5 text-[10.5px] font-semibold leading-snug text-rose-700">
            ⛔ Pre-foreclosure — treat Hot / Ultra
          </p>
        )}
      </div>

      <div className="h-px bg-gray-100" />

      {followUp && (
        <div>
          <p className="flex items-center gap-1.5 text-[9.5px] font-bold uppercase tracking-wider text-gray-400">
            Follow-up <SaveDot s={props.saves["task"]} />
          </p>
          <div className="mt-1">
            <DateEditor f={followUp} onSave={(v) => props.save("task", v, v ? { start: v } : null, followUp.value)} />
          </div>
        </div>
      )}

      <div className="flex gap-4">
        <div>
          <p className="text-[9.5px] font-bold uppercase tracking-wider text-gray-400">Ballpark</p>
          <p className="mt-0.5 font-mono text-[14px] font-bold tnum text-gray-900">
            {typeof ballpark?.value === "string" && ballpark.value ? ballpark.value : "—"}
          </p>
        </div>
        <div>
          <p className="text-[9.5px] font-bold uppercase tracking-wider text-gray-400">MAO · 70%</p>
          <p className="mt-0.5 font-mono text-[14px] font-bold tnum text-blue-700">
            {props.mao != null ? fmtMoney(props.mao) : "—"}
          </p>
        </div>
      </div>

      <div>
        <p className="text-[9.5px] font-bold uppercase tracking-wider text-gray-400">Last touch</p>
        {props.lastComm ? (
          <>
            <p className="mt-0.5 text-[12px] font-semibold text-gray-800">
              {props.lastComm.call_owner_name || props.lastComm.comm_type || "—"}
            </p>
            <p className="text-[10.5px] text-gray-400">
              {(props.lastComm.podio_created || "").slice(0, 10)}
              {props.lastComm.outbound_status || props.lastComm.inbound_status
                ? ` · ${props.lastComm.outbound_status || props.lastComm.inbound_status}`
                : ""}
            </p>
          </>
        ) : (
          <p className="mt-0.5 text-[11.5px] text-gray-400">No contact yet</p>
        )}
      </div>

      <div className="h-px bg-gray-100" />

      <div className="flex flex-col gap-1.5">
        <p className="text-[9.5px] font-bold uppercase tracking-wider text-gray-400">Quick actions</p>
        {uwField && uwOpt && (
          <button
            onClick={sendUw}
            className={cx(
              "flex h-9 items-center justify-center gap-1.5 rounded-xl text-[12px] font-semibold text-white transition-colors",
              props.uwReady ? "bg-blue-600 hover:bg-blue-700" : "bg-blue-300 hover:bg-blue-400",
            )}
          >
            <Ic d={I.bolt} s={12} sw={2.2} /> Send UW request
          </button>
        )}
        <span className="flex items-center gap-1 text-[10.5px]">
          <SaveDot s={props.saves["underwriting-status"]} />
          {uwSet && <span className="font-semibold text-emerald-600">✓ {catText(uwField)}</span>}
        </span>
        {!props.uwReady && (
          <p className="text-[10px] leading-snug text-amber-600">
            Process call {props.pcDone}/{PC_GATE.length} · Conditions {props.condDone}/{COND_GATE.length} — Faiz needs both to underwrite.
          </p>
        )}
        <button
          onClick={sendDispo}
          disabled={dispoSent === "sending"}
          className="h-9 rounded-xl border border-gray-200 bg-white text-[12px] font-semibold text-gray-700 transition-colors hover:border-gray-400 disabled:opacity-40"
        >
          {dispoSent === "sending" ? "Sending…" : "Send to Dispo / TC"}
        </button>
        {dispoSent === "sent" && (
          <p className="text-[10.5px] font-semibold text-emerald-600">✓ Sent — Slack channel notified</p>
        )}
        {dispoSent === "error" && <p className="text-[10.5px] text-rose-500">Slack push failed</p>}
        {photosField && photosOpt && (
          <button
            onClick={requestPhotos}
            className="h-9 rounded-xl border border-gray-200 bg-white text-[12px] font-semibold text-gray-700 transition-colors hover:border-gray-400"
          >
            {photosSet ? "✓ Seller photos requested" : "Request seller photos"}
          </button>
        )}
      </div>

      <div className="mt-auto">
        <DispositionCard
          dispo={props.dispo}
          onDispose={props.onDispose}
          followUp={undefined}
          save={props.save}
          saves={props.saves}
          compact
        />
      </div>
    </aside>
  );
}

/* -------------------------------------------------------------- lead pane -- */

function LeadPane(props: {
  id: number;
  agentName?: string;
  dispo?: Disposition;
  onWorked?: (id: number, d: Disposition) => void;
}) {
  const [full, setFull] = useState<LeadFull | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>(DEFAULT_OPEN);
  const [moreOpen, setMoreOpen] = useState(false);
  const [dispo, setDispo] = useState<Disposition | undefined>(props.dispo);
  const [comms, setComms] = useState<Comm[]>(() => cachedComms(props.id) ?? []);

  useEffect(() => setDispo(props.dispo), [props.dispo]);
  useEffect(() => {
    fetchLeadFull(props.id)
      .then(setFull)
      .catch((e) => setError(String(e?.message || e)));
    fetchLeadComms(props.id).then(setComms).catch(() => {});
  }, [props.id]);

  const patch = useCallback((ext: string, value: unknown) => {
    setFull((f) =>
      f
        ? {
            ...f,
            sections: f.sections.map((s) =>
              s.fields.some((x) => x.ext === ext)
                ? { ...s, fields: s.fields.map((x) => (x.ext === ext ? { ...x, value } : x)) }
                : s,
            ),
          }
        : f,
    );
  }, []);
  const { saves, save } = useFieldSaver(props.id, patch);

  const byExt = useMemo(() => {
    const m = new Map<string, LeadField>();
    full?.sections.forEach((s) => s.fields.forEach((f) => m.set(f.ext, f)));
    return m;
  }, [full]);

  const toggle = (k: string) => setOpen((o) => ({ ...o, [k]: !o[k] }));
  const Row = useCallback(
    ({ ext }: { ext: string }) => {
      const f = byExt.get(ext);
      if (!f || !renderable(f)) return null;
      return <FieldRow f={f} save={save} saveState={saves[f.ext]} />;
    },
    [byExt, save, saves],
  );

  // completeness gates (design: "Process call n/6 · Conditions n/8 — required for UW")
  const gate = (exts: string[]) => exts.filter((e) => hasValue(byExt.get(e) as LeadField)).length;
  const pcDone = full ? gate(PC_GATE) : 0;
  const condDone = full ? gate(COND_GATE) : 0;
  const uwReady = pcDone >= PC_GATE.length && condDone >= COND_GATE.length - 1;

  // MAO = ARV × 70% − repairs (live as the operator types)
  const arvRaw = (byExt.get("arv-5")?.value as { value?: unknown })?.value;
  const arv = parseFloat(String(arvRaw ?? ""));
  const repCalc = parseFloat(String(byExt.get("total-repair-cost")?.value ?? ""));
  const repMoney = parseFloat(String((byExt.get("additional-repair-cost")?.value as { value?: unknown })?.value ?? ""));
  const rep = Number.isFinite(repCalc) ? repCalc : Number.isFinite(repMoney) ? repMoney : 0;
  const mao = Number.isFinite(arv) && arv > 0 ? Math.max(0, arv * 0.7 - rep) : null;

  // UW note → an AN-prefixed Podio comment (Podio automation pings Faiz off the field)
  const [uwNote, setUwNote] = useState("");
  const [uwNoteState, setUwNoteState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  const sendUwNote = () => {
    const t = uwNote.trim();
    if (!t || uwNoteState === "sending") return;
    setUwNoteState("sending");
    postLeadComment(props.id, `UW request: ${t}`, "AN", props.agentName)
      .then((r) => {
        if (!r.ok) throw new Error(r.error);
        setUwNoteState("sent");
        setUwNote("");
      })
      .catch(() => setUwNoteState("error"));
  };

  const onDispose = useCallback(
    (d: Disposition) => {
      setDispo(d);
      postDisposition(props.id, { disposition: d }).catch(() => {});
      props.onWorked?.(props.id, d);
    },
    [props],
  );

  if (error)
    return (
      <div className={cx(CARD, "grid min-w-0 flex-1 place-items-center")}>
        <div className="text-center">
          <p className="text-[13px] font-semibold text-gray-700">Couldn't load this lead</p>
          <p className="mt-1 text-[12px] text-gray-400">{error}</p>
        </div>
      </div>
    );
  if (!full)
    return (
      <div className={cx(CARD, "grid min-w-0 flex-1 place-items-center")}>
        <p className="animate-pulse text-[13px] font-medium text-gray-500">Opening lead…</p>
      </div>
    );

  const lead = full.lead;
  const statusText = lead.lead_status || catText(byExt.get("lead-status"));
  const dropActive = statusText === "Contract Signed";
  const mgrUnassigned =
    ["Untouched", "Uncontacted", "Discovery", "Hit List"].includes(statusText || "") &&
    !hasValue(byExt.get("acquisition-manager-2") as LeadField);
  const titleCo = ((byExt.get("title-company-2")?.value as { title?: string }[]) || [])[0]?.title;
  const closing = ((byExt.get("closing-date")?.value as { start?: string }) || {}).start;
  const passBy = ((byExt.get("who-made-the-pass-off")?.value as { name?: string }[]) || [])[0]?.name;
  const grid = "grid grid-cols-1 gap-x-6";

  return (
    <>
      <EssentialsRail
        full={full}
        byExt={byExt}
        save={save}
        saves={saves}
        mao={mao != null ? Math.round(mao) : null}
        pcDone={pcDone}
        condDone={condDone}
        uwReady={uwReady}
        lastComm={comms[0] ?? null}
        agentName={props.agentName}
        dispo={dispo}
        onDispose={onDispose}
      />

      <div className={cx(CARD, "scroll min-w-0 flex-1 overflow-y-auto p-3 [overflow-anchor:none]")}>
        <div className="gap-3 xl:columns-2">
          <SectionCard
            title="Process call — qualification"
            meta={
              <Pill tone={pcDone >= PC_GATE.length ? "ok" : "warn"}>
                {pcDone}/{PC_GATE.length} · required for UW
              </Pill>
            }
            open={!!open.process}
            onToggle={() => toggle("process")}
          >
            <div className={grid}>
              {SEC_PROCESS.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
          </SectionCard>

          <SectionCard
            title="Lead information"
            meta={<Pill tone="muted">{[statusText, lead.lead_temperature].filter(Boolean).join(" · ") || "—"}</Pill>}
            open={!!open.lead}
            onToggle={() => toggle("lead")}
          >
            <div className={grid}>
              {SEC_LEAD.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
            {mgrUnassigned && (
              <p className="mt-2 rounded-lg border border-gray-100 bg-gray-50 px-3 py-2 text-[10.5px] leading-snug text-gray-500">
                Initial-stage status (Untouched / Discovery / Hit List) — no acq. manager until first pass-off.
              </p>
            )}
          </SectionCard>

          <SectionCard
            title="Offer"
            meta={<Pill tone="info">MAO {mao != null ? fmtMoney(mao) : "—"}</Pill>}
            open={!!open.offer}
            onToggle={() => toggle("offer")}
          >
            <div className="mt-2 rounded-xl border border-blue-100 bg-blue-50/70 px-3 py-2">
              <p className="text-[9.5px] font-bold uppercase tracking-wider text-blue-700">MAO · 70% rule</p>
              <p className="font-mono text-[16px] font-bold tnum text-blue-700">
                {mao != null ? fmtMoney(mao) : "— set ARV below"}
              </p>
              <p className="text-[10px] text-blue-400">ARV × 70% − repair estimate, live as you type</p>
            </div>
            <div className={grid}>
              {SEC_OFFER.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
          </SectionCard>

          <SectionCard
            title="Underwriting"
            meta={<Pill tone={uwReady ? "ok" : "warn"}>{catText(byExt.get("underwriting-status")) || "Not requested"}</Pill>}
            open={!!open.uw}
            onToggle={() => toggle("uw")}
          >
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              <span
                className={cx(
                  "rounded-lg border px-2.5 py-1.5 font-mono text-[10.5px] font-bold tnum",
                  pcDone >= PC_GATE.length
                    ? "border-emerald-100 bg-emerald-50 text-emerald-700"
                    : "border-amber-100 bg-amber-50 text-amber-700",
                )}
              >
                Process call {pcDone}/{PC_GATE.length}
              </span>
              <span
                className={cx(
                  "rounded-lg border px-2.5 py-1.5 font-mono text-[10.5px] font-bold tnum",
                  condDone >= COND_GATE.length - 1
                    ? "border-emerald-100 bg-emerald-50 text-emerald-700"
                    : "border-amber-100 bg-amber-50 text-amber-700",
                )}
              >
                Conditions {condDone}/{COND_GATE.length}
              </span>
              {uwReady && (
                <span className="rounded-lg border border-emerald-100 bg-emerald-50 px-2.5 py-1.5 text-[10.5px] font-bold text-emerald-700">
                  ✓ Ready for Faiz
                </span>
              )}
            </div>
            {!uwReady && (
              <p className="mt-2 rounded-lg border border-amber-100 bg-amber-50 px-3 py-2 text-[11px] leading-snug text-amber-700">
                ⛔ Faiz can't underwrite without the process call + property conditions filled — finish those first.
              </p>
            )}
            <div className={grid}>
              {SEC_UW.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
            <div className="mt-2 flex items-center gap-1.5">
              <input
                value={uwNote}
                onChange={(e) => setUwNote(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && sendUwNote()}
                placeholder="Note to underwriter…"
                className="min-w-0 flex-1 rounded-xl border border-gray-200 bg-white px-3 py-2 text-[12px] text-gray-800 outline-none placeholder:text-gray-300 focus:border-gray-400"
              />
              <button
                onClick={sendUwNote}
                disabled={uwNoteState === "sending" || !uwNote.trim()}
                className="rounded-xl bg-blue-600 px-3 py-2 text-[11.5px] font-semibold text-white transition-colors hover:bg-blue-700 disabled:opacity-35"
              >
                Send →
              </button>
            </div>
            {uwNoteState === "sent" && (
              <p className="mt-1.5 text-[11px] font-semibold text-emerald-600">✓ Logged as an AN note on the Podio item</p>
            )}
            {uwNoteState === "error" && <p className="mt-1.5 text-[11px] text-rose-500">Couldn't post the note</p>}
          </SectionCard>

          <NotesSection
            leadId={props.id}
            agentName={props.agentName}
            byExt={byExt}
            open={!!open.notes}
            onToggle={() => toggle("notes")}
          />

          <SectionCard
            title="Property condition"
            meta={
              <Pill tone={condDone >= COND_GATE.length - 1 ? "ok" : "warn"}>
                {condDone}/{COND_GATE.length} · required for UW
              </Pill>
            }
            open={!!open.condition}
            onToggle={() => toggle("condition")}
          >
            <div className={grid}>
              {SEC_CONDITION.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
          </SectionCard>

          <SectionCard
            title="Property info"
            meta={
              <Pill tone="muted">
                {[catText(byExt.get("bedroom-count")), catText(byExt.get("bathroom-count"))].filter(Boolean).join(" / ") || "—"}
                {typeof byExt.get("sqft")?.value === "string" && byExt.get("sqft")?.value
                  ? ` · ${byExt.get("sqft")!.value} sqft`
                  : ""}
              </Pill>
            }
            open={!!open.property}
            onToggle={() => toggle("property")}
          >
            <div className={grid}>
              {SEC_PROPERTY.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
          </SectionCard>

          <SectionCard
            title="Price drop"
            meta={
              <Pill tone={dropActive ? (hasValue(byExt.get("renegotiated") as LeadField) ? "ok" : "warn") : "muted"}>
                {dropActive ? catText(byExt.get("renegotiated")) || "Drop pending" : "Contract not signed"}
              </Pill>
            }
            open={!!open.pricedrop}
            onToggle={() => toggle("pricedrop")}
          >
            {dropActive ? (
              <div className={grid}>
                <Row ext="contract-price" />
                {SEC_PRICEDROP.map((e) => (
                  <Row key={e} ext={e} />
                ))}
              </div>
            ) : (
              <p className="mt-2 rounded-xl border border-dashed border-gray-200 px-4 py-5 text-center text-[11.5px] leading-relaxed text-gray-400">
                Unlocks after Contract Signed.
                <br />
                Dispo requests the drop; the closer records the outcome here.
              </p>
            )}
          </SectionCard>

          <SectionCard
            title="Contract details"
            meta={<Pill tone="muted">{titleCo ? `${titleCo} · closes ${closing?.slice(0, 10) || "—"}` : "No contract yet"}</Pill>}
            open={!!open.contract}
            onToggle={() => toggle("contract")}
          >
            <div className={grid}>
              {SEC_CONTRACT.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
            <p className="mt-2 text-[10px] leading-snug text-gray-400">
              Fill everything before “Send to Dispo / TC” (left rail) — it pushes this into the deal's Slack channel.
            </p>
          </SectionCard>

          <SectionCard
            title="Pass off details"
            meta={<Pill tone="muted">{passBy ? `by ${passBy}` : "—"}</Pill>}
            open={!!open.passoff}
            onToggle={() => toggle("passoff")}
          >
            <p className="mt-2 text-[11px] leading-snug text-gray-500">
              Follow-up specialist passing to a closer: put your name here so the pass-off is tracked.
            </p>
            <div className={grid}>
              {SEC_PASSOFF.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
          </SectionCard>

          <SectionCard
            title="Drip sequence — SMS"
            meta={<Pill tone="muted">{catText(byExt.get("followup-status"))?.replace(/#/g, "") || "No sequence"}</Pill>}
            open={!!open.drip}
            onToggle={() => toggle("drip")}
          >
            <div className={grid}>
              {SEC_DRIP.map((e) => (
                <Row key={e} ext={e} />
              ))}
            </div>
            <p className="mt-2 text-[10px] leading-snug text-gray-400">One drip per status. Auto-stops the moment the seller replies.</p>
          </SectionCard>
        </div>

        <button
          onClick={() => setMoreOpen((m) => !m)}
          className="mb-3 w-full rounded-xl border border-dashed border-gray-300 bg-white/60 py-2.5 text-[12px] font-semibold text-gray-500 transition-colors hover:border-gray-400 hover:text-gray-800"
        >
          {moreOpen ? "Hide the rest of the Podio item ↑" : "Load more — every other Podio field ↓"}
        </button>
        {moreOpen && (
          <div className="gap-3 xl:columns-2">
            {full.sections.map((s) => {
              const rest = s.fields.filter((f) => !CONSUMED.has(f.ext) && renderable(f));
              if (!rest.length) return null;
              const k = `x-${s.key}`;
              return (
                <SectionCard
                  key={s.key}
                  title={s.title}
                  meta={<Pill tone="muted">{rest.filter((f) => hasValue(f)).length}/{rest.length}</Pill>}
                  open={!!open[k]}
                  onToggle={() => toggle(k)}
                >
                  <div className={grid}>
                    {rest.map((f) => (
                      <FieldRow key={f.ext} f={f} save={save} saveState={saves[f.ext]} />
                    ))}
                  </div>
                </SectionCard>
              );
            })}
          </div>
        )}
      </div>
    </>
  );
}

/* ==================================================================== main == */

export function OnCallWorkspace(props: {
  /** the active (worked) lead — usually whoever picked up */
  id: number;
  lines: CockpitLine[];
  onSelectLine?: (line: CockpitLine) => void;
  playlist?: CockpitPlaylist | null;
  /** present when a Twilio PD session drives the call bar */
  pd?: {
    onEndLine?: (line: CockpitLine) => void;
    onVmLine?: (line: CockpitLine) => void;
    onStopSession?: () => void;
    onBoard?: () => void;
    /** session action log — "texted …", "VM dropped …", governor messages */
    log?: { t: number; msg: string }[];
    /** enables pass-off on the bridged line (the call is lifted out of the session) */
    sessionId?: string;
    /** session is paused mid-pass-off — show Resume dialing */
    paused?: boolean;
    onResume?: () => void;
  } | null;
  coachCards?: CoachCardData[];
  coachOn?: boolean;
  onCoachToggle?: (on: boolean) => void;
  onOpenFullCoach?: () => void;
  agentName?: string;
  dispo?: Disposition;
  onWorked?: (id: number, d: Disposition) => void;
  onBack?: () => void;
}) {
  const dialer = useDialer();
  const [logOpen, setLogOpen] = useState(false);
  const active = props.lines.find((l) => l.podioItemId === props.id) ?? props.lines[0];
  // the line a pass-off would act on: the one actually bridged to the operator
  const connectedLine = props.lines.find((l) => l.state === "connected");
  const liveStates: CockpitLineState[] = ["connected", "ringing", "dialing"];
  const liveCount = props.lines.filter((l) => liveStates.includes(l.state)).length;
  const pl = props.playlist;

  const endCall = () => {
    if (props.pd && active?.callSid) props.pd.onEndLine?.(active);
    else dialer.hangup();
  };

  return (
    <div className={cx(PANEL, "mx-4 mb-4 mt-1 flex min-h-0 flex-1 flex-col gap-2.5 p-3")}>
      {/* ------------------------------------------------------------ call bar */}
      {/* z-30: the log dropdown must paint above the body cards (each frosted CARD
          starts its own stacking context, so a child z-index alone can't win) */}
      <div className={cx(CARD, "relative z-30 flex shrink-0 items-center gap-3 px-4 py-2.5")}>
        {props.onBack && (
          <button
            onClick={props.onBack}
            title="Leave the cockpit (the call stays live)"
            className="grid h-8 w-8 shrink-0 place-items-center rounded-full border border-gray-200 bg-white text-gray-500 transition-all hover:border-gray-400 hover:text-gray-900"
          >
            <Ic d={I.back} s={14} />
          </button>
        )}
        <div className="flex shrink-0 items-center gap-2">
          <div className="grid h-7 w-7 place-items-center rounded-lg bg-gradient-to-br from-blue-600 to-violet-600 text-[12px] font-extrabold text-white">
            {liveCount || props.lines.length}
          </div>
          <p className="text-[12.5px] font-bold text-gray-900">On-Call Workspace</p>
        </div>
        <div className="h-6 w-px bg-gray-100" />

        {/* line tabs — one per concurrent call; click to work that lead */}
        <div className="flex min-w-0 gap-1.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {props.lines.map((l, i) => {
            const m = LINE_META[l.state];
            const on = active && l.key === active.key;
            const clickable = l.podioItemId > 0 && !!props.onSelectLine;
            return (
              <button
                key={l.key}
                onClick={() => clickable && props.onSelectLine!(l)}
                disabled={!clickable}
                className={cx(
                  "flex shrink-0 items-center gap-2 rounded-xl border px-2.5 py-1.5 text-left transition-all",
                  on ? "border-blue-400 bg-blue-50/70 shadow-[0_0_0_2px_rgba(59,130,246,0.18)]" : "border-gray-200 bg-white",
                  clickable && !on && "hover:border-gray-400",
                  !clickable && "opacity-70",
                )}
              >
                <span className={cx("h-2 w-2 shrink-0 rounded-full", m.dot, m.pulse && "pulse-ring")} />
                <span className="flex flex-col items-start">
                  <span className="text-[8.5px] font-bold tracking-[0.08em] text-gray-400">LINE {i + 1}</span>
                  <span className="whitespace-nowrap font-mono text-[11px] font-semibold tnum text-gray-800">
                    {(l.name || "").split(" ").pop() || fmtPhone(l.phone)} ·{" "}
                    {l.state === "connected" ? secStr(l.secs) : m.label}
                  </span>
                </span>
              </button>
            );
          })}
        </div>

        {/* playlist / session progress */}
        {pl && pl.total > 0 && (
          <>
            <div className="h-6 w-px bg-gray-100" />
            <div className="w-[240px] shrink-0">
              <div className="flex items-baseline gap-2">
                <span className="truncate text-[8.5px] font-bold tracking-[0.08em] text-gray-400">{pl.name}</span>
                <span className="ml-auto font-mono text-[11px] font-bold tnum text-gray-900">
                  {pl.dialed}/{pl.total}
                </span>
              </div>
              <div className="mt-1 flex h-[5px] overflow-hidden rounded-full bg-gray-100">
                <span className="bg-emerald-500" style={{ width: `${(pl.picked / pl.total) * 100}%` }} />
                <span className="bg-blue-500" style={{ width: `${(Math.max(0, pl.dialed - pl.picked) / pl.total) * 100}%` }} />
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-2 font-mono text-[9px] tnum text-gray-400">
                <span className="whitespace-nowrap">● {pl.dialed} dialed</span>
                <span className="whitespace-nowrap text-emerald-600">● {pl.picked} picked</span>
                <span className="whitespace-nowrap text-violet-600">● {pl.vm} vm</span>
                {pl.texted != null && pl.texted > 0 && (
                  <span className="whitespace-nowrap text-sky-600">● {pl.texted} texted</span>
                )}
              </div>
            </div>
          </>
        )}

        <span className="flex-1" />

        {/* live-call cluster */}
        <div className="flex shrink-0 items-center gap-2">
          <span className="text-[11px] font-semibold text-gray-500">{active ? STATE_LABEL[active.state] : "Idle"}</span>
          <span className="font-mono text-[14px] font-bold tnum text-gray-900">
            {active?.state === "connected" ? secStr(active.secs) : "—"}
          </span>
          <button
            onClick={() => dialer.toggleMute()}
            title={dialer.muted ? "Unmute" : "Mute"}
            className={cx(
              "grid h-8 w-8 place-items-center rounded-lg border transition-colors",
              dialer.muted ? "border-amber-300 bg-amber-50 text-amber-700" : "border-gray-200 bg-white text-gray-500 hover:border-gray-400",
            )}
          >
            <Ic d={<><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z" /><path d="M19 10v2a7 7 0 0 1-14 0v-2" /><path d="M12 19v4" /></>} s={13} sw={1.9} />
          </button>
          {/* pass-off: manual/inbound calls use the browser's own leg; a PD bridged
              line rides on the session id (the call gets lifted out to hand off) */}
          <HandoffControls
            pd={
              props.pd?.sessionId && connectedLine?.callSid
                ? {
                    sessionId: props.pd.sessionId,
                    callSid: connectedLine.callSid,
                    name: connectedLine.name,
                    podioItemId: connectedLine.podioItemId || undefined,
                  }
                : undefined
            }
          />
          {props.pd?.paused && props.pd.onResume && (
            <button
              onClick={props.pd.onResume}
              title="The pass-off is done — reconnect and keep dialing the queue"
              className="h-8 rounded-lg bg-emerald-600 px-3 text-[11.5px] font-semibold text-white transition-colors hover:bg-emerald-700"
            >
              ▶ Resume dialing
            </button>
          )}
          {props.pd && active?.callSid && active.state === "connected" && (
            <button
              onClick={() => props.pd!.onVmLine?.(active)}
              className="h-8 rounded-lg border border-violet-200 bg-white px-2.5 text-[11px] font-semibold text-violet-600 transition-colors hover:bg-violet-50"
            >
              ▶ Drop VM
            </button>
          )}
          <button
            onClick={endCall}
            className="h-8 rounded-lg bg-rose-600 px-3.5 text-[11.5px] font-semibold text-white transition-colors hover:bg-rose-700"
          >
            {props.pd ? "End line" : "End call"}
          </button>
          {props.pd?.onStopSession && (
            <button
              onClick={props.pd.onStopSession}
              className="h-8 rounded-lg border border-rose-200 bg-white px-2.5 text-[11px] font-semibold text-rose-600 transition-colors hover:bg-rose-50"
            >
              ■ Stop session
            </button>
          )}
          {props.pd && (props.pd.log?.length ?? 0) > 0 && (
            <button
              onClick={() => setLogOpen((o) => !o)}
              title="Session log — texts sent, VM drops, line events"
              className={cx(
                "h-8 rounded-lg border px-2.5 text-[11px] font-semibold transition-colors",
                logOpen
                  ? "border-gray-900 bg-gray-900 text-white"
                  : "border-gray-200 bg-white text-gray-500 hover:border-gray-400",
              )}
            >
              ☰ Log
            </button>
          )}
          {props.pd?.onBoard && (
            <button
              onClick={props.pd.onBoard}
              className="h-8 rounded-lg border border-gray-200 bg-white px-2.5 text-[11px] font-semibold text-gray-500 transition-colors hover:border-gray-400"
            >
              ⚙ Session setup
            </button>
          )}
        </div>

        {/* session log dropdown — the whole session story without leaving the cockpit */}
        {logOpen && props.pd?.log && (
          <div className="scroll absolute right-3 top-[calc(100%+6px)] z-40 max-h-72 w-[380px] overflow-y-auto rounded-2xl bg-white p-3 shadow-[0_2px_4px_rgba(16,24,40,0.06),0_20px_48px_-12px_rgba(16,24,40,0.25)] ring-1 ring-gray-100">
            <p className="mb-1.5 text-[9.5px] font-bold uppercase tracking-wider text-gray-400">Session log</p>
            <div className="space-y-1">
              {props.pd.log
                .slice()
                .reverse()
                .map((a, i) => (
                  <p key={`${a.t}-${i}`} className="flex items-baseline gap-2 text-[11px] leading-snug text-gray-600">
                    <span className="shrink-0 font-mono text-[9.5px] tnum text-gray-300">
                      {new Date(a.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
                    </span>
                    {a.msg}
                  </p>
                ))}
            </div>
          </div>
        )}
      </div>

      {/* ---------------------------------------------------------------- body */}
      <div className="flex min-h-0 flex-1 gap-2.5">
        {props.id > 0 ? (
          <LeadPane key={props.id} id={props.id} agentName={props.agentName} dispo={props.dispo} onWorked={props.onWorked} />
        ) : (
          <div className={cx(CARD, "grid min-w-0 flex-1 place-items-center")}>
            <p className="text-[12.5px] text-gray-400">No CRM lead behind this line.</p>
          </div>
        )}
        <CoachRail
          cards={props.coachCards ?? []}
          live={active?.state === "connected" && props.coachOn !== false}
          coachOn={props.coachOn}
          onCoachToggle={props.onCoachToggle}
          onOpenFullCoach={props.onOpenFullCoach}
        />
      </div>
    </div>
  );
}

/* ------------------------------------------------- dev preview (?oncallui) -- */

export function OnCallPreview({ id }: { id: number }) {
  const [secs, setSecs] = useState(221);
  useEffect(() => {
    const t = setInterval(() => setSecs((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, []);
  const [activeId, setActiveId] = useState(id);
  const lines: CockpitLine[] = [
    { key: "l1", podioItemId: id, name: "Christian Judy", phone: "(941) 555-0184", state: "connected", secs },
    { key: "l2", podioItemId: 0, name: "Maria Delgado", phone: "(941) 555-0272", state: "ringing" },
    { key: "l3", podioItemId: 0, name: "Ray Whitfield", phone: "(941) 555-0311", state: "dialing" },
    { key: "l4", podioItemId: 0, name: "Doris Chen", phone: "(941) 555-0458", state: "vm" },
  ];
  const now = Date.now() / 1000;
  const demoLog = [
    { t: now - 260, msg: "texted Christian Judy" },
    { t: now - 258, msg: "texted Maria Delgado" },
    { t: now - 255, msg: "texted Ray Whitfield" },
    { t: now - 190, msg: "dialing 4 lines" },
    { t: now - 62, msg: "VM dropped on Doris Chen" },
    { t: now - 8, msg: "Christian Judy answered — bridged to you" },
  ];
  const demoCards: CoachCardData[] = [
    {
      id: "demo-1",
      trigger: "motivation",
      read: "Seller surfaced pain — tenant stopped paying in March.",
      stage: "Problem Awareness",
      say: "How long has that situation been weighing on you, if you don't mind me asking?",
      tone: "concerned",
      why: "Deepen the problem before price.",
      section: "§4.2",
      talkRatio: 32,
    },
  ];
  return (
    <div className="flex h-full flex-col bg-canvas">
      <div className="h-3" />
      <OnCallWorkspace
        id={activeId}
        lines={lines}
        onSelectLine={(l) => l.podioItemId && setActiveId(l.podioItemId)}
        playlist={{ name: "PLAYLIST · ULTRA TODAY", total: 30, dialed: 20, picked: 7, vm: 5, texted: 12 }}
        pd={{ log: demoLog }}
        coachCards={demoCards}
        coachOn
        agentName="You"
        onBack={() => (location.href = location.pathname)}
      />
    </div>
  );
}
