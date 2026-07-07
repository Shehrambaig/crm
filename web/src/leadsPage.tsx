import { useEffect, useRef, useState, type ReactNode } from "react";
import { createTask, fetchStrategies, fetchTeamMembers, type Lead, type Strategy, type TeamMember } from "./api";
import { tempMeta } from "./lib";
import {
  DEFAULT_QUERY,
  searchLeads,
  type LeadsQuery,
  type LeadsResult,
} from "./leadsData";

/* ============================================================================
 * Leads Database — the page where every synced Podio seller lead lands.
 * Apollo-style: filter rail (faceted, collapsible) · toolbar (view + bulk
 * actions on selection) · dense sortable table · pagination. Selections become
 * playlists that feed the Power Dialer.
 * ========================================================================== */

const Ic = ({ d, s = 15, sw = 1.8 }: { d: ReactNode; s?: number; sw?: number }) => (
  <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={sw} strokeLinecap="round" strokeLinejoin="round" className="block shrink-0">
    {d}
  </svg>
);
const I = {
  search: (<><circle cx="11" cy="11" r="7" /><path d="m20 20-3.2-3.2" /></>),
  chevD: <path d="m6 9 6 6 6-6" />,
  chevL: <path d="m15 6-6 6 6 6" />,
  chevR: <path d="m9 6 6 6-6 6" />,
  x: <path d="M6 6l12 12M18 6 6 18" />,
  bolt: <path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" />,
  plus: <path d="M12 5v14M5 12h14" />,
  export: (<><path d="M12 15V3m0 0 4 4m-4-4L8 7" /><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" /></>),
  phone: <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />,
  filter: <path d="M3 5h18l-7 8v6l-4-2v-4z" />,
  sortAsc: <path d="M12 5v14m0-14 4 4m-4-4-4 4" />,
  sortDesc: <path d="M12 19V5m0 14 4-4m-4 4-4-4" />,
  db: (<><ellipse cx="12" cy="5.5" rx="8" ry="3" /><path d="M4 5.5V12c0 1.7 3.6 3 8 3s8-1.3 8-3V5.5" /><path d="M4 12v6.5c0 1.7 3.6 3 8 3s8-1.3 8-3V12" /></>),
  check: <path d="M5 13l4 4L19 7" />,
};

const cx = (...xs: (string | false | null | undefined)[]) => xs.filter(Boolean).join(" ");

const fmtPhone = (p?: string | null) => {
  const d = (p || "").replace(/\D/g, "").replace(/^1/, "");
  return d.length === 10 ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : p || "—";
};
const money0 = (n?: number | null) => (n == null ? "—" : `$${Math.round(n).toLocaleString()}`);
const fmtDay = (iso?: string | null) => {
  if (!iso) return null;
  const d = new Date(iso + (iso.length === 10 ? "T00:00:00" : ""));
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
};

const BUCKET_LABEL: Record<string, string> = { past_due: "Past due", today: "Today", future: "Upcoming", none: "Unscheduled" };
const BUCKET_DOT: Record<string, string> = { past_due: "bg-red-500", today: "bg-amber-400", future: "bg-blue-400", none: "bg-gray-300" };

/* ------------------------------------------------------------------ rail -- */

function Section(props: { title: string; active?: number; onClear?: () => void; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(!!props.defaultOpen);
  return (
    <div className="border-b border-gray-100">
      <button onClick={() => setOpen((o) => !o)} className="flex w-full items-center gap-2 px-4 py-2.5 text-left">
        <span className="flex-1 text-[12px] font-semibold text-gray-800">{props.title}</span>
        {!!props.active && (
          <span
            role="button"
            tabIndex={0}
            onClick={(e) => { e.stopPropagation(); props.onClear?.(); }}
            onKeyDown={(e) => { if (e.key === "Enter") { e.stopPropagation(); props.onClear?.(); } }}
            className="group inline-flex items-center gap-1 rounded-full border border-blue-200 bg-blue-50 px-1.5 py-px text-[10px] font-bold text-blue-600 hover:border-blue-300"
            title="Clear"
          >
            {props.active}
            <Ic d={I.x} s={9} sw={2.4} />
          </span>
        )}
        <span className={cx("text-gray-400 transition-transform", open && "rotate-180")}>
          <Ic d={I.chevD} s={13} />
        </span>
      </button>
      {open && <div className="px-4 pb-3">{props.children}</div>}
    </div>
  );
}

function FacetList(props: {
  options: { value: string; count: number }[];
  selected: string[];
  onToggle: (v: string) => void;
  render?: (v: string) => ReactNode;
  max?: number;
}) {
  const [all, setAll] = useState(false);
  const max = props.max ?? 6;
  const shown = all ? props.options : props.options.slice(0, max);
  return (
    <div className="space-y-px">
      {shown.map((o) => {
        const on = props.selected.includes(o.value);
        return (
          <label key={o.value} className="group flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-[5px] hover:bg-gray-50">
            <span
              className={cx(
                "grid h-[15px] w-[15px] shrink-0 place-items-center rounded-[4px] border transition-colors",
                on ? "border-blue-600 bg-blue-600 text-white" : "border-gray-300 bg-white text-transparent group-hover:border-gray-400",
              )}
            >
              <Ic d={I.check} s={10} sw={3} />
            </span>
            <input type="checkbox" checked={on} onChange={() => props.onToggle(o.value)} className="sr-only" />
            <span className="min-w-0 flex-1 truncate text-[12px] text-gray-700">{props.render ? props.render(o.value) : o.value}</span>
            <span className="text-[10.5px] tabular-nums text-gray-400">{o.count.toLocaleString()}</span>
          </label>
        );
      })}
      {props.options.length > max && (
        <button onClick={() => setAll((a) => !a)} className="px-1.5 pt-1 text-[11px] font-semibold text-blue-600 hover:text-blue-700">
          {all ? "Show less" : `Show all ${props.options.length}`}
        </button>
      )}
    </div>
  );
}

function Radios<T extends string>(props: { options: [T, string][]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="space-y-px">
      {props.options.map(([v, label]) => (
        <label key={v} className="group flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-[5px] hover:bg-gray-50">
          <span className={cx("grid h-[15px] w-[15px] place-items-center rounded-full border transition-colors", props.value === v ? "border-blue-600" : "border-gray-300 group-hover:border-gray-400")}>
            {props.value === v && <span className="h-[7px] w-[7px] rounded-full bg-blue-600" />}
          </span>
          <input type="radio" checked={props.value === v} onChange={() => props.onChange(v)} className="sr-only" />
          <span className="text-[12px] text-gray-700">{label}</span>
        </label>
      ))}
    </div>
  );
}

/* --------------------------------------------------------------- toolbar -- */

function TBtn(props: { children: ReactNode; onClick?: () => void; primary?: boolean; disabled?: boolean; title?: string }) {
  return (
    <button
      onClick={props.onClick}
      disabled={props.disabled}
      title={props.title}
      className={cx(
        "inline-flex h-8 items-center gap-1.5 whitespace-nowrap rounded-lg border px-3 text-[12px] font-semibold transition-colors",
        props.primary
          ? "border-blue-600 bg-blue-600 text-white shadow-sm shadow-blue-600/20 hover:bg-blue-700"
          : "border-gray-200 bg-white text-gray-700 hover:border-gray-300 hover:bg-gray-50",
        props.disabled && "cursor-not-allowed opacity-45",
      )}
    >
      {props.children}
    </button>
  );
}

function TaskMenu(props: {
  count: number;
  onCreate: (name: string, strategyId: number | null, assignee: string) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [strategyId, setStrategyId] = useState<string>("");
  const [assignee, setAssignee] = useState("");
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [members, setMembers] = useState<TeamMember[]>([]);
  const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const suggested = `Call ${props.count} lead${props.count === 1 ? "" : "s"} — ${new Date().toLocaleDateString("en-US", { month: "short", day: "numeric" })}`;
  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);
  useEffect(() => {
    if (!open) { setName(""); setBusy(false); return; }
    fetchStrategies().then((ss) => {
      setStrategies(ss);
      setStrategyId((cur) => cur || String(ss.find((s) => s.is_default)?.id ?? ""));
    });
    fetchTeamMembers().then(setMembers);
  }, [open]);
  const field = "w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-[12px] text-gray-800 outline-none focus:border-emerald-400 focus:ring-2 focus:ring-emerald-100";
  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        className="inline-flex h-8 items-center gap-1.5 whitespace-nowrap rounded-lg border border-emerald-600 bg-emerald-600 px-3 text-[12px] font-semibold text-white shadow-sm shadow-emerald-600/20 transition-colors hover:bg-emerald-700"
      >
        <Ic d={I.check} s={13} sw={2.4} />
        Create a task
        <Ic d={I.chevD} s={12} />
      </button>
      {open && (
        <form
          className="absolute left-0 top-9 z-30 w-72 space-y-2.5 rounded-xl border border-gray-200 bg-white p-3 shadow-lg shadow-gray-900/5"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!assignee || busy) return;
            setBusy(true);
            const ok = await props.onCreate(name.trim() || suggested, strategyId ? Number(strategyId) : null, assignee);
            setBusy(false);
            if (ok) setOpen(false);
          }}
        >
          <div>
            <label className="mb-1 block text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Task name</label>
            <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder={suggested} className={field} />
          </div>
          <div>
            <label className="mb-1 block text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Strategy</label>
            <select value={strategyId} onChange={(e) => setStrategyId(e.target.value)} className={field}>
              <option value="">No strategy — agent dials manually</option>
              {strategies.map((s) => (
                <option key={s.id} value={s.id}>{s.name}{s.is_default ? " (default)" : ""}</option>
              ))}
            </select>
            <p className="mt-1 text-[10.5px] text-gray-400">Define new strategies in the Set Strategy tab.</p>
          </div>
          <div>
            <label className="mb-1 block text-[10.5px] font-bold uppercase tracking-wider text-gray-400">Assign to</label>
            <select required value={assignee} onChange={(e) => setAssignee(e.target.value)} className={field}>
              <option value="" disabled>Pick a team member…</option>
              {members.map((m) => (
                <option key={m.name} value={m.name}>{m.name}</option>
              ))}
            </select>
          </div>
          <button
            type="submit"
            disabled={!assignee || busy}
            className="w-full rounded-lg bg-emerald-600 py-1.5 text-[12px] font-semibold text-white transition-colors hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-45"
          >
            {busy ? "Creating…" : `Create task with ${props.count} lead${props.count === 1 ? "" : "s"}`}
          </button>
        </form>
      )}
    </div>
  );
}

