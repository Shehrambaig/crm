import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  cachedComms,
  fetchLeadComms,
  fetchLeadFull,
  postCall,
  postDisposition,
  postSms,
  saveLeadField,
  type CatValue,
  type Comm,
  type Lead,
  type LeadField,
  type LeadFull,
  type LeadSection,
} from "./api";
import { useDialer } from "./dialer";
import { CallerIdPicker } from "./components";
import { DISPOSITIONS, dispoBtn, displayName, tempMeta, type Disposition } from "./lib";

/* ============================================================================
 * Lead Workspace — the whole Podio Seller-Lead item as an in-call cockpit.
 * Everything the operator needs lives here: identity + one-click status rail,
 * a scroll-spy section nav (Podio's ">>>>" links, done properly), the full
 * field canvas with in-place editing written back to Podio, and an activity
 * rail (disposition, drip sequence, comms timeline). One app, not three.
 * ========================================================================== */

export const PANEL = "rounded-[32px] border border-white/40 bg-white/25 shadow-[0_20px_60px_-20px_rgba(60,60,120,0.25)] backdrop-blur-xl";
export const CARD = "rounded-[28px] bg-white/85 shadow-[0_10px_30px_-15px_rgba(30,40,80,0.15)] backdrop-blur-md";

export const cx = (...xs: (string | false | null | undefined)[]) => xs.filter(Boolean).join(" ");

export const Ic = ({ d, s = 15, sw = 1.8 }: { d: ReactNode; s?: number; sw?: number }) => (
  <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={sw} strokeLinecap="round" strokeLinejoin="round" className="block shrink-0">
    {d}
  </svg>
);
export const I = {
  back: <path d="M19 12H5m0 0 6-6m-6 6 6 6" />,
  phone: <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />,
  sms: (<><path d="M21 12a8 8 0 0 1-8 8H4l2.4-2.9A8 8 0 1 1 21 12z" /></>),
  check: <path d="M5 13l4 4L19 7" />,
  x: <path d="M6 6l12 12M18 6 6 18" />,
  ext: (<><path d="M14 4h6v6" /><path d="m20 4-9 9" /><path d="M19 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h6" /></>),
  cal: (<><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M8 3v4m8-4v4M3 10h18" /></>),
  pin: (<><path d="M12 21s-7-5.3-7-11a7 7 0 1 1 14 0c0 5.7-7 11-7 11z" /><circle cx="12" cy="10" r="2.5" /></>),
  bolt: <path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" />,
  clock: (<><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>),
  note: (<><path d="M5 4h11l3 3v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z" /><path d="M9 9h6M9 13h6M9 17h3" /></>),
  link: (<><path d="M10 14a5 5 0 0 0 7 0l2-2a5 5 0 0 0-7-7l-1 1" /><path d="M14 10a5 5 0 0 0-7 0l-2 2a5 5 0 0 0 7 7l1-1" /></>),
  retry: (<><path d="M21 12a9 9 0 1 1-2.6-6.4" /><path d="M21 3v6h-6" /></>),
  play: <path d="M7 4.5v15l13-7.5-13-7.5z" />,
};

export const fmtPhone = (p?: string | null) => {
  const d = (p || "").replace(/\D/g, "").replace(/^1/, "");
  return d.length === 10 ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : p || "—";
};
export const mmss = (ms: number) => {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
};
const trimNum = (v: unknown) => {
  const n = parseFloat(String(v));
  return Number.isFinite(n) ? n.toLocaleString("en-US", { maximumFractionDigits: 2 }) : String(v ?? "");
};

/* Podio's category pastels are all light — dark text reads on every one. */
export const chipStyle = (color?: string | null, on?: boolean) =>
  on
    ? { backgroundColor: `#${color || "DDDDDD"}` }
    : undefined;

/* ------------------------------------------------------- display grouping -- */
/* Podio's 28 raw template sections, folded into the operator's mental model.
 * Order = call flow: qualify → property → numbers → offer → paper → handoff. */
const GROUPS: { id: string; label: string; keys: string[] }[] = [
  { id: "lead", label: "Lead & Status", keys: ["lead", "lead-status"] },
  { id: "seller", label: "Seller Info", keys: ["seller-information"] },
  { id: "property", label: "Property", keys: ["property-information"] },
  { id: "notes", label: "Notes", keys: ["notes"] },
  { id: "links", label: "Links", keys: ["links"] },
  { id: "process", label: "Process Call", keys: ["process-call-qualifications"] },
  { id: "condition", label: "Property Condition", keys: ["property-condition"] },
  { id: "repairs", label: "Repair Estimator", keys: ["repair-estimator"] },
  {
    id: "deal",
    label: "Deal Analyzer",
    keys: [
      "deal-analyzer-metrics", "financing-costs", "holding-costs", "buying-transaction-costs",
      "selling-transaction-costs", "cap-rate", "gross-yield", "percentage", "mao-viewer-analyzers",
    ],
  },
  { id: "offer", label: "Offer & Underwriting", keys: ["offer"] },
  { id: "pricedrop", label: "Price Drop", keys: ["price-drop"] },
  { id: "contract", label: "Contract Details", keys: ["contract-details"] },
  { id: "passoff", label: "Realtor & Passoff", keys: ["push-to-realtor", "pass-off-details"] },
  { id: "comms", label: "Conversations", keys: ["conversations", "email-reply", "quick-text-templates"] },
  { id: "drip", label: "Drip Sequence", keys: ["drip-settings"] },
  { id: "misc", label: "Misc & System", keys: ["send-to-needs-offers", "task-creation", "misc"] },
];

/* Shown in the header (or nowhere) — noise inside the canvas. */
const HIDDEN_EXTS = new Set(["lead-reference", "stripped-phone-numbers", "duplicate-string-address"]);

interface Group {
  id: string;
  label: string;
  sections: LeadSection[];
  filled: number;
  total: number;
}

function buildGroups(sections: LeadSection[]): Group[] {
  const byKey = new Map(sections.map((s) => [s.key, s]));
  const claimed = new Set<string>();
  const out: Group[] = [];
  for (const g of GROUPS) {
    const secs = g.keys.map((k) => byKey.get(k)).filter(Boolean) as LeadSection[];
    g.keys.forEach((k) => claimed.add(k));
    if (secs.length) out.push({ id: g.id, label: g.label, sections: secs, filled: 0, total: 0 });
  }
  const orphans = sections.filter((s) => !claimed.has(s.key));
  if (orphans.length) {
    const misc = out.find((g) => g.id === "misc");
    if (misc) misc.sections.push(...orphans);
    else out.push({ id: "misc", label: "Misc & System", sections: orphans, filled: 0, total: 0 });
  }
  for (const g of out) {
    for (const s of g.sections)
      for (const f of s.fields) {
        if (HIDDEN_EXTS.has(f.ext)) continue;
        g.total += 1;
        if (hasValue(f)) g.filled += 1;
      }
  }
  return out.filter((g) => g.total > 0);
}

export const hasValue = (f: LeadField) =>
  !(f.value === null || f.value === undefined || f.value === "" || (Array.isArray(f.value) && f.value.length === 0));

/* ---------------------------------------------------------- rich rendering -- */
/* The calc fields speak markdown-lite: "# heading", pipe tables, "* * *" rules,
 * **bold**, and status badges as ![image](shields.io / dabuttonfactory URLs).
 * Parse them into real UI instead of showing markup soup. */

interface Badge {
  left?: string;
  right?: string;
  tone: string;
}
const BADGE_TONE: Record<string, string> = {
  red: "bg-rose-100 text-rose-700",
  green: "bg-emerald-100 text-emerald-700",
  blue: "bg-blue-100 text-blue-700",
  orange: "bg-amber-100 text-amber-700",
  yellow: "bg-amber-100 text-amber-700",
  grey: "bg-gray-100 text-gray-600",
  gray: "bg-gray-100 text-gray-600",
};

function parseBadge(url: string): Badge | null {
  try {
    if (url.includes("shields.io/badge/")) {
      const path = decodeURIComponent(url.split("/badge/")[1] || "").replace(/\+/g, " ");
      const parts = path.split("-");
      const tone = parts.length > 2 ? parts.pop()! : "gray";
      const right = parts.length > 1 ? parts.pop()! : "";
      return { left: parts.join("-"), right, tone: BADGE_TONE[tone] || BADGE_TONE.gray };
    }
    if (url.includes("dabuttonfactory")) {
      const t = new URL(url).searchParams.get("t") || "";
      return { left: t.replace(/\+/g, " "), right: "", tone: BADGE_TONE.gray };
    }
  } catch {
    /* fall through to null — renders as plain text */
  }
  return null;
}

function InlineMd({ text }: { text: string }) {
  const parts: ReactNode[] = [];
  // pull ![image](url) badges out, bold the **spans**, keep the rest as text
  const re = /!\[[^\]]*\]\(([^)]+)\)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  const pushText = (t: string) =>
    t.split(/(\*\*[^*]+\*\*)/g).forEach((p) => {
      if (!p) return;
      parts.push(
        p.startsWith("**") && p.endsWith("**") ? (
          <strong key={`b${k++}`} className="font-semibold text-gray-900">{p.slice(2, -2)}</strong>
        ) : (
          <span key={`t${k++}`}>{p}</span>
        ),
      );
    });
  while ((m = re.exec(text))) {
    pushText(text.slice(last, m.index));
    const b = parseBadge(m[1]);
    if (b)
      parts.push(
        <span key={`g${k++}`} className="mr-1 inline-flex items-center overflow-hidden rounded-md align-middle text-[10px] font-bold leading-none">
          {b.left && <span className="bg-gray-800 px-1.5 py-[3px] text-white">{b.left}</span>}
          {b.right && <span className={cx("px-1.5 py-[3px]", b.tone)}>{b.right}</span>}
        </span>,
      );
    last = m.index + m[0].length;
  }
  pushText(text.slice(last));
  return <>{parts}</>;
}

