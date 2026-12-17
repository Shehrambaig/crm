// Twilio Management module — the Phone System shell's flagship pages:
//   NumbersHubPage   inventory + health telemetry + trust + cost, per-number drawer
//   BuyNumbersPage   available-inventory search with capability filters
//   AssignNumbersPage the CRM-owned routing map (personnel / department / campaign)
//
// Data honesty: every health figure is computed from the CRM's own call/SMS logs
// or Twilio's registration APIs. There is no invented "spam score" — the closest
// Twilio exposes is nothing, so the flag is a manual admin marker.
import { Fragment, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  Btn, Card, Chip, CopyBtn, Empty, Input, Modal, Th, Toggle, fmtPhone, timeAgo, type Say,
} from "./adminKit";
import {
  buyNumber,
  fetchAssignTargets,
  fetchNumberInsights,
  fetchNumbersOverview,
  fetchNumbersTelemetry,
  patchNumber,
  putAssignment,
  putSpamFlag,
  refreshTrust,
  releaseNumber,
  searchAvailable,
  syncNumberCosts,
  type AssignTargets,
  type AvailableNumber,
  type HubNumber,
  type NumberAssignment,
  type NumberInsights,
  type NumberTelemetry,
} from "./phoneApi";

/* --------------------------------- helpers -------------------------------- */

const last10 = (p?: string | null) => (p || "").replace(/\D/g, "").slice(-10);
const usd = (v?: number | null, digits = 2) => (v == null ? "—" : `$${v.toFixed(digits)}`);
const fmtDur = (secs?: number | null) => {
  const s = Math.max(0, Math.round(secs || 0));
  return s >= 60 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : `0:${String(s).padStart(2, "0")}`;
};

type Tone = "emerald" | "amber" | "rose" | "gray";
const DOT: Record<Tone, string> = {
  emerald: "bg-emerald-500", amber: "bg-amber-500", rose: "bg-rose-500", gray: "bg-gray-300",
};

// Cold-outbound connect rates: ≥30% healthy, 15–30% watch, <15% likely labeled.
const answerTone = (pct: number | null): Tone =>
  pct == null ? "gray" : pct >= 30 ? "emerald" : pct >= 15 ? "amber" : "rose";
const deliveredTone = (pct: number | null): Tone =>
  pct == null ? "gray" : pct >= 92 ? "emerald" : pct >= 80 ? "amber" : "rose";

const trustTone = (status?: string | null): Tone => {
  if (!status) return "gray";
  const v = status.toLowerCase();
  if (/(approved|verified|compliant|registered)/.test(v)) return "emerald";
  if (/(fail|reject|noncompliant)/.test(v)) return "rose";
  return "amber"; // draft / pending / in-review
};

/* ------------------------------- micro-marks ------------------------------ */
/* Thin 4px meters, single-hue sparkline, labeled failure bars — values always
   carry a text label in ink; color is never the only encoding. */

function Meter({ pct, tone }: { pct: number | null; tone: Tone }) {
  return (
    <div className="h-1 w-11 shrink-0 overflow-hidden rounded-full bg-gray-100">
      {pct != null && (
        <div className={`h-full rounded-full ${DOT[tone]}`} style={{ width: `${Math.max(2, Math.min(100, pct))}%` }} />
      )}
    </div>
  );
}

function StatTile(props: { label: string; value: ReactNode; sub?: ReactNode; accent?: ReactNode }) {
  return (
    <div className="rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <p className="text-[10px] font-bold uppercase tracking-wider text-gray-400">{props.label}</p>
        {props.accent}
      </div>
      <p className="mt-1.5 font-mono text-[22px] font-bold leading-none tnum text-gray-900">{props.value}</p>
      {props.sub && <p className="mt-1.5 text-[11px] leading-snug text-gray-400">{props.sub}</p>}
    </div>
  );
}