/* ----------------------------------------------------------------- table -- */

interface Col {
  key: string;
  label: string;
  sortable?: boolean;
  align?: "right";
  w: string;
}
const COLS: Col[] = [
  { key: "name", label: "Seller", sortable: true, w: "min-w-[190px]" },
  { key: "property", label: "Property", w: "min-w-[200px]" },
  { key: "phone", label: "Phone", w: "w-[136px]" },
  { key: "temp", label: "Temp", sortable: true, w: "w-[86px]" },
  { key: "status", label: "Status", sortable: true, w: "w-[128px]" },
  { key: "follow_up", label: "Follow-up", sortable: true, w: "w-[112px]" },
  { key: "source", label: "Source", sortable: true, w: "w-[120px]" },
  { key: "attempts", label: "Att", sortable: true, align: "right", w: "w-[56px]" },
  { key: "asking", label: "Asking", sortable: true, align: "right", w: "w-[92px]" },
  { key: "mao", label: "MAO", sortable: true, align: "right", w: "w-[92px]" },
  { key: "last_contacted", label: "Contacted", sortable: true, w: "w-[104px]" },
];

function Row(props: {
  lead: Lead;
  checked: boolean;
  onCheck: (shift: boolean) => void;
  onOpen: () => void;
}) {
  const l = props.lead;
  const name = l.full_name || l.title || `#${l.podio_item_id}`;
  const tm = tempMeta(l.lead_temperature);
  const overdue = l.bucket === "past_due";
  return (
    <tr
      className={cx(
        "group cursor-pointer border-b border-gray-100 transition-colors",
        props.checked ? "bg-blue-50/50" : "hover:bg-gray-50/70",
      )}
      onClick={props.onOpen}
    >
      <td className="w-10 px-0 text-center" onClick={(e) => { e.stopPropagation(); props.onCheck((e as unknown as MouseEvent).shiftKey); }}>
        <span
          className={cx(
            "mx-auto grid h-[15px] w-[15px] place-items-center rounded-[4px] border transition-colors",
            props.checked
              ? "border-blue-600 bg-blue-600 text-white"
              : "border-gray-300 bg-white text-transparent hover:border-gray-400",
          )}
        >
          <Ic d={I.check} s={10} sw={3} />
        </span>
      </td>
      <td className="py-[9px] pr-3">
        <span className="block truncate text-[12.5px] font-semibold text-gray-900 group-hover:text-blue-700 group-hover:underline group-hover:decoration-blue-300 group-hover:underline-offset-2">
          {name}
        </span>
      </td>
      <td className="max-w-0 truncate pr-3 text-[12px] text-gray-500">{l.property_address?.formatted || "—"}</td>
      <td className="whitespace-nowrap pr-3 font-mono text-[11.5px] tabular-nums text-gray-600">{fmtPhone(l.phones?.[0])}</td>
      <td className="pr-3">
        <span className={cx("inline-flex items-center gap-1.5 rounded-full px-2 py-[3px] text-[10px] font-bold", tm.badge)}>
          <span className={cx("h-1.5 w-1.5 rounded-full", tm.dot)} />
          {tm.label}
        </span>
      </td>
      <td className="max-w-[200px] truncate pr-3 text-[12px] text-gray-700" title={l.lead_status || undefined}>
        {l.lead_status || "—"}
      </td>
      <td className="pr-3">
        {l.follow_up_date ? (
          <span className={cx("inline-flex items-center gap-1.5 text-[12px] tabular-nums", overdue ? "font-semibold text-red-600" : "text-gray-600")}>
            <span className={cx("h-1.5 w-1.5 rounded-full", BUCKET_DOT[l.bucket])} />
            {fmtDay(l.follow_up_date)}
          </span>
        ) : (
          <span className="text-[12px] text-gray-300">—</span>
        )}
      </td>
      <td className="truncate pr-3 text-[12px] text-gray-500">{l.lead_source || "—"}</td>
      <td className="pr-3 text-right text-[12px] tabular-nums text-gray-600">{l.attempt_count || 0}</td>
      <td className="pr-3 text-right text-[12px] tabular-nums text-gray-700">{money0(l.seller_asking)}</td>
      <td className="pr-3 text-right text-[12px] font-medium tabular-nums text-emerald-700">{money0(l.mao)}</td>
      <td className="pr-4 text-[12px] tabular-nums text-gray-500">{fmtDay(l.last_contacted) || <span className="text-gray-300">never</span>}</td>
    </tr>
  );
}