export function RichText({ text }: { text: string }) {
  const lines = text.split("\n");
  const out: ReactNode[] = [];
  let table: string[][] = [];
  let k = 0;
  const flushTable = () => {
    if (!table.length) return;
    const rows = table;
    table = [];
    out.push(
      <div key={`tb${k++}`} className="my-1.5 overflow-x-auto">
        <table className="w-full border-separate border-spacing-0 text-[11.5px]">
          <tbody>
            {rows.map((r, ri) => (
              <tr key={ri}>
                {r.map((c, ci) => (
                  <td
                    key={ci}
                    className={cx(
                      "border-b border-gray-100 px-2 py-1 tabular-nums",
                      ri === 0 ? "bg-gray-50/80 font-semibold text-gray-700" : "text-gray-600",
                      ci === 0 && "font-medium text-gray-700",
                    )}
                  >
                    {c}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>,
    );
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    const t = line.trim();
    if (t.includes("|") && t.split("|").length > 2) {
      const cells = t.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
      if (cells.every((c) => /^[-:\s]*$/.test(c))) continue; // md separator row
      table.push(cells);
      continue;
    }
    flushTable();
    if (!t) continue;
    if (/^\*\s?\*\s?\*/.test(t)) {
      out.push(<hr key={`h${k++}`} className="my-1.5 border-gray-100" />);
      continue;
    }
    if (t.startsWith("#")) {
      out.push(
        <p key={`hd${k++}`} className="mt-1 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">
          {t.replace(/^#+\s*/, "")}
        </p>,
      );
      continue;
    }
    out.push(
      <p key={`p${k++}`} className="text-[12px] leading-relaxed text-gray-600">
        <InlineMd text={t} />
      </p>,
    );
  }
  flushTable();
  return <div className="min-w-0">{out}</div>;
}

/* ------------------------------------------------------------ save engine -- */

export type SaveState = { st: "saving" | "saved" | "error"; msg?: string };

export function useFieldSaver(leadId: number, patch: (ext: string, value: unknown) => void) {
  const [saves, setSaves] = useState<Record<string, SaveState>>({});
  const timers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  const save = useCallback(
    async (ext: string, wireValue: unknown, optimistic: unknown, revert: unknown) => {
      patch(ext, optimistic);
      setSaves((s) => ({ ...s, [ext]: { st: "saving" } }));
      const res = await saveLeadField(leadId, ext, wireValue);
      if (res.ok) {
        if (res.field) patch(ext, res.field.value); // server-normalized value wins
        setSaves((s) => ({ ...s, [ext]: { st: "saved" } }));
        clearTimeout(timers.current[ext]);
        timers.current[ext] = setTimeout(
          () => setSaves((s) => (s[ext]?.st === "saved" ? { ...s, [ext]: undefined as unknown as SaveState } : s)),
          1800,
        );
      } else {
        patch(ext, revert);
        setSaves((s) => ({ ...s, [ext]: { st: "error", msg: res.error } }));
      }
    },
    [leadId, patch],
  );
  useEffect(() => () => Object.values(timers.current).forEach(clearTimeout), []);
  return { saves, save };
}

export function SaveDot({ s }: { s?: SaveState }) {
  if (!s?.st) return null;
  if (s.st === "saving") return <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-amber-400" title="Saving…" />;
  if (s.st === "saved")
    return (
      <span className="text-emerald-500" title="Saved to Podio">
        <Ic d={I.check} s={11} sw={3} />
      </span>
    );
  return (
    <span className="text-rose-500" title={s.msg || "Save failed"}>
      <Ic d={I.x} s={11} sw={3} />
    </span>
  );
}

/* ---------------------------------------------------------- field editors -- */

export function ChipGroup(props: {
  f: LeadField;
  onPick: (ids: number[], optimistic: CatValue[]) => void;
  dense?: boolean;
}) {
  const { f } = props;
  const selected = new Set(((f.value as CatValue[]) || []).map((v) => v.id));
  const opts = f.options || [];
  if (!opts.length && !selected.size) return <span className="text-[12px] text-gray-300">—</span>;
  return (
    <div className="flex flex-wrap gap-1.5">
      {opts.map((o) => {
        const on = selected.has(o.id);
        return (
          <button
            key={o.id}
            onClick={() => {
              let ids: number[];
              if (f.multiple) {
                ids = on ? [...selected].filter((i) => i !== o.id) : [...selected, o.id];
              } else {
                ids = on ? [] : [o.id]; // re-click the active chip to clear it (like Podio)
              }
              props.onPick(
                ids,
                opts.filter((x) => ids.includes(x.id)).map((x) => ({ id: x.id, text: x.text, color: x.color })),
              );
            }}
            style={chipStyle(o.color, on)}
            className={cx(
              "rounded-full border font-semibold transition-all",
              props.dense ? "px-2.5 py-[3px] text-[10.5px]" : "px-3 py-[5px] text-[11.5px]",
              on
                ? "border-black/10 text-gray-900 shadow-[0_2px_6px_-2px_rgba(16,24,40,0.35)]"
                : "border-gray-200 bg-white text-gray-500 hover:border-gray-400 hover:text-gray-800",
            )}
          >
            {o.text}
          </button>
        );
      })}
    </div>
  );
}

const looksLong = (f: LeadField) => {
  const v = typeof f.value === "string" ? f.value : "";
  return v.includes("\n") || v.length > 90 || /notes|question|transcript|summary|answer/i.test(f.label);
};

export function TextEditor(props: { f: LeadField; onSave: (v: string) => void }) {
  const { f } = props;
  const initial = typeof f.value === "string" ? f.value : "";
  const [draft, setDraft] = useState(initial);
  useEffect(() => setDraft(typeof f.value === "string" ? f.value : ""), [f.value]);
  const dirty = draft !== initial;
  const commit = () => dirty && props.onSave(draft.trim());
  const base =
    "w-full rounded-xl border bg-white px-3 py-2 text-[12.5px] text-gray-800 outline-none transition-colors placeholder:text-gray-300 focus:border-gray-400 focus:ring-2 focus:ring-gray-900/5";
  const border = dirty ? "border-amber-300" : "border-gray-200";
  if (looksLong(f))
    return (
      <textarea
        value={draft}
        placeholder={`Add ${f.label}…`}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === "Enter") (e.target as HTMLTextAreaElement).blur();
          if (e.key === "Escape") setDraft(initial);
        }}
        rows={Math.min(8, Math.max(2, draft.split("\n").length))}
        className={cx(base, border, "resize-y leading-relaxed")}
      />
    );
  return (
    <input
      value={draft}
      placeholder={`Add ${f.label}…`}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") (e.target as HTMLInputElement).blur();
        if (e.key === "Escape") setDraft(initial);
      }}
      className={cx(base, border)}
    />
  );
}

export function NumberEditor(props: { f: LeadField; money?: boolean; onSave: (v: string) => void }) {
  const { f } = props;
  const initial = props.money
    ? String((f.value as { value?: unknown })?.value ?? "")
    : f.value == null
    ? ""
    : String(f.value);
  const clean = initial === "" ? "" : String(parseFloat(initial));
  const [draft, setDraft] = useState(clean);
  useEffect(() => setDraft(clean), [clean]);
  const dirty = draft !== clean;
  return (
    <div className="relative w-44">
      {props.money && (
        <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[12px] font-semibold text-gray-400">$</span>
      )}
      <input
        value={draft}
        inputMode="decimal"
        placeholder="—"
        onChange={(e) => setDraft(e.target.value.replace(/[^0-9.\-]/g, ""))}
        onBlur={() => dirty && props.onSave(draft)}
        onKeyDown={(e) => {
          if (e.key === "Enter") (e.target as HTMLInputElement).blur();
          if (e.key === "Escape") setDraft(clean);
        }}
        className={cx(
          "w-full rounded-xl border bg-white py-2 pr-3 text-right font-mono text-[12.5px] tnum text-gray-800 outline-none transition-colors placeholder:text-gray-300 focus:border-gray-400 focus:ring-2 focus:ring-gray-900/5",
          props.money ? "pl-7" : "pl-3",
          dirty ? "border-amber-300" : "border-gray-200",
        )}
      />
    </div>
  );
}

export function DateEditor(props: { f: LeadField; onSave: (v: string | null) => void }) {
  const v = (props.f.value as { start?: string | null }) || {};
  const day = (v.start || "").slice(0, 10);
  return (
    <div className="flex items-center gap-1.5">
      <input
        type="date"
        value={day}
        onChange={(e) => props.onSave(e.target.value || null)}
        className="rounded-xl border border-gray-200 bg-white px-3 py-2 text-[12.5px] text-gray-800 outline-none transition-colors focus:border-gray-400 focus:ring-2 focus:ring-gray-900/5"
      />
      {day && (
        <button
          onClick={() => props.onSave(null)}
          title="Clear date"
          className="grid h-7 w-7 place-items-center rounded-full text-gray-300 transition-colors hover:bg-gray-50 hover:text-gray-600"
        >
          <Ic d={I.x} s={12} sw={2.4} />
        </button>
      )}
    </div>
  );
}

/* -------------------------------------------------------------- field row -- */

export function FieldRow(props: {
  f: LeadField;
  save: (ext: string, wire: unknown, optimistic: unknown, revert: unknown) => void;
  saveState?: SaveState;
  onDial?: (phone: string) => void;
  onText?: (phone: string) => void;
}) {
  const { f } = props;
  const prev = f.value;

  let body: ReactNode = null;
  let wide = false;

  if (f.type === "category") {
    body = (
      <ChipGroup
        f={f}
        onPick={(ids, optimistic) =>
          props.save(f.ext, f.multiple ? ids : ids[0] ?? [], optimistic.length ? optimistic : null, prev)
        }
      />
    );
    wide = (f.options?.length || 0) > 3;
  } else if (f.type === "text" && f.editable && !f.rich) {
    body = <TextEditor f={f} onSave={(v) => props.save(f.ext, v, v || null, prev)} />;
    wide = looksLong(f);
  } else if (f.type === "number") {
    body = <NumberEditor f={f} onSave={(v) => props.save(f.ext, v, v || null, prev)} />;
  } else if (f.type === "money") {
    body = (
      <NumberEditor
        f={f}
        money
        onSave={(v) =>
          props.save(f.ext, v ? { value: v } : null, v ? { value: v, currency: "USD" } : null, prev)
        }
      />
    );
  } else if (f.type === "date") {
    body = <DateEditor f={f} onSave={(v) => props.save(f.ext, v, v ? { start: v } : null, prev)} />;
  } else if (f.type === "phone" || f.type === "email") {
    const vals = (f.value as { type?: string; value?: string }[]) || [];
    body = vals.length ? (
      <div className="space-y-1">
        {vals.map((p, i) => (
          <div key={i} className="flex items-center gap-2">
            <span className="font-mono text-[13px] tnum text-gray-800">
              {f.type === "phone" ? fmtPhone(p.value) : p.value}
            </span>
            {p.type && <span className="rounded bg-gray-100 px-1.5 py-px text-[9.5px] font-bold uppercase tracking-wide text-gray-400">{p.type}</span>}
            {f.type === "phone" && p.value && props.onDial && (
              <>
                <button
                  onClick={() => props.onDial!(p.value!)}
                  title="Call this number"
                  className="grid h-6 w-6 place-items-center rounded-full bg-gray-900 text-white transition-colors hover:bg-black"
                >
                  <Ic d={I.phone} s={11} sw={2.2} />
                </button>
                <button
                  onClick={() => props.onText!(p.value!)}
                  title="Text this number"
                  className="grid h-6 w-6 place-items-center rounded-full border border-gray-200 bg-white text-gray-500 transition-colors hover:border-gray-400 hover:text-gray-800"
                >
                  <Ic d={I.sms} s={11} sw={2} />
                </button>
              </>
            )}
          </div>
        ))}
      </div>
    ) : (
      <span className="text-[12px] text-gray-300">—</span>
    );
  } else if (f.type === "location") {
    const v = f.value as { formatted?: string; lat?: number; lng?: number } | null;
    body = v?.formatted ? (
      <div className="flex items-center gap-2">
        <span className="text-[12.5px] text-gray-700">{v.formatted}</span>
        <a
          href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(v.formatted)}`}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1 rounded-full border border-gray-200 bg-white px-2 py-[3px] text-[10.5px] font-semibold text-gray-500 transition-colors hover:border-gray-400 hover:text-gray-800"
        >
          <Ic d={I.pin} s={10} sw={2.2} /> Maps
        </a>
      </div>
    ) : (
      <span className="text-[12px] text-gray-300">—</span>
    );
  } else if (f.type === "app") {
    const vals = (f.value as { title?: string; app_name?: string; link?: string }[]) || [];
    body = vals.length ? (
      <div className="flex flex-wrap gap-1.5">
        {vals.map((v, i) => (
          <a
            key={i}
            href={v.link || undefined}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 rounded-full border border-gray-200 bg-white px-2.5 py-[4px] text-[11px] font-semibold text-gray-700 transition-colors hover:border-gray-400"
          >
            <Ic d={I.link} s={10} sw={2.2} />
            {v.title || "item"}
            {v.app_name && <span className="font-normal text-gray-400">· {v.app_name}</span>}
          </a>
        ))}
      </div>
    ) : (
      <span className="text-[12px] text-gray-300">—</span>
    );
  } else if (f.type === "embed") {
    const vals = (f.value as { url?: string; title?: string }[]) || [];
    body = vals.length ? (
      <div className="space-y-1">
        {vals.map((v, i) => (
          <a
            key={i}
            href={v.url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex max-w-full items-center gap-1.5 truncate rounded-xl border border-gray-200 bg-white px-3 py-1.5 text-[11.5px] font-medium text-blue-700 transition-colors hover:border-blue-300"
          >
            <Ic d={I.ext} s={11} sw={2} />
            <span className="truncate">{v.url?.replace(/^https?:\/\/(www\.)?/, "")}</span>
          </a>
        ))}
      </div>
    ) : (
      <span className="text-[12px] text-gray-300">—</span>
    );
  } else {
    // calculation & other read-only types
    if (!hasValue(f)) return null; // an empty computed field says nothing — skip the row
    const s = typeof f.value === "string" ? f.value : String(f.value);
    body = f.rich ? <RichText text={s} /> : /^-?[\d.]+$/.test(s.trim()) ? (
      <span className="font-mono text-[12.5px] tnum text-gray-700">{trimNum(s)}</span>
    ) : (
      <p className="whitespace-pre-wrap text-[12.5px] leading-relaxed text-gray-600">{s}</p>
    );
    wide = f.rich || s.length > 120;
  }

  return (
    <div className={cx("min-w-0 py-2", wide && "col-span-full")}>
      <div className="mb-1 flex items-center gap-1.5">
        <span className="text-[10.5px] font-bold uppercase tracking-wider text-gray-400" title={f.help || undefined}>
          {f.label}
        </span>
        {f.help && (
          <span className="cursor-help text-[10px] text-gray-300" title={f.help}>ⓘ</span>
        )}
        <SaveDot s={props.saveState} />
        {props.saveState?.st === "error" && (
          <span className="truncate text-[10px] text-rose-500">{props.saveState.msg}</span>
        )}
      </div>
      {body}
    </div>
  );
}

/* --------------------------------------------------------------- sections -- */

/* a row renders something the operator can see/act on (FieldRow returns null
 * for value-less computed fields — they say nothing) */
export const renderable = (f: LeadField) =>
  !HIDDEN_EXTS.has(f.ext) &&
  (f.editable || hasValue(f) || ["phone", "email", "location", "app", "embed"].includes(f.type));

function GroupBlock(props: {
  group: Group;
  save: (ext: string, wire: unknown, optimistic: unknown, revert: unknown) => void;
  saves: Record<string, SaveState>;
  onDial: (phone: string) => void;
  onText: (phone: string) => void;
}) {
  const group = { ...props.group, sections: props.group.sections.filter((s) => s.fields.some(renderable)) };
  return (
    <section id={`ws-${group.id}`} data-group={group.id} className="scroll-mt-4">
      <div className="sticky top-0 z-10 -mx-1 flex items-center gap-2.5 rounded-full bg-white/92 px-4 py-2 backdrop-blur">
        <h3 className="text-[13px] font-bold text-gray-900">{group.label}</h3>
        <span className="rounded-full bg-gray-100 px-2 py-px text-[10px] font-bold tabular-nums text-gray-500">
          {group.filled}/{group.total}
        </span>
        <div className="h-px flex-1 bg-gray-100" />
      </div>
      <div className="px-3 pb-4">
        {group.sections.map((s, si) => (
          <div key={s.key}>
            {group.sections.length > 1 && si > 0 && (
              <p className="mt-3 border-t border-dashed border-gray-100 pt-3 text-[10px] font-bold uppercase tracking-widest text-gray-300">
                {s.title}
              </p>
            )}
            <div className="grid grid-cols-1 gap-x-8 xl:grid-cols-2">
              {s.fields
                .filter((f) => !HIDDEN_EXTS.has(f.ext))
                .map((f) => (
                  <FieldRow
                    key={f.ext}
                    f={f}
                    save={props.save}
                    saveState={props.saves[f.ext]}
                    onDial={props.onDial}
                    onText={props.onText}
                  />
                ))}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

/* ---------------------------------------------------------------- nav rail -- */

function NavRail(props: { groups: Group[]; active: string; onJump: (id: string) => void; template: boolean }) {
  return (
    <aside className={cx(CARD, "scroll flex w-[212px] shrink-0 flex-col overflow-y-auto")}>
      <p className="px-4 pb-1 pt-3.5 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Sections</p>
      <nav className="flex-1 px-2 pb-2">
        {props.groups.map((g) => {
          const on = props.active === g.id;
          const pct = g.total ? Math.round((g.filled / g.total) * 100) : 0;
          return (
            <button
              key={g.id}
              onClick={() => props.onJump(g.id)}
              className={cx(
                "group block w-full rounded-xl px-3 py-[7px] text-left transition-colors",
                on ? "bg-gray-900 text-white shadow-[0_6px_16px_-8px_rgba(16,24,40,0.6)]" : "text-gray-600 hover:bg-gray-50",
              )}
            >
              <span className="flex items-baseline justify-between gap-2">
                <span className={cx("truncate text-[12px] font-semibold", on ? "text-white" : "text-gray-700")}>
                  {g.label}
                </span>
                <span className={cx("text-[9.5px] font-bold tabular-nums", on ? "text-white/60" : "text-gray-300")}>
                  {g.filled}/{g.total}
                </span>
              </span>
              <span className={cx("mt-1 block h-[3px] w-full overflow-hidden rounded-full", on ? "bg-white/20" : "bg-gray-100")}>
                <span
                  className={cx("block h-full rounded-full transition-[width]", on ? "bg-white/80" : "bg-gray-300 group-hover:bg-gray-400")}
                  style={{ width: `${pct}%` }}
                />
              </span>
            </button>
          );
        })}
      </nav>
      <div className="border-t border-gray-100/70 px-4 py-3 text-[10px] leading-snug text-gray-400">
        {props.template ? "Every field syncs to Podio as you edit." : "Podio template unreachable — showing filled fields only."}
      </div>
    </aside>
  );
}

/* ------------------------------------------------------------ activity rail -- */

function commTone(t?: string | null) {
  const k = (t || "").toLowerCase();
  if (k.includes("text") || k.includes("sms")) return { dot: "bg-violet-500", label: "Text" };
  if (k.includes("voicemail") || k.includes("vm")) return { dot: "bg-amber-500", label: "Voicemail" };
  if (k.includes("incoming")) return { dot: "bg-emerald-500", label: "Inbound call" };
  if (k.includes("call") || k.includes("outgoing")) return { dot: "bg-blue-500", label: "Outbound call" };
  return { dot: "bg-gray-400", label: t || "Activity" };
}
const durStr = (sec?: number | null) => (sec ? `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}` : null);
const whenStr = (iso?: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(+d) ? "" : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
};

export function Timeline({ leadId, seqLog }: { leadId: number; seqLog?: string | null }) {
  const [comms, setComms] = useState<Comm[]>(() => cachedComms(leadId) ?? []);
  const [loading, setLoading] = useState(() => cachedComms(leadId) === null);
  const [showSeq, setShowSeq] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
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
    <div className={cx(CARD, "scroll min-h-0 flex-1 overflow-y-auto")}>
      <div className="sticky top-0 z-10 flex items-center gap-2 rounded-t-[28px] bg-white/92 px-4 pb-2 pt-3.5 backdrop-blur">
        <p className="text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Activity</p>
        {!loading && <span className="text-[10.5px] font-bold tabular-nums text-gray-300">{comms.length}</span>}
        {seqLog && (
          <button
            onClick={() => setShowSeq((s) => !s)}
            className={cx(
              "ml-auto rounded-full px-2.5 py-[3px] text-[10px] font-bold transition-colors",
              showSeq ? "bg-gray-900 text-white" : "bg-gray-100 text-gray-500 hover:bg-gray-200",
            )}
          >
            {showSeq ? "Calls & texts" : "Sequence log"}
          </button>
        )}
      </div>
      <div className="px-4 pb-4">
        {showSeq && seqLog ? (
          <RichText text={seqLog} />
        ) : loading ? (
          <p className="text-[11.5px] text-gray-400">Loading…</p>
        ) : comms.length === 0 ? (
          <p className="text-[11.5px] text-gray-400">No calls or texts on file yet.</p>
        ) : (
          <div className="space-y-3">
            {comms.map((c, i) => {
              const tone = commTone(c.comm_type);
              const status = c.outbound_status || c.inbound_status;
              const body = c.transcription || c.call_notes || c.text_message || c.voicemail || c.ai_notes;
              const expanded = open === i;
              return (
                <div key={i} className="flex gap-2.5">
                  <span className={cx("mt-1.5 h-2 w-2 shrink-0 rounded-full", tone.dot)} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5 text-[11.5px]">
                      <span className="font-semibold text-gray-700">{tone.label}</span>
                      {durStr(c.duration) && <span className="font-mono text-[10.5px] text-gray-400">{durStr(c.duration)}</span>}
                      {status && <span className="truncate text-gray-400">· {status}</span>}
                      <span className="ml-auto shrink-0 text-gray-400">{whenStr(c.podio_created)}</span>
                    </div>
                    {c.call_owner_name && <div className="text-[10.5px] text-gray-400">{c.call_owner_name}</div>}
                    {body && (
                      <p
                        onClick={() => setOpen(expanded ? null : i)}
                        className={cx(
                          "mt-0.5 cursor-pointer text-[11.5px] leading-snug text-gray-500",
                          !expanded && "line-clamp-2",
                        )}
                      >
                        {body}
                      </p>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

export function DripCard(props: {
  byExt: Map<string, LeadField>;
  save: (ext: string, wire: unknown, optimistic: unknown, revert: unknown) => void;
  saves: Record<string, SaveState>;
}) {
  const status = props.byExt.get("followup-status");
  const actions = props.byExt.get("followup-sequence-actions");
  const current = props.byExt.get("current-lead-followup-sequence");
  if (!status && !actions && !current) return null;
  const statusVal = ((status?.value as CatValue[]) || [])[0];
  const curVal = ((current?.value as { title?: string }[]) || [])[0];
  return (
    <div className={cx(CARD, "shrink-0 px-4 py-3.5")}>
      <div className="flex items-center gap-2">
        <span className="text-violet-500">
          <Ic d={I.bolt} s={13} sw={2.2} />
        </span>
        <p className="text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Drip sequence</p>
        {actions && <SaveDot s={props.saves[actions.ext]} />}
        {statusVal && (
          <span
            style={chipStyle(statusVal.color, true)}
            className="ml-auto max-w-[150px] truncate rounded-full border border-black/10 px-2 py-[2px] text-[9.5px] font-bold text-gray-900"
          >
            {(statusVal.text || "").replace(/#/g, "")}
          </span>
        )}
      </div>
      {curVal?.title && (
        <p className="mt-1.5 truncate text-[12px] font-medium text-gray-700" title={curVal.title}>
          {curVal.title}
        </p>
      )}
      {actions && (
        <div className="mt-2">
          <ChipGroup
            f={actions}
            dense
            onPick={(ids, optimistic) =>
              props.save(actions.ext, ids[0] ?? [], optimistic.length ? optimistic : null, actions.value)
            }
          />
        </div>
      )}
    </div>
  );
}

export function DispositionCard(props: {
  dispo?: Disposition;
  onDispose: (d: Disposition) => void;
  followUp?: LeadField;
  save: (ext: string, wire: unknown, optimistic: unknown, revert: unknown) => void;
  saves: Record<string, SaveState>;
  compact?: boolean;
}) {
  return (
    <div className={cx(CARD, "shrink-0", props.compact ? "px-3 py-3" : "px-4 py-3.5")}>
      <div className="mb-2 flex items-center justify-between">
        <p className="text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Disposition</p>
        {props.dispo ? (
          <span className="text-[11px] font-semibold text-emerald-600">✓ {props.dispo}</span>
        ) : (
          <span className="text-[10.5px] text-gray-300">log the outcome</span>
        )}
      </div>
      <div className={cx("grid gap-1.5", props.compact ? "grid-cols-2" : "grid-cols-4")}>
        {DISPOSITIONS.map((d) => (
          <button
            key={d}
            onClick={() => props.onDispose(d)}
            className={cx("rounded-lg border px-1 py-1.5 text-[10.5px] font-medium transition-colors", dispoBtn(d, props.dispo === d))}
          >
            {d}
          </button>
        ))}
      </div>
      {props.followUp && (
        <div className="mt-2.5 flex items-center gap-2">
          <span className="inline-flex items-center gap-1 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">
            <Ic d={I.cal} s={11} /> Follow-up
          </span>
          <SaveDot s={props.saves[props.followUp.ext]} />
          <div className="ml-auto">
            <DateEditor
              f={props.followUp}
              onSave={(v) => props.save("task", v, v ? { start: v } : null, props.followUp!.value)}
            />
          </div>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------ SMS composer -- */

function SmsPopover(props: { lead: Lead; phone: string; onClose: () => void }) {
  const first = displayName(props.lead).split(" ")[0] || "there";
  const [msg, setMsg] = useState(`Hi ${first}, this is 360HomeOffers following up about your property. Is now a good time to chat?`);
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  const [err, setErr] = useState<string | null>(null);
  return (
    <div className="absolute right-0 top-12 z-40 w-80 rounded-2xl bg-white p-3 shadow-[0_2px_4px_rgba(16,24,40,0.06),0_20px_48px_-12px_rgba(16,24,40,0.25)] ring-1 ring-gray-100">
      <div className="mb-2 flex items-center gap-2">
        <span className="rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-bold text-violet-700">SMS</span>
        <span className="font-mono text-[11px] text-gray-400">{fmtPhone(props.phone)}</span>
        <button onClick={props.onClose} className="ml-auto text-gray-400 hover:text-gray-700">
          <Ic d={I.x} s={13} sw={2.2} />
        </button>
      </div>
      {state === "sent" ? (
        <p className="py-3 text-center text-[12.5px] font-semibold text-emerald-600">✓ Sent</p>
      ) : (
        <>
          <textarea
            value={msg}
            onChange={(e) => setMsg(e.target.value)}
            rows={4}
            className="w-full resize-none rounded-xl border border-gray-200 p-2.5 text-[12.5px] text-gray-700 outline-none focus:border-violet-400"
          />
          {err && <p className="mt-1 text-[10.5px] text-rose-500">{err}</p>}
          <p className="mt-1 text-[10px] text-gray-400">Opt-out footer added automatically · quiet-hours re-checked at send.</p>
          <button
            onClick={() => {
              setState("sending");
              setErr(null);
              postSms(props.lead.podio_item_id, props.phone, msg)
                .then((r) => {
                  if ((r as { ok?: boolean }).ok === false) throw new Error("blocked or failed");
                  setState("sent");
                  setTimeout(props.onClose, 1200);
                })
                .catch((e) => {
                  setState("error");
                  setErr(String(e?.message || e));
                });
            }}
            disabled={state === "sending" || !msg.trim()}
            className="mt-2 w-full rounded-xl bg-gray-900 py-2 text-[12px] font-semibold text-white transition-colors hover:bg-black disabled:opacity-40"
          >
            {state === "sending" ? "Sending…" : "Send text"}
          </button>
        </>
      )}
    </div>
  );
}

/* ================================================================== main == */

export function LeadWorkspace(props: {
  id: number;
  onBack: () => void;
  /** notify App so agenda "worked" state + reminders stay in sync */
  onWorked?: (id: number, d: Disposition) => void;
  dispo?: Disposition;
}) {
  const [full, setFull] = useState<LeadFull | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState("lead");
  const [smsFor, setSmsFor] = useState<string | null>(null);
  const [callErr, setCallErr] = useState<string | null>(null);
  const [dispo, setDispo] = useState<Disposition | undefined>(props.dispo);
  const [callSince, setCallSince] = useState<number | null>(null);
  const [, tick] = useState(0);
  const canvasRef = useRef<HTMLDivElement>(null);
  const dialer = useDialer();

  useEffect(() => {
    setFull(null);
    setError(null);
    fetchLeadFull(props.id)
      .then((f) => {
        setFull(f);
        // late-sizing sections + scroll anchoring can land the canvas mid-page
        requestAnimationFrame(() => canvasRef.current?.scrollTo(0, 0));
      })
      .catch((e) => setError(String(e?.message || e)));
  }, [props.id]);
  // dispo mirrors App's worked-map without reloading the workspace mid-call
  useEffect(() => setDispo(props.dispo), [props.dispo]);

  // one immutable patch point — every editor writes through this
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

  const groups = useMemo(() => (full ? buildGroups(full.sections) : []), [full]);
  const byExt = useMemo(() => {
    const m = new Map<string, LeadField>();
    full?.sections.forEach((s) => s.fields.forEach((f) => m.set(f.ext, f)));
    return m;
  }, [full]);

  // live call state for THIS lead (the dialer store is global)
  const lead = full?.lead;
  const myPhones = useMemo(
    () => new Set((lead?.phones || []).map((p) => (p || "").replace(/\D/g, "").slice(-10))),
    [lead],
  );
  const callActive =
    dialer.status === "connecting" || dialer.status === "ringing" || dialer.status === "oncall";
  const callIsMine =
    callActive &&
    (dialer.callTarget?.podioItemId === props.id ||
      myPhones.has((dialer.active || "").replace(/\D/g, "").slice(-10)));
  useEffect(() => {
    if (callIsMine) {
      setCallSince((s) => s ?? Date.now());
      const t = setInterval(() => tick((x) => x + 1), 1000);
      return () => clearInterval(t);
    }
    setCallSince(null);
  }, [callIsMine]);

  const dial = useCallback(
    (phone: string) => {
      if (!lead) return;
      setCallErr(null);
      dialer
        .placeCall(phone, { podioItemId: props.id, name: displayName(lead), state: (lead as { market_state?: string | null }).market_state })
        .catch((e) => {
          // placeCall throws "blocked: <reasons>" for the TEST-MODE allowlist and
          // the compliance gate — surface it instead of failing silently.
          const raw = String(e?.message || e);
          const msg = raw.replace(/^\s*blocked:\s*/i, "");
          setCallErr(msg.charAt(0).toUpperCase() + msg.slice(1));
        });
      postCall(props.id, phone).catch(() => {}); // attempt log + server-side compliance recheck
    },
    [dialer, lead, props.id],
  );
  // auto-dismiss the call-error toast
  useEffect(() => {
    if (!callErr) return;
    const t = setTimeout(() => setCallErr(null), 6000);
    return () => clearTimeout(t);
  }, [callErr]);

  const onDispose = useCallback(
    (d: Disposition) => {
      setDispo(d);
      postDisposition(props.id, { disposition: d }).catch(() => {});
      props.onWorked?.(props.id, d);
    },
    [props],
  );

  // scroll-spy: highlight the topmost visible group in the nav
  useEffect(() => {
    const root = canvasRef.current;
    if (!root || !groups.length) return;
    const obs = new IntersectionObserver(
      (entries) => {
        const vis = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (vis[0]) setActive((vis[0].target as HTMLElement).dataset.group || "lead");
      },
      { root, rootMargin: "0px 0px -75% 0px" },
    );
    root.querySelectorAll("[data-group]").forEach((el) => obs.observe(el));
    return () => obs.disconnect();
  }, [groups.length]);

  const jump = (id: string) => {
    setActive(id);
    // instant, not smooth — the user reads the section click as navigation, and
    // watching the whole page whoosh past to reach e.g. Drip Sequence felt broken
    canvasRef.current?.querySelector(`#ws-${id}`)?.scrollIntoView({ behavior: "instant", block: "start" });
  };

  /* ---------------------------------------------------------- empty states */
  if (error)
    return (
      <div className={cx(PANEL, "mx-4 mb-4 mt-1 grid flex-1 place-items-center")}>
        <div className="text-center">
          <p className="text-[13px] font-semibold text-gray-700">Couldn't load this lead</p>
          <p className="mt-1 text-[12px] text-gray-400">{error}</p>
          <button onClick={props.onBack} className="mt-3 rounded-full bg-gray-900 px-4 py-1.5 text-[12px] font-semibold text-white hover:bg-black">
            ← Back
          </button>
        </div>
      </div>
    );
  if (!full || !lead)
    return (
      <div className={cx(PANEL, "mx-4 mb-4 mt-1 grid flex-1 place-items-center")}>
        <p className="animate-pulse text-[13px] font-medium text-gray-500">Opening workspace…</p>
      </div>
    );

  const tm = tempMeta(lead.lead_temperature);
  const phone = lead.phones?.[0];
  const comp = lead.compliance;
  const callable = comp?.callable ?? true;
  const statusField = byExt.get("lead-status");
  const commLog = byExt.get("communication-log");
  const seqLogText = typeof commLog?.value === "string" ? commLog.value : null;

  return (
    <div className={cx(PANEL, "mx-4 mb-4 mt-1 flex min-h-0 flex-1 flex-col gap-2.5 p-3")}>
      {/* call-blocked toast (TEST-MODE allowlist / compliance) — the Call button used
          to fail silently; now the reason is shown */}
      {callErr && (
        <div className="pointer-events-none fixed inset-x-0 top-6 z-[70] flex justify-center px-4">
          <div className="pointer-events-auto flex max-w-[92vw] items-start gap-3 rounded-xl bg-gray-900 px-4 py-3 text-[12.5px] text-white shadow-[0_20px_48px_-12px_rgba(16,24,40,0.5)]">
            <span className="mt-px grid h-4 w-4 shrink-0 place-items-center rounded-full bg-amber-400 text-[10px] font-bold text-gray-900">!</span>
            <span className="font-medium">{callErr}</span>
            <button onClick={() => setCallErr(null)} className="ml-1 shrink-0 text-white/60 hover:text-white">
              <Ic d={I.x} s={13} sw={2.2} />
            </button>
          </div>
        </div>
      )}
      {/* ------------------------------------------------------ header ribbon */}
      {/* z-20 lifts the whole ribbon (and its SMS popover, which overhangs into the
          body below) above the disposition/drip cards, which otherwise paint over it */}
      <div className={cx(CARD, "relative z-20 shrink-0 px-5 pb-3 pt-3.5")}>
        <div className="flex items-start gap-4">
          <button
            onClick={props.onBack}
            title="Back"
            className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-full border border-gray-200 bg-white text-gray-500 transition-all hover:border-gray-400 hover:text-gray-900"
          >
            <Ic d={I.back} s={15} />
          </button>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="truncate text-[19px] font-semibold leading-tight text-gray-900">{displayName(lead)}</h1>
              {lead.lead_temperature && (
                <span className={cx("inline-flex items-center gap-1.5 rounded-full px-2 py-[3px] text-[10px] font-bold", tm.badge)}>
                  <span className={cx("h-1.5 w-1.5 rounded-full", tm.dot)} />
                  {tm.label}
                </span>
              )}
              <span className="font-mono text-[11px] text-gray-300">#{lead.app_item_id ?? "—"}</span>
              {lead.link && (
                <a
                  href={lead.link}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-[11px] font-medium text-gray-400 transition-colors hover:text-blue-600"
                >
                  Podio <Ic d={I.ext} s={10} sw={2.2} />
                </a>
              )}
            </div>
            <p className="mt-0.5 flex items-center gap-1.5 truncate text-[12px] text-gray-500">
              <Ic d={I.pin} s={11} sw={2} />
              {lead.property_address?.formatted || "no address on file"}
              {lead.lead_source && <span className="text-gray-300">· via {lead.lead_source}</span>}
              {lead.assigned_to?.title && <span className="text-gray-300">· {lead.assigned_to.title}</span>}
            </p>
          </div>
          {/* call cluster */}
          <div className="flex shrink-0 flex-col items-end gap-2">
            <div className="flex items-center gap-2.5">
              <div className="text-right leading-tight">
                <p className={cx("font-mono text-[15px] font-medium tnum", phone ? "text-gray-900" : "text-gray-300")}>
                  {phone ? fmtPhone(phone) : "no number"}
                </p>
                <p className={cx("text-[10px]", callable ? "text-gray-400" : "font-semibold text-amber-600")}>
                  {callIsMine
                    ? "on call"
                    : comp && !callable
                    ? comp.reasons[0] || "can't contact now"
                    : comp?.local_time
                    ? `${comp.local_time} their time`
                    : " "}
                </p>
              </div>
              {callIsMine ? (
                <>
                  <span className="font-mono text-[14px] font-semibold tnum text-emerald-600">{mmss(Date.now() - (callSince || Date.now()))}</span>
                  <button
                    onClick={() => dialer.hangup()}
                    className="inline-flex h-10 items-center gap-1.5 rounded-full bg-rose-600 px-4 text-[12.5px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(225,29,72,0.6)] transition-colors hover:bg-rose-700"
                  >
                    End call
                  </button>
                </>
              ) : (
                <button
                  onClick={() => phone && callable && !callActive && dial(phone)}
                  disabled={!phone || !callable || callActive}
                  title={
                    callActive
                      ? "Another call is live — end it first"
                      : callable
                      ? "Call on this tab (Twilio)"
                      : "Outside the calling window or suppressed"
                  }
                  className="inline-flex h-10 items-center gap-2 rounded-full bg-gray-900 px-5 text-[12.5px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(16,24,40,0.5)] transition-colors hover:bg-black disabled:cursor-not-allowed disabled:opacity-35"
                >
                  <Ic d={I.phone} s={14} sw={2.2} />
                  Call
                </button>
              )}
              <button
                onClick={() => phone && setSmsFor(smsFor ? null : phone)}
                disabled={!phone || !callable}
                title="Send a text"
                className="grid h-10 w-10 place-items-center rounded-full border border-gray-200 bg-white text-gray-600 transition-all hover:border-gray-400 hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-35"
              >
                <Ic d={I.sms} s={15} sw={2} />
              </button>
            </div>
            <CallerIdPicker className="justify-end" />
          </div>
        </div>
        {/* the one-click Lead Status rail — the most-used control, always in reach */}
        {statusField && (
          <div className="mt-2 flex items-center gap-2 border-t border-gray-50 pt-2.5">
            <span className="shrink-0 text-[9.5px] font-bold uppercase tracking-widest text-gray-300">Status</span>
            <SaveDot s={saves["lead-status"]} />
            <div className="-my-1 flex-1 overflow-x-auto py-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
              <div className="flex w-max gap-1.5 pr-2">
                <ChipGroup
                  f={statusField}
                  dense
                  onPick={(ids, optimistic) =>
                    save("lead-status", ids[0] ?? [], optimistic.length ? optimistic : null, statusField.value)
                  }
                />
              </div>
            </div>
          </div>
        )}
        {smsFor && lead && <SmsPopover lead={lead} phone={smsFor} onClose={() => setSmsFor(null)} />}
      </div>

      {/* ------------------------------------------------------------- body */}
      <div className="flex min-h-0 flex-1 gap-2.5">
        <NavRail groups={groups} active={active} onJump={jump} template={full.template} />
        <div ref={canvasRef} className={cx(CARD, "scroll min-w-0 flex-1 overflow-y-auto px-3 pb-6 pt-1 [overflow-anchor:none]")}>
          {groups.map((g) => (
            <GroupBlock key={g.id} group={g} save={save} saves={saves} onDial={dial} onText={(p) => setSmsFor(p)} />
          ))}
        </div>
        <div className="flex w-[336px] shrink-0 flex-col gap-2.5">
          <DispositionCard dispo={dispo} onDispose={onDispose} followUp={byExt.get("task")} save={save} saves={saves} />
          <DripCard byExt={byExt} save={save} saves={saves} />
          <Timeline leadId={props.id} seqLog={seqLogText} />
        </div>
      </div>
    </div>
  );
}