function Sparkline(props: {
  series: { day: string; v: number }[];
  unit?: "count" | "usd";
  stroke?: string;
}) {
  const [hi, setHi] = useState<number | null>(null);
  const W = 260, H = 56;
  const pts = props.series;
  if (!pts.length) return <div className="py-3 text-[11px] text-gray-300">No activity in the window yet.</div>;
  const max = Math.max(1, ...pts.map((p) => p.v));
  const x = (i: number) => 4 + (i * (W - 8)) / Math.max(1, pts.length - 1);
  const y = (v: number) => H - 8 - (v / max) * (H - 22);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p.v).toFixed(1)}`).join(" ");
  const area = `${line} L${x(pts.length - 1).toFixed(1)} ${H - 6} L${x(0).toFixed(1)} ${H - 6} Z`;
  const stroke = props.stroke ?? "#3b82f6";
  const fmt = (v: number) => (props.unit === "usd" ? `$${v.toFixed(2)}` : String(v));
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full cursor-crosshair"
      onMouseMove={(e) => {
        const r = e.currentTarget.getBoundingClientRect();
        const fx = ((e.clientX - r.left) / r.width) * W;
        setHi(Math.max(0, Math.min(pts.length - 1, Math.round(((fx - 4) / (W - 8)) * (pts.length - 1)))));
      }}
      onMouseLeave={() => setHi(null)}
    >
      <path d={area} fill="rgba(59,130,246,0.08)" />
      <path d={line} fill="none" stroke={stroke} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" />
      {hi != null && (
        <>
          <line x1={x(hi)} x2={x(hi)} y1={8} y2={H - 6} stroke="#d1d5db" strokeWidth={1} />
          <circle cx={x(hi)} cy={y(pts[hi].v)} r={3.5} fill={stroke} stroke="#fff" strokeWidth={1.5} />
          <text
            x={x(hi) > W - 76 ? x(hi) - 7 : x(hi) + 7}
            y={13}
            textAnchor={x(hi) > W - 76 ? "end" : "start"}
            fontSize={9}
            fontFamily="Roboto Mono, ui-monospace, monospace"
            className="fill-gray-500"
          >
            {pts[hi].day.slice(5)} · {fmt(pts[hi].v)}
          </text>
        </>
      )}
    </svg>
  );
}

function ErrorBars({ rows }: { rows: { code: string; label: string; n: number }[] }) {
  if (!rows.length) return <div className="py-2 text-[11px] text-gray-300">No delivery failures in the window.</div>;
  const max = Math.max(...rows.map((r) => r.n));
  return (
    <div className="space-y-1.5">
      {rows.slice(0, 5).map((r) => (
        <div key={r.code} className="flex items-center gap-2">
          <span className="w-9 shrink-0 font-mono text-[10px] tnum text-gray-400">{r.code}</span>
          <span className="w-44 shrink-0 truncate text-[11px] text-gray-600" title={r.label}>{r.label}</span>
          <div className="h-1 min-w-8 flex-1 overflow-hidden rounded-full bg-gray-100">
            <div className="h-full rounded-full bg-rose-400" style={{ width: `${Math.max(4, (r.n / max) * 100)}%` }} />
          </div>
          <span className="w-8 shrink-0 text-right font-mono text-[10px] font-semibold tnum text-gray-700">{r.n}</span>
        </div>
      ))}
    </div>
  );
}

function AllocationChip({ a }: { a: NumberAssignment | null }) {
  if (!a) return <Chip>unassigned</Chip>;
  const tone = a.kind === "agent" ? ("violet" as const) : a.kind === "department" ? ("blue" as const) : ("amber" as const);
  const label = a.kind === "agent" ? a.target.split("@")[0] : a.target;
  const kindTag = a.kind === "agent" ? "agent" : a.kind === "department" ? "dept" : "camp";
  return (
    <Chip tone={tone} title={`${a.kind}: ${a.target}${a.assigned_by ? ` · by ${a.assigned_by}` : ""}`}>
      <span className="opacity-60">{kindTag}</span> {label}
    </Chip>
  );
}

function TrustCell({ n }: { n: HubNumber }) {
  const t = n.trust;
  const items: [string, string, string | null][] = [
    ["shk", "SHAKEN/STIR", t?.shaken ?? null],
    ["cnam", "Branded caller ID (CNAM)", t?.cnam ?? null],
    ["a2p", "A2P 10DLC campaign", t?.a2p_campaign ?? t?.a2p_brand ?? null],
  ];
  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2">
        {items.map(([k, title, status]) => (
          <span key={k} title={`${title}: ${status ?? "not registered"}`} className="flex items-center gap-1">
            <span className={`h-1.5 w-1.5 rounded-full ${DOT[trustTone(status)]}`} />
            <span className="text-[9px] font-bold uppercase tracking-wide text-gray-400">{k}</span>
          </span>
        ))}
      </div>
      <div className="flex items-center gap-1" title={`E911: ${n.emergency_status ?? "unknown"}${n.emergency_address_sid ? ` · ${n.emergency_address_sid}` : ""}`}>
        <span className={`h-1.5 w-1.5 rounded-full ${n.emergency_status === "Active" ? "bg-emerald-500" : "bg-gray-300"}`} />
        <span className="text-[9px] font-bold uppercase tracking-wide text-gray-400">
          e911 {n.emergency_status === "Active" ? "active" : "inactive"}
        </span>
      </div>
    </div>
  );
}

/* ------------------------------ assign modal ------------------------------ */

const KIND_META = {
  agent: { label: "Personnel", hint: "Inbound calls to this number ring only this agent." },
  department: { label: "Department", hint: "Inbound calls ring the department's opted-in members." },
  campaign: { label: "Campaign", hint: "A tracking label for ROI — routing keeps ringing the whole team." },
} as const;

export function AssignModal(props: {
  number: { sid: string; phone_number: string; friendly_name: string | null; assignment: NumberAssignment | null };
  targets: AssignTargets | null;
  onClose: () => void;
  onSaved: () => void;
  say: Say;
}) {
  const a = props.number.assignment;
  const [kind, setKind] = useState<NumberAssignment["kind"]>(a?.kind ?? "agent");
  const [target, setTarget] = useState(a?.target ?? "");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const t = props.targets;

  const commit = (k: NumberAssignment["kind"] | "none", tgt?: string) => {
    setBusy(true);
    putAssignment(props.number.sid, k, tgt)
      .then(() => props.onSaved())
      .catch((e) => { setBusy(false); props.say(String(e.message || e), "err"); });
  };

  const agents = (t?.agents ?? []).filter(
    (x) => !q.trim() || `${x.name} ${x.email}`.toLowerCase().includes(q.trim().toLowerCase()),
  );
  const deptCount = (d: string) => (t?.agents ?? []).filter((x) => (x.department || "") === d).length;

  return (
    <Modal title={`Route ${fmtPhone(props.number.phone_number)}`} onClose={props.onClose} wide>
      <div className="space-y-4">
        <div className="flex overflow-hidden rounded-lg border border-gray-200">
          {(Object.keys(KIND_META) as NumberAssignment["kind"][]).map((k) => (
            <button
              key={k}
              onClick={() => { setKind(k); setTarget(k === a?.kind ? a.target : ""); }}
              className={`flex-1 px-3 py-2 text-[11px] font-semibold transition-colors ${
                kind === k ? "bg-gray-900 text-white" : "bg-white text-gray-500 hover:bg-gray-50"
              }`}
            >
              {KIND_META[k].label}
            </button>
          ))}
        </div>
        <p className="text-[11px] leading-relaxed text-gray-400">{KIND_META[kind].hint}</p>

        {kind === "agent" && (
          <div className="space-y-2">
            <Input value={q} onChange={setQ} wide placeholder="Search agents…" />
            <div className="scroll max-h-52 space-y-1 overflow-y-auto">
              {agents.map((x) => (
                <button
                  key={x.email}
                  onClick={() => setTarget(x.email)}
                  className={`flex w-full items-center gap-2.5 rounded-lg border px-3 py-2 text-left transition-colors ${
                    target === x.email ? "border-gray-900 bg-gray-900 text-white" : "border-gray-100 bg-white hover:bg-gray-50"
                  }`}
                >
                  <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-[10px] font-bold ${
                    target === x.email ? "bg-white/20 text-white" : "bg-gray-100 text-gray-500"
                  }`}>
                    {x.name[0]?.toUpperCase()}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className={`block truncate text-xs font-semibold ${target === x.email ? "text-white" : "text-gray-900"}`}>{x.name}</span>
                    <span className={`block truncate text-[10px] ${target === x.email ? "text-white/60" : "text-gray-400"}`}>
                      {x.email}{x.department ? ` · ${x.department}` : ""}
                    </span>
                  </span>
                  {target === x.email && <span className="text-[10px] font-bold">✓</span>}
                </button>
              ))}
              {!agents.length && <Empty>No agents match.</Empty>}
            </div>
          </div>
        )}

        {kind === "department" && (
          <div className="space-y-1">
            {(t?.departments ?? []).map((d) => (
              <button
                key={d}
                onClick={() => setTarget(d)}
                className={`flex w-full items-center justify-between rounded-lg border px-3 py-2.5 text-left transition-colors ${
                  target === d ? "border-gray-900 bg-gray-900 text-white" : "border-gray-100 bg-white hover:bg-gray-50"
                }`}
              >
                <span className={`text-xs font-semibold ${target === d ? "text-white" : "text-gray-900"}`}>{d}</span>
                <span className={`text-[10px] ${target === d ? "text-white/60" : "text-gray-400"}`}>
                  {deptCount(d)} agent{deptCount(d) === 1 ? "" : "s"}
                </span>
              </button>
            ))}
            {!t?.departments.length && <Empty>No departments found on the roster.</Empty>}
          </div>
        )}

        {kind === "campaign" && (
          <div className="space-y-2">
            <Input value={target} onChange={setTarget} wide placeholder='e.g. "July 2026 Mailer"' />
            {!!t?.campaigns.length && (
              <div className="flex flex-wrap gap-1.5">
                {t.campaigns.map((c) => (
                  <button
                    key={c}
                    onClick={() => setTarget(c)}
                    className="rounded-full border border-gray-200 bg-gray-50 px-2.5 py-0.5 text-[10px] font-semibold text-gray-500 transition-colors hover:border-amber-300 hover:text-amber-700"
                  >
                    {c}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="flex items-center gap-2 pt-1">
          {a && (
            <Btn kind="danger" small disabled={busy} onClick={() => commit("none")}>
              Clear assignment
            </Btn>
          )}
          <div className="ml-auto flex gap-2">
            <Btn onClick={props.onClose}>Cancel</Btn>
            <Btn kind="primary" disabled={busy || !target.trim()} onClick={() => commit(kind, target)}>
              {busy ? "Saving…" : "Save routing"}
            </Btn>
          </div>
        </div>
      </div>
    </Modal>
  );
}

/* -------------------------- edit / release modals -------------------------- */

function EditNumberModal(props: { number: HubNumber; onClose: () => void; onSaved: () => void; say: Say }) {
  const [name, setName] = useState(props.number.friendly_name || "");
  const [notes, setNotes] = useState(props.number.notes || "");
  return (
    <Modal title={`Edit ${fmtPhone(props.number.phone_number)}`} onClose={props.onClose}>
      <div className="space-y-3">
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Friendly name</span>
          <Input value={name} onChange={setName} wide placeholder="e.g. Jackson MS pool" />
        </label>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Notes (CRM-only)</span>
          <Input value={notes} onChange={setNotes} wide placeholder="What this number is for" />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn
            kind="primary"
            onClick={() =>
              patchNumber(props.number.sid, { friendly_name: name, notes })
                .then(props.onSaved)
                .catch((e) => props.say(String(e.message || e), "err"))
            }
          >
            Save
          </Btn>
        </div>
      </div>
    </Modal>
  );
}

function ReleaseModal(props: { number: HubNumber; onClose: () => void; onReleased: () => void; say: Say }) {
  const [confirm, setConfirm] = useState("");
  const match = confirm.replace(/\D/g, "").slice(-10) === last10(props.number.phone_number);
  return (
    <Modal title="Release number" onClose={props.onClose}>
      <div className="space-y-3">
        <p className="text-xs leading-relaxed text-gray-600">
          Releasing <span className="font-mono font-semibold">{fmtPhone(props.number.phone_number)}</span> gives it
          back to Twilio <span className="font-semibold text-rose-600">permanently</span>. Inbound calls and texts to
          it will stop, and you may not be able to get it back.
        </p>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Type the number to confirm</span>
          <Input value={confirm} onChange={setConfirm} wide mono placeholder={fmtPhone(props.number.phone_number)} />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn
            kind="danger"
            disabled={!match}
            onClick={() =>
              releaseNumber(props.number.sid, confirm)
                .then(props.onReleased)
                .catch((e) => props.say(String(e.message || e), "err"))
            }
          >
            Release permanently
          </Btn>
        </div>
      </div>
    </Modal>
  );
}

/* ------------------------------- numbers hub ------------------------------- */

type Segment = "all" | "unassigned" | "flagged" | "unwired";
const SEGMENTS: [Segment, string][] = [
  ["all", "All"], ["unassigned", "Unassigned"], ["flagged", "Flagged"], ["unwired", "Unwired"],
];

export function NumbersHubPage({ say, onBuy }: { say: Say; onBuy: () => void }) {
  const [numbers, setNumbers] = useState<HubNumber[] | null>(null);
  const [tele, setTele] = useState<Record<string, NumberTelemetry> | null>(null);
  const [insights, setInsights] = useState<Record<string, NumberInsights>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [seg, setSeg] = useState<Segment>("all");
  const [busy, setBusy] = useState<"" | "costs" | "trust">("");
  const [editing, setEditing] = useState<HubNumber | null>(null);
  const [releasing, setReleasing] = useState<HubNumber | null>(null);
  const [assigning, setAssigning] = useState<HubNumber | null>(null);
  const [targets, setTargets] = useState<AssignTargets | null>(null);

  const load = useCallback(() => {
    fetchNumbersOverview().then((d) => setNumbers(d.numbers)).catch((e) => say(String(e.message || e), "err"));
    fetchNumbersTelemetry().then((d) => setTele(d.telemetry)).catch(() => {});
  }, [say]);
  useEffect(load, [load]);
  useEffect(() => { fetchAssignTargets().then(setTargets).catch(() => {}); }, []);

  const toggle = (sid: string) => {
    const next = expanded === sid ? null : sid;
    setExpanded(next);
    if (next && !insights[next]) {
      fetchNumberInsights(next).then((d) => setInsights((m) => ({ ...m, [next]: d }))).catch(() => {});
    }
  };

  const fleet = useMemo(() => {
    if (!numbers) return null;
    const lease = numbers.reduce((s, n) => s + (n.monthly_cost ?? 0), 0);
    const usage = numbers.reduce((s, n) => s + (n.usage_30d || 0), 0);
    let dials = 0, connected = 0;
    if (tele) {
      for (const n of numbers) {
        const t = tele[last10(n.phone_number)];
        if (t) { dials += t.dials; connected += t.connected; }
      }
    }
    return {
      lease, usage, dials, connected,
      wired: numbers.filter((n) => n.wired_to_crm).length,
      flagged: numbers.filter((n) => n.trust?.spam_flagged).length,
      a2p: numbers.find((n) => n.trust?.a2p_brand)?.trust?.a2p_brand ?? null,
      a2pCamps: numbers.filter((n) => n.trust?.a2p_campaign).length,
      synced: numbers.map((n) => n.costs_synced_at).filter(Boolean).sort().pop() ?? null,
    };
  }, [numbers, tele]);

  const visible = useMemo(() => {
    if (!numbers) return null;
    const needle = q.trim().toLowerCase();
    return numbers.filter((n) => {
      if (seg === "unassigned" && n.assignment) return false;
      if (seg === "flagged" && !n.trust?.spam_flagged) return false;
      if (seg === "unwired" && n.wired_to_crm) return false;
      if (!needle) return true;
      return [n.phone_number, n.friendly_name, n.notes, n.locality, n.region, n.assignment?.target]
        .some((v) => (v || "").toLowerCase().includes(needle));
    });
  }, [numbers, q, seg]);

  const runSync = () => {
    setBusy("costs");
    syncNumberCosts()
      .then((r) => { say(`Usage re-synced — ${r.calls} calls, ${r.messages} messages since ${r.since}`); load(); })
      .catch((e) => say(String(e.message || e), "err"))
      .finally(() => setBusy(""));
  };
  const runTrust = () => {
    setBusy("trust");
    refreshTrust()
      .then((r) => {
        say(r.errors.length ? `Trust refreshed with warnings: ${r.errors[0]}` : `Trust status refreshed for ${r.checked} numbers`);
        load();
      })
      .catch((e) => say(String(e.message || e), "err"))
      .finally(() => setBusy(""));
  };

  const flag = (n: HubNumber, flagged: boolean) =>
    putSpamFlag(n.sid, flagged)
      .then(() => { say(flagged ? `${fmtPhone(n.phone_number)} marked spam-labeled` : "Spam flag cleared"); load(); })
      .catch((e) => say(String(e.message || e), "err"));

  const wire = (n: HubNumber) =>
    patchNumber(n.sid, { wire_to_crm: true })
      .then(() => { say("Webhooks pointed at the CRM"); load(); })
      .catch((e) => say(String(e.message || e), "err"));

  return (
    <>
      {/* fleet strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <StatTile
          label="Numbers"
          value={numbers ? numbers.length : "…"}
          sub={numbers ? `${fleet?.wired ?? 0} wired to CRM inbound` : undefined}
          accent={!!fleet?.flagged && <Chip tone="rose">{fleet.flagged} flagged</Chip>}
        />
        <StatTile label="Monthly lease" value={usd(fleet?.lease)} sub="fixed recurring, Twilio list price" />
        <StatTile
          label="30-day usage"
          value={usd(fleet?.usage)}
          sub={fleet?.synced ? `voice + SMS actuals · synced ${timeAgo(fleet.synced)}` : "voice + SMS actuals — run a sync"}
        />
        <StatTile
          label="Fleet answer rate"
          value={fleet?.dials ? `${Math.round((100 * fleet.connected) / fleet.dials)}%` : "—"}
          sub={fleet?.dials ? `${fleet.connected.toLocaleString()} connects / ${fleet.dials.toLocaleString()} dials (30d)` : "no outbound dials in window"}
        />
        <StatTile
          label="A2P 10DLC"
          value={
            fleet?.a2p
              ? <span className={trustTone(fleet.a2p) === "emerald" ? "text-emerald-600" : "text-amber-600"}>{fleet.a2p.toLowerCase()}</span>
              : "none"
          }
          sub={fleet?.a2p ? `brand · ${fleet.a2pCamps} number${fleet.a2pCamps === 1 ? "" : "s"} on a campaign` : "brand not registered yet"}
        />
      </div>

      {/* controls */}
      <div className="flex flex-wrap items-center gap-2">
        <Input value={q} onChange={setQ} placeholder="Search number, name, market, target…" />
        <div className="flex overflow-hidden rounded-lg border border-gray-200 bg-white">
          {SEGMENTS.map(([k, label]) => (
            <button
              key={k}
              onClick={() => setSeg(k)}
              className={`px-3 py-2 text-[11px] font-semibold transition-colors ${
                seg === k ? "bg-gray-900 text-white" : "text-gray-500 hover:bg-gray-50"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-2">
          <Btn onClick={runSync} disabled={busy !== ""} title="Re-walk Twilio call/message records into the per-number cost cache">
            {busy === "costs" ? "Syncing…" : "Sync usage"}
          </Btn>
          <Btn onClick={runTrust} disabled={busy !== ""} title="Re-pull SHAKEN/CNAM/A2P registration status from Trust Hub">
            {busy === "trust" ? "Refreshing…" : "Refresh trust"}
          </Btn>
          <Btn kind="primary" onClick={onBuy}>+ Buy a Number</Btn>
        </div>
      </div>

      {/* inventory */}
      <Card
        title={`Inventory ${visible ? `· ${visible.length}${numbers && visible.length !== numbers.length ? ` of ${numbers.length}` : ""}` : ""}`}
        hint="Health and messaging figures come from the CRM's own 30-day call/SMS logs; trust from Twilio's registration APIs"
        pad={false}
      >
        {!visible ? (
          <Empty>Loading…</Empty>
        ) : visible.length === 0 ? (
          <Empty>
            <div>
              <p className="mb-1 font-semibold text-gray-500">{q || seg !== "all" ? "Nothing matches" : "No numbers yet"}</p>
              <p>{q || seg !== "all" ? "Try clearing the search or segment." : "Buy your first number to activate calling and texting."}</p>
            </div>
          </Empty>
        ) : (
          <table className="w-full text-xs">
            <thead className="border-b border-gray-100 bg-gray-50/60">
              <tr>
                <Th>Number</Th>
                <Th>Allocation</Th>
                <Th>Voice health</Th>
                <Th>Messaging</Th>
                <Th>Trust &amp; E911</Th>
                <Th right>30d cost</Th>
                <Th>Routing</Th>
                <Th right />
              </tr>
            </thead>
            <tbody>
              {visible.map((n) => {
                const t = tele?.[last10(n.phone_number)];
                const open = expanded === n.sid;
                const aTone = answerTone(t?.answer_pct ?? null);
                const dTone = deliveredTone(t?.delivered_pct ?? null);
                return (
                  <Fragment key={n.sid}>
                    <tr
                      onClick={() => toggle(n.sid)}
                      className={`cursor-pointer border-b transition-colors ${open ? "border-transparent bg-gray-50/70" : "border-gray-50 hover:bg-gray-50/50"}`}
                    >
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-[13px] font-semibold tnum text-gray-900">{fmtPhone(n.phone_number)}</span>
                          {n.is_default_caller_id && <Chip tone="blue">default</Chip>}
                          {n.trust?.spam_flagged && <Chip tone="rose">flagged</Chip>}
                        </div>
                        <div className="mt-0.5 text-[11px] text-gray-400">
                          {[n.friendly_name, [n.locality, n.region].filter(Boolean).join(", ")].filter(Boolean).join(" · ") || "—"}
                        </div>
                      </td>
                      <td className="px-4 py-3"><AllocationChip a={n.assignment} /></td>
                      <td className="px-4 py-3">
                        {t?.dials ? (
                          <>
                            <div className="flex items-center gap-2">
                              <Meter pct={t.answer_pct} tone={aTone} />
                              <span className="font-mono text-[11px] font-semibold tnum text-gray-800">{t.answer_pct}%</span>
                            </div>
                            <div className="mt-1 text-[10px] text-gray-400">
                              ACD {fmtDur(t.acd_secs)} · {t.dials.toLocaleString()} dials
                              {t.silent_pct != null && t.silent_pct >= 15 && (
                                <span className="text-rose-500"> · {t.silent_pct}% silent</span>
                              )}
                            </div>
                          </>
                        ) : (
                          <span className="text-[11px] text-gray-300">no outbound in 30d</span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {t?.sms_sent ? (
                          <>
                            <div className="flex items-center gap-2">
                              <Meter pct={t.delivered_pct} tone={dTone} />
                              <span className="font-mono text-[11px] font-semibold tnum text-gray-800">{t.delivered_pct}%</span>
                            </div>
                            <div className="mt-1 text-[10px] text-gray-400">
                              {t.stop_pct != null && t.stop_pct > 0 ? `${t.stop_pct}% STOP` : "no opt-outs"}
                              {t.sms_filtered > 0 && <span className={t.sms_filtered >= 10 ? "text-rose-500" : ""}> · {t.sms_filtered} filtered</span>}
                            </div>
                          </>
                        ) : (
                          <span className="text-[11px] text-gray-300">no SMS in 30d</span>
                        )}
                      </td>
                      <td className="px-4 py-3"><TrustCell n={n} /></td>
                      <td className="px-4 py-3 text-right">
                        <div className="font-mono text-[12px] font-semibold tnum text-gray-900">{usd(n.usage_30d)}</div>
                        <div className="mt-0.5 text-[10px] text-gray-400">+{usd(n.monthly_cost)}/mo</div>
                      </td>
                      <td className="px-4 py-3">
                        {n.wired_to_crm ? (
                          <Chip tone="green">● CRM inbound</Chip>
                        ) : (
                          <Chip tone="amber">unwired</Chip>
                        )}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <span className={`inline-block text-gray-300 transition-transform ${open ? "rotate-180" : ""}`}>▾</span>
                      </td>
                    </tr>
                    {open && (
                      <tr className="border-b border-gray-100 bg-gray-50/70">
                        <td colSpan={8} className="px-5 pb-5 pt-1">
                          <NumberDrawer
                            n={n}
                            t={t}
                            ins={insights[n.sid] ?? null}
                            onEdit={() => setEditing(n)}
                            onRelease={() => setReleasing(n)}
                            onAssign={() => setAssigning(n)}
                            onWire={() => wire(n)}
                            onFlag={(v) => flag(n, v)}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        )}
      </Card>

      {editing && (
        <EditNumberModal
          number={editing}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); say("Number updated"); load(); }}
          say={say}
        />
      )}
      {releasing && (
        <ReleaseModal
          number={releasing}
          onClose={() => setReleasing(null)}
          onReleased={() => { setReleasing(null); say(`Released ${fmtPhone(releasing.phone_number)}`); load(); }}
          say={say}
        />
      )}
      {assigning && (
        <AssignModal
          number={assigning}
          targets={targets}
          onClose={() => setAssigning(null)}
          onSaved={() => { setAssigning(null); say("Routing updated"); load(); }}
          say={say}
        />
      )}
    </>
  );
}

function NumberDrawer(props: {
  n: HubNumber;
  t: NumberTelemetry | undefined;
  ins: NumberInsights | null;
  onEdit: () => void;
  onRelease: () => void;
  onAssign: () => void;
  onWire: () => void;
  onFlag: (v: boolean) => void;
}) {
  const { n, t, ins } = props;
  const activity = (ins?.series ?? []).map((s) => ({ day: s.day, v: s.calls + s.sms }));
  const spend = (ins?.series ?? []).map((s) => ({ day: s.day, v: s.cost }));
  return (
    <div className="grid gap-4 lg:grid-cols-[1.15fr_1fr]">
      {/* left: operational config */}
      <div className="space-y-3">
        <div className="rounded-xl border border-gray-200 bg-white p-4">
          <p className="mb-2.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">Operational webhook targets</p>
          {([["Voice", n.voice_url], ["SMS", n.sms_url]] as const).map(([k, url]) => (
            <div key={k} className="mb-2 flex items-center gap-2 last:mb-0">
              <span className="w-10 shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-400">{k}</span>
              {url ? (
                <>
                  <code className="min-w-0 flex-1 truncate rounded-md bg-gray-50 px-2 py-1 font-mono text-[10px] text-gray-600" title={url}>{url}</code>
                  <CopyBtn text={url} />
                </>
              ) : (
                <span className="text-[11px] text-gray-300">not set — traffic is dropped</span>
              )}
            </div>
          ))}
          <div className="mt-3 flex items-center gap-2 border-t border-gray-100 pt-3">
            <span className="w-10 shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-400">E911</span>
            <span className={`text-[11px] font-semibold ${n.emergency_status === "Active" ? "text-emerald-600" : "text-gray-400"}`}>
              {n.emergency_status || "unknown"}
            </span>
            {n.emergency_address_sid && (
              <>
                <code className="truncate rounded-md bg-gray-50 px-2 py-1 font-mono text-[10px] text-gray-500">{n.emergency_address_sid}</code>
                <CopyBtn text={n.emergency_address_sid} />
              </>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-gray-200 bg-white p-4">
          <div className="flex items-center justify-between">
            <p className="text-[10px] font-bold uppercase tracking-wider text-gray-400">Allocation</p>
            <Btn small onClick={props.onAssign}>{n.assignment ? "Reassign" : "Assign"}</Btn>
          </div>
          <div className="mt-2 flex items-center gap-2">
            <AllocationChip a={n.assignment} />
            {n.assignment?.updated_at && (
              <span className="text-[10px] text-gray-400">
                set {timeAgo(n.assignment.updated_at)}{n.assignment.assigned_by ? ` by ${n.assignment.assigned_by.split("@")[0]}` : ""}
              </span>
            )}
          </div>
          {!!n.assigned_agents.length && (
            <p className="mt-2 text-[10px] text-gray-400">
              Outbound caller ID for: {n.assigned_agents.map((a) => a.split("@")[0]).join(", ")}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Btn small onClick={props.onEdit}>Edit name / notes</Btn>
          {!n.wired_to_crm && <Btn small onClick={props.onWire}>Wire to CRM</Btn>}
          <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-gray-200 bg-white px-2.5 py-1">
            <Toggle on={!!n.trust?.spam_flagged} onChange={props.onFlag} />
            <span className="text-[10px] font-semibold text-gray-500">Carrier spam label (manual flag)</span>
          </label>
          <div className="ml-auto">
            <Btn small kind="danger" onClick={props.onRelease}>Release</Btn>
          </div>
        </div>
      </div>

      {/* right: telemetry drill-down */}
      <div className="space-y-3">
        <div className="rounded-xl border border-gray-200 bg-white p-4">
          <div className="flex items-baseline justify-between">
            <p className="text-[10px] font-bold uppercase tracking-wider text-gray-400">30-day activity (calls + SMS)</p>
            {t && (
              <span className="font-mono text-[10px] tnum text-gray-400">
                {t.inbound_calls} inbound · {t.sms_in} texts in
              </span>
            )}
          </div>
          <Sparkline series={activity} />
          <div className="mt-1 flex items-baseline justify-between border-t border-gray-100 pt-2">
            <p className="text-[10px] font-bold uppercase tracking-wider text-gray-400">Daily spend</p>
            <span className="font-mono text-[10px] tnum text-gray-400">{usd(n.usage_30d)} total</span>
          </div>
          <Sparkline series={spend} unit="usd" stroke="#059669" />
        </div>

        <div className="rounded-xl border border-gray-200 bg-white p-4">
          <p className="mb-2.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">SMS delivery failures (carrier error codes)</p>
          <ErrorBars rows={ins?.sms_errors ?? []} />
        </div>

        <div className="rounded-xl border border-gray-200 bg-white p-4">
          <p className="mb-2 text-[10px] font-bold uppercase tracking-wider text-gray-400">Recent calls</p>
          {ins?.recent_calls.length ? (
            <div className="space-y-1.5">
              {ins.recent_calls.slice(0, 5).map((c, i) => (
                <div key={i} className="flex items-center gap-2 text-[11px]">
                  <span className={`w-4 shrink-0 text-center font-bold ${c.direction === "inbound" ? "text-blue-500" : "text-gray-400"}`}>
                    {c.direction === "inbound" ? "↓" : "↑"}
                  </span>
                  <span className="w-28 shrink-0 font-mono tnum text-gray-700">
                    {fmtPhone(c.direction === "inbound" ? c.from_phone : c.to_phone)}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-gray-400">
                    {c.status}{c.answered_by ? ` · ${c.answered_by.replace("_", " ")}` : ""}{c.agent ? ` · ${c.agent}` : ""}
                  </span>
                  <span className="shrink-0 font-mono text-[10px] tnum text-gray-500">{fmtDur(c.duration_secs)}</span>
                  <span className="w-14 shrink-0 text-right text-[10px] text-gray-300">{timeAgo(c.created_at)}</span>
                </div>
              ))}
            </div>
          ) : (
            <p className="py-1 text-[11px] text-gray-300">{ins ? "No calls logged for this number yet." : "Loading…"}</p>
          )}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------- buy numbers ------------------------------- */

const CAPS: [keyof CapFilters, string][] = [["voice", "Voice"], ["sms", "SMS"], ["mms", "MMS"], ["fax", "Fax"]];
type CapFilters = { voice: boolean; sms: boolean; mms: boolean; fax: boolean };

export function BuyNumbersPage({ say, onDone }: { say: Say; onDone: () => void }) {
  const [areaCode, setAreaCode] = useState("");
  const [contains, setContains] = useState("");
  const [type, setType] = useState<"local" | "tollfree" | "mobile">("local");
  const [caps, setCaps] = useState<CapFilters>({ voice: true, sms: true, mms: false, fax: false });
  const [results, setResults] = useState<AvailableNumber[] | null>(null);
  const [priceNote, setPriceNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [buying, setBuying] = useState<AvailableNumber | null>(null);

  const search = () => {
    setBusy(true);
    searchAvailable({ area_code: areaCode, contains, number_type: type, ...caps })
      .then((d) => { setResults(d.numbers); setPriceNote(d.price_note); })
      .catch((e) => say(String(e.message || e), "err"))
      .finally(() => setBusy(false));
  };

  return (
    <>
      <Card title="Search available numbers" hint="Searching is free — buying charges the live Twilio account">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block">
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Area code</span>
            <Input value={areaCode} onChange={setAreaCode} mono placeholder="662" onEnter={search} />
          </label>
          <label className="block">
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Contains (digits/letters — vanity)</span>
            <Input value={contains} onChange={setContains} mono placeholder="e.g. 360 or SELL" onEnter={search} />
          </label>
          <div>
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Type</span>
            <div className="flex overflow-hidden rounded-lg border border-gray-200">
              {(["local", "tollfree", "mobile"] as const).map((tp) => (
                <button
                  key={tp}
                  onClick={() => setType(tp)}
                  className={`px-3 py-2 text-[11px] font-semibold transition-colors ${
                    type === tp ? "bg-gray-900 text-white" : "bg-white text-gray-500 hover:bg-gray-50"
                  }`}
                >
                  {tp === "local" ? "Local" : tp === "tollfree" ? "Toll-free" : "Mobile"}
                </button>
              ))}
            </div>
          </div>
          <div>
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Must support</span>
            <div className="flex gap-1.5">
              {CAPS.map(([k, label]) => (
                <button
                  key={k}
                  onClick={() => setCaps((c) => ({ ...c, [k]: !c[k] }))}
                  className={`rounded-full border px-2.5 py-1.5 text-[10px] font-bold transition-colors ${
                    caps[k]
                      ? "border-blue-200 bg-blue-50 text-blue-700"
                      : "border-gray-200 bg-white text-gray-400 hover:text-gray-600"
                  }`}
                >
                  {caps[k] ? "✓ " : ""}{label}
                </button>
              ))}
            </div>
          </div>
          <Btn kind="primary" onClick={search} disabled={busy}>
            {busy ? "Searching…" : "Search"}
          </Btn>
          {priceNote && <span className="pb-2 text-[11px] text-gray-400">{priceNote}</span>}
        </div>
      </Card>

      {results && (
        <Card title={`Available · ${results.length}`} pad={false}>
          {results.length === 0 ? (
            <Empty>No matches — try a nearby area code or fewer capability filters.</Empty>
          ) : (
            <table className="w-full text-xs">
              <thead className="border-b border-gray-100 bg-gray-50/60">
                <tr>
                  <Th>Number</Th>
                  <Th>Market</Th>
                  <Th>Capabilities</Th>
                  <Th right />
                </tr>
              </thead>
              <tbody>
                {results.map((n) => (
                  <tr key={n.phone_number} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                    <td className="px-4 py-3 font-mono text-[13px] font-semibold tnum text-gray-900">
                      {fmtPhone(n.phone_number)}
                    </td>
                    <td className="px-4 py-3 text-gray-500">
                      {[n.locality, n.region].filter(Boolean).join(", ") || "—"}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex gap-1">
                        {Object.entries(n.capabilities)
                          .filter(([, v]) => v)
                          .map(([k]) => (
                            <Chip key={k} tone="gray">{k.toUpperCase()}</Chip>
                          ))}
                      </div>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Btn small kind="primary" onClick={() => setBuying(n)}>Buy</Btn>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      )}

      {buying && (
        <BuyConfirmModal
          number={buying}
          onClose={() => setBuying(null)}
          onBought={(msg) => { setBuying(null); say(msg); onDone(); }}
          say={say}
        />
      )}
    </>
  );
}

function BuyConfirmModal(props: {
  number: AvailableNumber;
  onClose: () => void;
  onBought: (msg: string) => void;
  say: Say;
}) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Modal title={`Buy ${fmtPhone(props.number.phone_number)}`} onClose={props.onClose}>
      <div className="space-y-3">
        <p className="text-xs leading-relaxed text-gray-600">
          This purchases the number on the <span className="font-semibold">live Twilio account</span> (recurring
          monthly charge), wires its inbound call + SMS webhooks to the CRM automatically, and records its market
          ({[props.number.locality, props.number.region].filter(Boolean).join(", ") || "unknown"}) in the inventory.
        </p>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Friendly name (optional)</span>
          <Input value={name} onChange={setName} wide placeholder="e.g. Oxford MS pool" />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn
            kind="primary"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              buyNumber(props.number.phone_number, name || undefined, {
                locality: props.number.locality, region: props.number.region,
              })
                .then((r) => props.onBought(`Purchased ${fmtPhone(r.phone_number)}${r.wired_to_crm ? " — inbound wired to the CRM" : ""}`))
                .catch((e) => { setBusy(false); props.say(String(e.message || e), "err"); });
            }}
          >
            {busy ? "Purchasing…" : "Confirm purchase"}
          </Btn>
        </div>
      </div>
    </Modal>
  );
}

/* ------------------------------ assign & route ----------------------------- */

export function AssignNumbersPage({ say }: { say: Say }) {
  const [numbers, setNumbers] = useState<HubNumber[] | null>(null);
  const [targets, setTargets] = useState<AssignTargets | null>(null);
  const [assigning, setAssigning] = useState<HubNumber | null>(null);

  const load = useCallback(() => {
    fetchNumbersOverview().then((d) => setNumbers(d.numbers)).catch((e) => say(String(e.message || e), "err"));
    fetchAssignTargets().then(setTargets).catch(() => {});
  }, [say]);
  useEffect(load, [load]);

  const behavior = (a: NumberAssignment | null): string => {
    if (!a) return "Rings the whole opted-in team";
    if (a.kind === "agent") {
      const who = targets?.agents.find((x) => x.email.toLowerCase() === a.target.toLowerCase());
      return `Rings ${who?.name ?? a.target} only`;
    }
    if (a.kind === "department") {
      const cnt = targets?.agents.filter((x) => (x.department || "") === a.target).length ?? 0;
      return `Rings ${a.target}${cnt ? ` (${cnt} agent${cnt === 1 ? "" : "s"})` : ""}`;
    }
    return "Rings the whole team · tagged for campaign ROI";
  };

  const clear = (n: HubNumber) =>
    putAssignment(n.sid, "none")
      .then(() => { say(`${fmtPhone(n.phone_number)} back to whole-team routing`); load(); })
      .catch((e) => say(String(e.message || e), "err"));

  const grouped = useMemo(() => {
    if (!numbers) return null;
    return [...numbers].sort((a, b) => Number(!!a.assignment) - Number(!!b.assignment));
  }, [numbers]);

  return (
    <>
      <Card title="CRM-owned routing" hint="How assignment works under the hood">
        <div className="grid gap-3 text-[11px] leading-relaxed text-gray-500 md:grid-cols-3">
          <div>
            <span className="mb-1 flex items-center gap-1.5 font-bold text-gray-800"><Chip tone="violet">agent</Chip> Personnel</span>
            Inbound calls ring that agent's browser only — their own dedicated line, even if they opted out of the
            general pool. Outbound caller-ID assignment stays on the Users page.
          </div>
          <div>
            <span className="mb-1 flex items-center gap-1.5 font-bold text-gray-800"><Chip tone="blue">dept</Chip> Departments</span>
            Inbound rings the department's opted-in members (Acquisitions, Disposition, Transaction Coordination). An
            empty department falls back to the whole team — a caller never dead-ends.
          </div>
          <div>
            <span className="mb-1 flex items-center gap-1.5 font-bold text-gray-800"><Chip tone="amber">camp</Chip> Campaigns</span>
            A free-text tracking label for ROI attribution. Routing is unchanged. Webhooks always stay pointed at the
            CRM — assignment never re-targets them, so inbound keeps flowing through compliance and the inbox.
          </div>
        </div>
      </Card>

      <Card title={`Numbers ${grouped ? `· ${grouped.length}` : ""}`} pad={false}>
        {!grouped ? (
          <Empty>Loading…</Empty>
        ) : (
          <table className="w-full text-xs">
            <thead className="border-b border-gray-100 bg-gray-50/60">
              <tr>
                <Th>Number</Th>
                <Th>Allocation</Th>
                <Th>Inbound behavior</Th>
                <Th right />
              </tr>
            </thead>
            <tbody>
              {grouped.map((n) => (
                <tr key={n.sid} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                  <td className="px-4 py-3">
                    <span className="font-mono text-[13px] font-semibold tnum text-gray-900">{fmtPhone(n.phone_number)}</span>
                    <div className="mt-0.5 text-[11px] text-gray-400">
                      {[n.friendly_name, [n.locality, n.region].filter(Boolean).join(", ")].filter(Boolean).join(" · ") || "—"}
                    </div>
                  </td>
                  <td className="px-4 py-3"><AllocationChip a={n.assignment} /></td>
                  <td className="px-4 py-3 text-gray-500">{behavior(n.assignment)}</td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex justify-end gap-1.5">
                      <Btn small onClick={() => setAssigning(n)}>{n.assignment ? "Reassign" : "Assign"}</Btn>
                      {n.assignment && <Btn small kind="danger" onClick={() => clear(n)}>Clear</Btn>}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {assigning && (
        <AssignModal
          number={assigning}
          targets={targets}
          onClose={() => setAssigning(null)}
          onSaved={() => { setAssigning(null); say("Routing updated"); load(); }}
          say={say}
        />
      )}
    </>
  );
}