/* ------------------------------------------------------------------ page -- */

export function LeadsPage(props: { onOpenLead: (id: number) => void; onSendToDialer?: (leads: Lead[]) => void }) {
  const [qy, setQy] = useState<LeadsQuery>(DEFAULT_QUERY);
  const [res, setRes] = useState<LeadsResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sel, setSel] = useState<Map<number, Lead>>(new Map());
  const [toast, setToast] = useState<string | null>(null);
  const [railOpen, setRailOpen] = useState(() => localStorage.getItem("crm.leads.filterRail") !== "0");
  const seq = useRef(0);
  const lastIdx = useRef<number | null>(null);

  const toggleRail = () =>
    setRailOpen((o) => {
      localStorage.setItem("crm.leads.filterRail", o ? "0" : "1");
      return !o;
    });

  // DEV-ONLY screenshot harness: `?leadsui&sel=5` preselects N rows,
  // `&flt=hot` applies a canned filter — lets headless Chrome capture the
  // selection toolbar / filtered states without click scripting.
  useEffect(() => {
    if (!import.meta.env.DEV || !res) return;
    const p = new URLSearchParams(location.search);
    const n = +(p.get("sel") || 0);
    if (n > 0 && sel.size === 0) setSel(new Map(res.leads.slice(0, n).map((l) => [l.podio_item_id, l])));
    if (p.get("flt") === "hot" && !qy.temps.length) patch({ temps: ["Hot"], buckets: ["past_due", "today"] });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [res === null]);

  // Debounced fetch — text input waits 250ms, everything else fires immediately.
  useEffect(() => {
    const id = ++seq.current;
    setLoading(true);
    const t = setTimeout(() => {
      searchLeads(qy)
        .then((r) => { if (seq.current === id) { setRes(r); setError(null); } })
        .catch((e) => { if (seq.current === id) setError(String(e?.message || e)); })
        .finally(() => { if (seq.current === id) setLoading(false); });
    }, qy.q ? 250 : 0);
    return () => clearTimeout(t);
  }, [qy]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 2600);
    return () => clearTimeout(t);
  }, [toast]);

  const patch = (p: Partial<LeadsQuery>) => setQy((q) => ({ ...q, ...p, page: p.page ?? 1 }));
  const toggle = (dim: "statuses" | "temps" | "states" | "sources" | "buckets" | "assigned") => (v: string) =>
    patch({ [dim]: qy[dim].includes(v) ? qy[dim].filter((x) => x !== v) : [...qy[dim], v] });

  const activeFilters =
    qy.statuses.length + qy.temps.length + qy.states.length + qy.sources.length + qy.buckets.length + qy.assigned.length +
    (qy.attempts !== "any" ? 1 : 0) + (qy.contacted !== "any" ? 1 : 0) + (qy.q ? 1 : 0);

  const leads = res?.leads || [];
  const pageAllChecked = leads.length > 0 && leads.every((l) => sel.has(l.podio_item_id));

  const checkRow = (l: Lead, idx: number, shift: boolean) => {
    setSel((m) => {
      const n = new Map(m);
      // shift-click selects the whole range from the last clicked row
      if (shift && lastIdx.current !== null) {
        const [a, b] = [Math.min(lastIdx.current, idx), Math.max(lastIdx.current, idx)];
        for (let i = a; i <= b; i++) n.set(leads[i].podio_item_id, leads[i]);
      } else if (n.has(l.podio_item_id)) n.delete(l.podio_item_id);
      else n.set(l.podio_item_id, l);
      return n;
    });
    lastIdx.current = idx;
  };
  const checkPage = () =>
    setSel((m) => {
      const n = new Map(m);
      if (pageAllChecked) leads.forEach((l) => n.delete(l.podio_item_id));
      else leads.forEach((l) => n.set(l.podio_item_id, l));
      return n;
    });

  const sortBy = (col: string) =>
    patch({ sort: qy.sort === col ? `-${col}` : qy.sort === `-${col}` ? col : col === "name" || col === "status" || col === "source" ? col : `-${col}` });

  const exportCsv = () => {
    const rows = sel.size ? [...sel.values()] : leads;
    const esc = (s: unknown) => `"${String(s ?? "").replace(/"/g, '""')}"`;
    const csv = [
      ["Name", "Property", "Phone", "Temp", "Status", "Follow-up", "Source", "Attempts", "Asking", "MAO", "Last contacted"].join(","),
      ...rows.map((l) =>
        [
          esc(l.full_name || l.title), esc(l.property_address?.formatted), esc(l.phones?.[0]),
          esc(l.lead_temperature), esc(l.lead_status), esc(l.follow_up_date), esc(l.lead_source),
          l.attempt_count || 0, l.seller_asking || "", l.mao || "", esc(l.last_contacted),
        ].join(","),
      ),
    ].join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
    a.download = `leads-${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const pages = Math.max(1, Math.ceil((res?.total || 0) / qy.pageSize));
  const from = res && res.total > 0 ? (qy.page - 1) * qy.pageSize + 1 : 0;
  const to = res ? Math.min(qy.page * qy.pageSize, res.total) : 0;

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-gray-50/80">
      {/* ---------------------------------------------------------- toolbar */}
      <div className="flex h-[52px] shrink-0 items-center gap-2 border-b border-gray-200 bg-white px-4">
        {sel.size > 0 ? (
          <>
            <button
              onClick={() => setSel(new Map())}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-gray-900 bg-gray-900 px-3 text-[12px] font-semibold text-white hover:bg-black"
            >
              <Ic d={I.x} s={12} sw={2.4} />
              Clear {sel.size.toLocaleString()} selected
            </button>
            <div className="mx-1 h-5 w-px bg-gray-200" />
            <TaskMenu
              count={sel.size}
              onCreate={async (name, strategyId, assignee) => {
                const t = await createTask({ name, strategy_id: strategyId, assignee, lead_ids: [...sel.keys()] });
                if (!t) { setToast("Couldn’t create the task — try again"); return false; }
                setToast(`Task “${t.name}” assigned to ${t.assignee}`);
                setSel(new Map());
                return true;
              }}
            />
            <TBtn onClick={() => props.onSendToDialer?.([...sel.values()])}>
              <Ic d={I.phone} s={13} /> Send to Power Dialer
            </TBtn>
            <TBtn onClick={exportCsv}>
              <Ic d={I.export} s={13} /> Export
            </TBtn>
          </>
        ) : (
          <>
            <div className="relative">
              <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-400">
                <Ic d={I.search} s={13} />
              </span>
              <input
                value={qy.q}
                onChange={(e) => patch({ q: e.target.value })}
                placeholder="Search name, phone, address…"
                className="h-8 w-72 rounded-lg border border-gray-200 bg-gray-50/50 pl-8 pr-3 text-[12px] text-gray-800 outline-none transition-colors placeholder:text-gray-400 focus:border-blue-400 focus:bg-white focus:ring-2 focus:ring-blue-100"
              />
            </div>
            {activeFilters > 0 && (
              <button onClick={() => setQy({ ...DEFAULT_QUERY, sort: qy.sort, pageSize: qy.pageSize })} className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-[12px] font-semibold text-gray-500 hover:bg-gray-50 hover:text-gray-800">
                <Ic d={I.x} s={12} sw={2.2} /> Clear filters · {activeFilters}
              </button>
            )}
            <div className="flex-1" />
            <TBtn onClick={exportCsv} title="Export current page as CSV">
              <Ic d={I.export} s={13} /> Export
            </TBtn>
          </>
        )}
        {sel.size > 0 && <div className="flex-1" />}
        <span className="text-[11.5px] tabular-nums text-gray-400">
          {loading && !res ? "Loading…" : res ? `${res.total.toLocaleString()} of ${res.universe.toLocaleString()} leads` : ""}
        </span>
      </div>

      <div className="flex min-h-0 flex-1">
        {/* ------------------------------------------------------ filter rail */}
        {!railOpen && (
          <aside className="flex w-11 shrink-0 flex-col items-center border-r border-gray-200 bg-white pt-2.5">
            <button
              onClick={toggleRail}
              title="Show filters"
              className="relative grid h-8 w-8 place-items-center rounded-lg text-gray-500 transition-colors hover:bg-gray-50 hover:text-gray-800"
            >
              <Ic d={I.filter} s={14} />
              {activeFilters > 0 && (
                <span className="absolute -right-1 -top-1 grid h-4 min-w-4 place-items-center rounded-full bg-blue-600 px-1 text-[9px] font-bold text-white">
                  {activeFilters}
                </span>
              )}
            </button>
          </aside>
        )}
        {railOpen && (
        <aside className="flex w-[248px] shrink-0 flex-col overflow-y-auto border-r border-gray-200 bg-white">
          <div className="flex items-center gap-2 px-4 pb-1 pt-3.5">
            <Ic d={I.filter} s={13} />
            <span className="flex-1 text-[11px] font-bold uppercase tracking-wider text-gray-400">Filters</span>
            <button
              onClick={toggleRail}
              title="Collapse filters"
              className="grid h-6 w-6 place-items-center rounded-md text-gray-400 transition-colors hover:bg-gray-50 hover:text-gray-700"
            >
              <Ic d={I.chevL} s={13} />
            </button>
          </div>
          <Section title="Follow-up" defaultOpen active={qy.buckets.length} onClear={() => patch({ buckets: [] })}>
            <FacetList
              options={(res?.facets.buckets || []).slice().sort((a, b) => ["past_due", "today", "future", "none"].indexOf(a.value) - ["past_due", "today", "future", "none"].indexOf(b.value))}
              selected={qy.buckets}
              onToggle={toggle("buckets")}
              render={(v) => (
                <span className="inline-flex items-center gap-1.5">
                  <span className={cx("h-1.5 w-1.5 rounded-full", BUCKET_DOT[v])} />
                  {BUCKET_LABEL[v] || v}
                </span>
              )}
            />
          </Section>
          <Section title="Temperature" defaultOpen active={qy.temps.length} onClear={() => patch({ temps: [] })}>
            <FacetList
              options={(res?.facets.temps || [])
                .slice()
                .sort((a, b) => {
                  const ord = (v: string) => ["ULTRA", "HOT", "WARM", "COLD"].indexOf(v.toUpperCase());
                  return ord(a.value) - ord(b.value);
                })}
              selected={qy.temps}
              onToggle={toggle("temps")}
              render={(v) => {
                const m = tempMeta(v);
                return (
                  <span className="inline-flex items-center gap-1.5">
                    <span className={cx("h-1.5 w-1.5 rounded-full", m.dot)} />
                    {m.label}
                  </span>
                );
              }}
            />
          </Section>
          <Section title="Lead status" defaultOpen active={qy.statuses.length} onClear={() => patch({ statuses: [] })}>
            <FacetList options={res?.facets.statuses || []} selected={qy.statuses} onToggle={toggle("statuses")} />
          </Section>
          <Section title="Market" active={qy.states.length} onClear={() => patch({ states: [] })}>
            <FacetList options={res?.facets.states || []} selected={qy.states} onToggle={toggle("states")} />
          </Section>
          <Section title="Lead source" active={qy.sources.length} onClear={() => patch({ sources: [] })}>
            <FacetList options={res?.facets.sources || []} selected={qy.sources} onToggle={toggle("sources")} />
          </Section>
          <Section title="Assigned to" active={qy.assigned.length} onClear={() => patch({ assigned: [] })}>
            <FacetList options={res?.facets.assigned || []} selected={qy.assigned} onToggle={toggle("assigned")} />
          </Section>
          <Section title="Call attempts" active={qy.attempts !== "any" ? 1 : 0} onClear={() => patch({ attempts: "any" })}>
            <Radios
              options={[["any", "Any"], ["none", "Never called"], ["1-3", "1 – 3 attempts"], ["4+", "4+ attempts"]]}
              value={qy.attempts}
              onChange={(v) => patch({ attempts: v })}
            />
          </Section>
          <Section title="Last contacted" active={qy.contacted !== "any" ? 1 : 0} onClear={() => patch({ contacted: "any" })}>
            <Radios
              options={[["any", "Any time"], ["7d", "Within 7 days"], ["30d", "Within 30 days"], ["never", "Never"]]}
              value={qy.contacted}
              onChange={(v) => patch({ contacted: v })}
            />
          </Section>
          <div className="flex-1" />
          <div className="border-t border-gray-100 px-4 py-3 text-[10.5px] text-gray-400">Synced live from Podio</div>
        </aside>
        )}

        {/* ----------------------------------------------------------- table */}
        <div className="flex min-w-0 flex-1 flex-col">
          <div className={cx("scroll min-h-0 flex-1 overflow-auto transition-opacity", loading && res && "opacity-60")}>
            {error ? (
              <div className="grid h-full place-items-center">
                <div className="text-center">
                  <p className="text-[13px] font-semibold text-gray-700">Couldn’t load leads</p>
                  <p className="mt-1 text-[12px] text-gray-400">{error}</p>
                </div>
              </div>
            ) : res && res.total === 0 ? (
              <div className="grid h-full place-items-center">
                <div className="text-center">
                  <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-2xl bg-gray-100 text-gray-400">
                    <Ic d={I.db} s={22} />
                  </span>
                  <p className="text-[13px] font-semibold text-gray-700">No leads match these filters</p>
                  <p className="mt-1 text-[12px] text-gray-400">Loosen a filter or clear them to see all {res.universe.toLocaleString()} leads.</p>
                  <button onClick={() => setQy({ ...DEFAULT_QUERY, sort: qy.sort, pageSize: qy.pageSize })} className="mt-3 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-gray-700 hover:bg-gray-50">
                    Clear all filters
                  </button>
                </div>
              </div>
            ) : (
              <table className="w-full border-separate border-spacing-0">
                <thead className="sticky top-0 z-10">
                  <tr className="bg-gray-50/95 backdrop-blur">
                    <th className="w-10 border-b border-gray-200 px-0 py-0 text-center">
                      <span
                        role="checkbox"
                        aria-checked={pageAllChecked}
                        tabIndex={0}
                        onClick={checkPage}
                        onKeyDown={(e) => e.key === "Enter" && checkPage()}
                        className={cx(
                          "mx-auto grid h-[15px] w-[15px] cursor-pointer place-items-center rounded-[4px] border transition-colors",
                          pageAllChecked ? "border-blue-600 bg-blue-600 text-white" : "border-gray-300 bg-white text-transparent hover:border-gray-400",
                        )}
                      >
                        <Ic d={I.check} s={10} sw={3} />
                      </span>
                    </th>
                    {COLS.map((c) => {
                      const active = qy.sort === c.key || qy.sort === `-${c.key}`;
                      const desc = qy.sort === `-${c.key}`;
                      return (
                        <th
                          key={c.key}
                          onClick={c.sortable ? () => sortBy(c.key) : undefined}
                          className={cx(
                            "whitespace-nowrap border-b border-gray-200 py-2 pr-3 text-left text-[10.5px] font-bold uppercase tracking-wider",
                            c.w,
                            c.align === "right" && "text-right",
                            c.sortable ? "cursor-pointer select-none text-gray-500 hover:text-gray-800" : "text-gray-400",
                            active && "text-blue-600",
                          )}
                        >
                          <span className={cx("inline-flex items-center gap-1", c.align === "right" && "flex-row-reverse")}>
                            {c.label}
                            {active && <Ic d={desc ? I.sortDesc : I.sortAsc} s={11} sw={2.4} />}
                          </span>
                        </th>
                      );
                    })}
                  </tr>
                </thead>
                <tbody>
                  {(res ? leads : []).map((l, i) => (
                    <Row
                      key={l.podio_item_id}
                      lead={l}
                      checked={sel.has(l.podio_item_id)}
                      onCheck={(shift) => checkRow(l, i, shift)}
                      onOpen={() => props.onOpenLead(l.podio_item_id)}
                    />
                  ))}
                </tbody>
              </table>
            )}
          </div>

          {/* ------------------------------------------------------ pagination */}
          <div className="flex h-11 shrink-0 items-center gap-3 border-t border-gray-200 bg-white px-4">
            <label className="flex items-center gap-1.5 text-[11.5px] text-gray-400">
              Rows
              <select
                value={qy.pageSize}
                onChange={(e) => patch({ pageSize: +e.target.value })}
                className="rounded-md border border-gray-200 bg-white px-1.5 py-0.5 text-[11.5px] font-semibold text-gray-700 outline-none focus:border-blue-400"
              >
                {[25, 50, 100].map((n) => (
                  <option key={n} value={n}>{n}</option>
                ))}
              </select>
            </label>
            <div className="flex-1" />
            <span className="text-[11.5px] tabular-nums text-gray-500">
              {from.toLocaleString()}–{to.toLocaleString()} of {(res?.total || 0).toLocaleString()}
            </span>
            <div className="flex items-center gap-1">
              <button
                onClick={() => patch({ page: qy.page - 1 })}
                disabled={qy.page <= 1}
                className="grid h-7 w-7 place-items-center rounded-lg border border-gray-200 bg-white text-gray-500 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-35"
              >
                <Ic d={I.chevL} s={13} />
              </button>
              <span className="min-w-[52px] text-center text-[11.5px] tabular-nums text-gray-500">
                {qy.page} / {pages}
              </span>
              <button
                onClick={() => patch({ page: qy.page + 1 })}
                disabled={qy.page >= pages}
                className="grid h-7 w-7 place-items-center rounded-lg border border-gray-200 bg-white text-gray-500 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-35"
              >
                <Ic d={I.chevR} s={13} />
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* toast */}
      {toast && (
        <div className="pointer-events-none fixed bottom-6 left-1/2 z-50 -translate-x-1/2">
          <div className="flex items-center gap-2 rounded-xl border border-gray-800 bg-gray-900 px-4 py-2.5 text-[12.5px] font-semibold text-white shadow-lg">
            <span className="grid h-4.5 w-4.5 place-items-center text-emerald-400">
              <Ic d={I.check} s={14} sw={2.6} />
            </span>
            {toast}
          </div>
        </div>
      )}
    </div>
  );
}
