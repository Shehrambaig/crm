import { useEffect, useRef, useState, type DragEvent } from "react";
import { fetchMe, fetchStrategies, fetchTeamMembers, type Strategy, type TeamMember, type User } from "./api";
import { tempMeta } from "./lib";
import { searchLeads, type LeadsResult } from "./leadsData";
import { PANEL, CARD, Ic, I, cx, Section, FacetList, Radios, BUCKET_LABEL, BUCKET_DOT } from "./leadsPage";
import { StrategyManager } from "./strategy";
import { PlaylistsTab, PlansTab } from "./playlistsTab";
import { ScheduleTab } from "./scheduleTab";
import {
  CardMenu, COLOR, colorOf, customGroups, field, Modal, NEW_GROUP, ScopePicker, scopeLabel, sectionize, UNGROUPED,
} from "./libraryKit";
import {
  fetchAgendas, saveAgenda, deleteAgenda, previewCount, fetchPlaylists, fetchPlans,
  emptyFilter, filterToQuery, activeFilterCount,
  type Agenda, type AgendaFilter, type AgendaColor, type AgendaPlan, type Playlist,
} from "./agendas";

/* ============================================================================
 * Manage Agendas — the authoring layer, four tabs (v2 layered model):
 *   Filters          pure saved lead filters (the building blocks)
 *   Dialing Patterns cadence + voicemail + texting templates (StrategyManager)
 *   Playlists        ordered filters + ONE dialing pattern = a runnable list
 *   Agendas          ordered playlists, assignable to users (the rep's day)
 * UI copy says "filter/pattern/playlist/agenda"; code + API keep the original
 * Agenda naming (crm.agendas = filters, crm.dial_strategies = patterns).
 * ========================================================================== */

// Preview-only roster (names mirror the stub leads' owners) so the tabs are
// drivable under ?agendasui with no backend; real mode uses /api/team/members.
const DEMO_MEMBERS: TeamMember[] = [
  { name: "Tony Reyes", email: "tony@360homeoffers.com" },
  { name: "Oscar Armando", email: "oscar@360homeoffers.com" },
  { name: "Libet Wright", email: "libet@360homeoffers.com" },
  { name: "Erikson Diaz", email: "erikson@360homeoffers.com" },
  { name: "Walter Ortega", email: "walter@360homeoffers.com" },
];
const isAgendasPreview = () => typeof location !== "undefined" && new URLSearchParams(location.search).has("agendasui");
const DEMO_ME: User = { name: "You", email: "you@360homeoffers.com", is_manager: true };
// Preview-only strategies (ids match the seeded playlists) so cards/builders show real cadence.
const DEMO_STRATEGIES: Strategy[] = [
  { id: 1, name: "Twice + VM + text", max_attempts: 2, delay_min_sec: 60, delay_max_sec: 300, sms_enabled: true, sms_template_id: null, sms_template_title: null, is_default: true, sms_before_call: false, sms_before_delay_sec: 10, vm_recording_id: 1, parallel_lines: 1, caller_numbers: [] },
  { id: 2, name: "Single touch", max_attempts: 1, delay_min_sec: 30, delay_max_sec: 90, sms_enabled: false, sms_template_id: null, sms_template_title: null, is_default: false, sms_before_call: false, sms_before_delay_sec: 10, vm_recording_id: null, parallel_lines: 1, caller_numbers: [] },
];

const ATT_LABEL: Record<string, string> = { none: "Never called", "1-3": "1–3 attempts", "4+": "4+ attempts" };
const CON_LABEL: Record<string, string> = { "7d": "≤ 7d contacted", "30d": "≤ 30d contacted", never: "Never contacted" };

/** Human-readable chips describing a saved filter. */
function filterChips(f: AgendaFilter): string[] {
  const out: string[] = [];
  if (f.q) out.push(`“${f.q}”`);
  f.temps.forEach((t) => out.push(tempMeta(t).label));
  f.statuses.forEach((s) => out.push(s));
  f.buckets.forEach((b) => out.push(BUCKET_LABEL[b] || b));
  f.states.forEach((s) => out.push(s));
  f.sources.forEach((s) => out.push(s));
  f.assigned.forEach((a) => out.push(a));
  if (f.attempts !== "any") out.push(ATT_LABEL[f.attempts]);
  if (f.contacted !== "any") out.push(CON_LABEL[f.contacted]);
  return out;
}

type FilterDim = "statuses" | "temps" | "states" | "sources" | "buckets" | "assigned";

/* ------------------------------------------------------------- grouping -- */
type GroupBy = "custom" | "temp" | "agent" | "creator";
const GROUP_BY: [GroupBy, string][] = [
  ["custom", "Group"], ["temp", "Temperature"], ["agent", "Targeted agent"], ["creator", "Created by"],
];
const UNGROUPED_LABEL: Record<GroupBy, string> = {
  custom: "Ungrouped", temp: "Any temperature", agent: "Any agent", creator: "Team",
};

function groupOf(a: Agenda, mode: GroupBy): string {
  if (mode === "custom") return a.group_name || UNGROUPED;
  if (mode === "temp") {
    const t = a.filter?.temps || [];
    return t.length === 0 ? UNGROUPED : t.length === 1 ? tempMeta(t[0]).label : "Mixed temperatures";
  }
  if (mode === "agent") {
    const t = a.filter?.assigned || [];
    return t.length === 0 ? UNGROUPED : t.length === 1 ? t[0] : "Multiple agents";
  }
  return a.created_by || UNGROUPED;
}

/* ================================================================= FILTER RAIL */
/* The exact faceted rail from the Leads page, bound to a filter draft. */
function FilterRail(props: {
  filter: AgendaFilter;
  res: LeadsResult | null;
  patch: (p: Partial<AgendaFilter>) => void;
  toggle: (dim: FilterDim) => (v: string) => void;
}) {
  const { filter: qy, res, patch, toggle } = props;
  return (
    <aside className={cx(CARD, "scroll flex w-[250px] shrink-0 flex-col overflow-y-auto")}>
      <div className="flex items-center gap-2 px-4 pb-1 pt-3.5">
        <Ic d={I.filter} s={13} />
        <span className="flex-1 text-[11px] font-bold uppercase tracking-wider text-gray-400">Who this filter calls</span>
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
          options={(res?.facets.temps || []).slice().sort((a, b) => {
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
        <Radios options={[["any", "Any"], ["none", "Never called"], ["1-3", "1 – 3 attempts"], ["4+", "4+ attempts"]]} value={qy.attempts} onChange={(v) => patch({ attempts: v })} />
      </Section>
      <Section title="Last contacted" active={qy.contacted !== "any" ? 1 : 0} onClear={() => patch({ contacted: "any" })}>
        <Radios options={[["any", "Any time"], ["7d", "Within 7 days"], ["30d", "Within 30 days"], ["never", "Never"]]} value={qy.contacted} onChange={(v) => patch({ contacted: v })} />
      </Section>
    </aside>
  );
}

/* ============================================================ FILTER BUILDER */
function AgendaBuilder(props: {
  initial?: Agenda | null;
  groups: string[];
  members: TeamMember[];
  me: User | null;
  /** duplicate mode — prefilled from `initial` but always saves as a NEW filter */
  asCopy?: boolean;
  onClose: () => void;
  onSaved: (a: Agenda) => void;
}) {
  const { initial } = props;
  const [name, setName] = useState(initial?.name || "");
  const [group, setGroup] = useState(initial?.group_name || "");
  const [assignees, setAssignees] = useState<string[]>(initial?.assignees || []);
  const [filter, setFilter] = useState<AgendaFilter>(initial ? { ...emptyFilter(), ...initial.filter } : emptyFilter());
  const [color, setColor] = useState<AgendaColor>((initial?.color as AgendaColor) || "violet");
  const [res, setRes] = useState<LeadsResult | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);

  useEffect(() => {
    const id = ++seq.current;
    const t = setTimeout(() => {
      searchLeads(filterToQuery(filter))
        .then((r) => { if (seq.current === id) setRes(r); })
        .catch(() => {});
    }, filter.q ? 250 : 0);
    return () => clearTimeout(t);
  }, [filter]);

  const patch = (p: Partial<AgendaFilter>) => setFilter((f) => ({ ...f, ...p }));
  const toggle = (dim: FilterDim) => (v: string) =>
    patch({ [dim]: filter[dim].includes(v) ? filter[dim].filter((x) => x !== v) : [...filter[dim], v] } as Partial<AgendaFilter>);

  const count = res?.total ?? null;
  const nFilters = activeFilterCount(filter);

  const save = async () => {
    setBusy(true);
    try {
      const a = await saveAgenda({
        id: props.asCopy ? undefined : initial?.id,
        name: name.trim() || "Untitled filter",
        filter, color,
        strategy_id: initial?.strategy_id ?? null,
        group_name: group.trim() || null,
        assignees,
      });
      props.onSaved(a);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal onClose={props.onClose} className="max-w-5xl">
      {/* header */}
      <div className="flex items-center gap-3 border-b border-gray-100 px-6 py-4">
        <span className={cx("h-8 w-1.5 rounded-full", colorOf(color).bar)} />
        <div>
          <h2 className="text-[17px] font-bold text-gray-900">{props.asCopy ? "Duplicate filter" : initial ? "Edit filter" : "New filter"}</h2>
          <p className="text-[12px] text-gray-400">A saved lead filter — the building block for playlists.</p>
        </div>
        <button onClick={props.onClose} className="ml-auto grid h-9 w-9 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
          <Ic d={I.x} s={15} sw={2} />
        </button>
      </div>

      {/* body: rail + meta */}
      <div className="flex min-h-0 flex-1 gap-4 overflow-hidden bg-gray-50/60 p-4">
        <FilterRail filter={filter} res={res} patch={patch} toggle={toggle} />

        <div className="scroll flex min-w-0 flex-1 flex-col gap-4 overflow-y-auto">
          {/* live match preview */}
          <div className={cx("flex items-center gap-4 rounded-2xl border p-5", colorOf(color).border, colorOf(color).soft)}>
            <div>
              <div className="flex items-baseline gap-2">
                <span className={cx("text-[34px] font-extrabold leading-none tnum tracking-tight", colorOf(color).text)}>{count == null ? "—" : count.toLocaleString()}</span>
                <span className="text-[13px] font-semibold text-gray-500">leads match</span>
              </div>
              <p className="mt-1 text-[12px] text-gray-400">
                {nFilters === 0 ? "No filters yet — this would call every open lead." : `${nFilters} filter${nFilters === 1 ? "" : "s"} · out of ${(res?.universe || 0).toLocaleString()} open leads`}
              </p>
            </div>
            <div className="ml-auto flex max-w-[280px] flex-wrap justify-end gap-1.5">
              {filterChips(filter).slice(0, 8).map((c, i) => (
                <span key={i} className="rounded-full bg-white/80 px-2 py-0.5 text-[11px] font-semibold text-gray-600 ring-1 ring-black/5">{c}</span>
              ))}
              {filterChips(filter).length === 0 && <span className="text-[12px] text-gray-400">Pick filters on the left →</span>}
            </div>
          </div>

          {/* name */}
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Filter name</label>
            <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. ULTRA · never called" className={field} />
          </div>

          {/* group */}
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Group — optional</label>
            <input value={group} onChange={(e) => setGroup(e.target.value)} placeholder="e.g. Morning push" list="agenda-group-options" className={field} />
            <datalist id="agenda-group-options">
              {props.groups.map((g) => <option key={g} value={g} />)}
            </datalist>
            <p className="mt-1.5 text-[12px] text-gray-400">Pick an existing group or type a new name. You can also drag cards between groups in the library.</p>
          </div>

          {/* color */}
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Calendar color</label>
            {/* padded so the selected swatch's ring-offset halo doesn't collide with the labels */}
            <div className="flex flex-wrap gap-2.5 px-2 py-2.5">
              {(Object.keys(COLOR) as AgendaColor[]).map((c) => (
                <button
                  key={c}
                  onClick={() => setColor(c)}
                  aria-label={c}
                  className={cx("h-7 w-7 rounded-full transition-transform", COLOR[c].swatch, color === c ? "scale-110 ring-2 ring-gray-900 ring-offset-2" : "hover:scale-105")}
                />
              ))}
            </div>
          </div>

          {/* visibility */}
          {props.me?.is_manager ? (
            <ScopePicker members={props.members} value={assignees} onChange={setAssignees} />
          ) : (
            <p className="text-[12px] text-gray-400">Personal filter — only you see it.</p>
          )}
        </div>
      </div>

      {/* footer */}
      <div className="flex items-center gap-2 border-t border-gray-100 px-6 py-3.5">
        <p className="text-[12px] text-gray-400">Saved filters stay here until you delete them.</p>
        <div className="ml-auto flex gap-2">
          <button onClick={props.onClose} className="rounded-full border border-gray-200 bg-white px-4 py-2 text-[13px] font-semibold text-gray-600 hover:bg-gray-50">Cancel</button>
          <button onClick={save} disabled={busy || !name.trim()} className="rounded-full bg-gray-900 px-5 py-2 text-[13px] font-semibold text-white shadow-sm hover:bg-black disabled:cursor-not-allowed disabled:opacity-40">
            {busy ? "Saving…" : initial && !props.asCopy ? "Save changes" : "Create filter"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

/* ============================================================ FILTER LIBRARY */
function AgendaCard(props: {
  agenda: Agenda;
  groups: string[];
  onEdit: () => void;
  onDelete: () => void;
  onDuplicate: () => void;
  onRename: (name: string) => void;
  onMove: (group: string | null) => void;
  draggable: boolean;
  dragging: boolean;
  onDragState: (id: number | null) => void;
}) {
  const { agenda: a } = props;
  const c = colorOf(a.color);
  const [count, setCount] = useState<number | null>(null);
  const [menu, setMenu] = useState(false);
  const [ren, setRen] = useState<string | null>(null);
  const commitRename = () => {
    if (ren != null) { props.onRename(ren); setRen(null); }
  };
  useEffect(() => {
    let alive = true;
    previewCount(a.filter).then((n) => alive && setCount(n)).catch(() => {});
    return () => { alive = false; };
  }, [a.filter]);
  const chips = filterChips(a.filter);
  return (
    <div
      draggable={props.draggable && ren == null}
      onDragStart={(e) => { e.dataTransfer.setData("text/plain", String(a.id)); e.dataTransfer.effectAllowed = "move"; props.onDragState(a.id); }}
      onDragEnd={() => props.onDragState(null)}
      title={props.draggable ? "Drag to another group" : undefined}
      className={cx(
        "group relative flex flex-col rounded-2xl border border-gray-200/80 bg-white shadow-sm transition-shadow hover:shadow-md",
        props.draggable && "cursor-grab active:cursor-grabbing",
        props.dragging && "opacity-40",
      )}
    >
      <span className={cx("absolute left-0 top-0 h-full w-1 rounded-l-2xl", c.bar)} />
      <div className="flex items-start gap-2 px-5 pt-4">
        <div className="min-w-0 flex-1">
          {ren == null ? (
            <h3 onDoubleClick={() => setRen(a.name)} className="truncate text-[15px] font-bold text-gray-900">{a.name}</h3>
          ) : (
            <input
              autoFocus
              value={ren}
              onChange={(e) => setRen(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") commitRename(); if (e.key === "Escape") setRen(null); }}
              onBlur={commitRename}
              className="w-full rounded-lg border border-gray-300 px-2 py-0.5 text-[14px] font-bold text-gray-900 outline-none focus:border-gray-900/50"
            />
          )}
          <p className="mt-0.5 text-[12px] text-gray-400">
            {count == null ? "counting…" : <><span className="font-bold text-gray-700 tnum">{count.toLocaleString()}</span> leads today</>}
          </p>
        </div>
        <div className={cx("flex shrink-0 items-center gap-1 transition-opacity", menu ? "opacity-100" : "opacity-0 group-hover:opacity-100")}>
          <button onClick={props.onEdit} title="Edit" className="grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
            <Ic d={<path d="M4 20h4L18.5 9.5a2.12 2.12 0 0 0-3-3L5 17v3zM13.5 6.5l3 3" />} s={14} />
          </button>
          <button onClick={() => setMenu((m) => !m)} title="More" className={cx("grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700", menu && "bg-gray-100 text-gray-700")}>
            <Ic d={<path d="M5 12h.01M12 12h.01M19 12h.01" />} s={16} sw={3} />
          </button>
        </div>
      </div>
      {menu && (
        <CardMenu
          groups={props.groups}
          current={a.group_name || null}
          onEdit={() => { setMenu(false); props.onEdit(); }}
          onDuplicate={() => { setMenu(false); props.onDuplicate(); }}
          onRename={() => { setMenu(false); setRen(a.name); }}
          onMove={(g) => { setMenu(false); props.onMove(g); }}
          onDelete={() => { setMenu(false); props.onDelete(); }}
          onClose={() => setMenu(false)}
        />
      )}
      <div className="flex flex-wrap gap-1.5 px-5 py-3">
        {chips.length ? chips.slice(0, 6).map((ch, i) => (
          <span key={i} className={cx("rounded-full px-2 py-0.5 text-[11px] font-semibold", c.soft, c.text)}>{ch}</span>
        )) : <span className="text-[12px] text-gray-400">Every open lead</span>}
        {chips.length > 6 && <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-semibold text-gray-500">+{chips.length - 6}</span>}
      </div>
      <div className="mt-auto flex items-center gap-1.5 border-t border-gray-100 px-5 py-2.5">
        <Ic d={I.filter} s={12} />
        <span className="truncate text-[12px] font-medium text-gray-500">{scopeLabel(a.assignees)}</span>
        {a.created_by && <span className="ml-auto truncate text-[11px] text-gray-400">by {a.created_by}</span>}
      </div>
    </div>
  );
}

function AgendaLibrary(props: {
  agendas: Agenda[];
  members: TeamMember[];
  me: User | null;
  onChange: () => void;
}) {
  const [editing, setEditing] = useState<Agenda | null | "new">(null);
  const [dupOf, setDupOf] = useState<Agenda | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [dragId, setDragId] = useState<number | null>(null);
  const [dragOver, setDragOver] = useState<string | null>(null);
  const [groupBy, setGroupBy] = useState<GroupBy>(() => {
    const v = typeof localStorage !== "undefined" ? localStorage.getItem("crm.agendas.groupby") : null;
    return GROUP_BY.some(([k]) => k === v) ? (v as GroupBy) : "custom";
  });
  const pickGroupBy = (g: GroupBy) => {
    setGroupBy(g);
    try { localStorage.setItem("crm.agendas.groupby", g); } catch { /* private mode */ }
  };

  const groups = customGroups(props.agendas);
  const sections = sectionize(props.agendas, (a) => groupOf(a, groupBy));
  const canDrag = groupBy === "custom";
  // No custom groups yet → the old flat grid (a lone "Ungrouped" header is noise).
  const flat = canDrag && sections.length === 1 && sections[0][0] === UNGROUPED;

  const del = async (a: Agenda) => {
    if (!confirm(`Delete the “${a.name}” filter?`)) return;
    await deleteAgenda(a.id);
    props.onChange();
  };
  const moveTo = async (a: Agenda, g: string | null) => {
    if ((a.group_name || null) === g) return;
    await saveAgenda({ ...a, group_name: g });
    props.onChange();
  };
  const renameTo = async (a: Agenda, name: string) => {
    const n = name.trim();
    if (!n || n === a.name) return;
    await saveAgenda({ ...a, name: n });
    props.onChange();
  };

  const dropInto = (key: string) => (e: DragEvent) => {
    e.preventDefault();
    const id = Number(e.dataTransfer.getData("text/plain"));
    setDragOver(null); setDragId(null);
    const a = props.agendas.find((x) => x.id === id);
    if (!a) return;
    if (key === NEW_GROUP) {
      const g = prompt("New group name");
      if (g && g.trim()) moveTo(a, g.trim());
      return;
    }
    moveTo(a, key === UNGROUPED ? null : key);
  };
  const dropHandlers = (key: string) => canDrag ? {
    onDragOver: (e: DragEvent) => { if (dragId == null) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (dragOver !== key) setDragOver(key); },
    onDragLeave: (e: DragEvent) => { if (!(e.currentTarget as Node).contains(e.relatedTarget as Node)) setDragOver((k) => (k === key ? null : k)); },
    onDrop: dropInto(key),
  } : {};

  const toggle = (key: string) =>
    setCollapsed((s) => { const n = new Set(s); const k = `${groupBy}:${key}`; if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const isCollapsed = (key: string) => collapsed.has(`${groupBy}:${key}`);

  const card = (a: Agenda) => (
    <AgendaCard
      key={a.id}
      agenda={a}
      groups={groups}
      onEdit={() => setEditing(a)}
      onDelete={() => del(a)}
      onDuplicate={() => setDupOf(a)}
      onRename={(n) => renameTo(a, n)}
      onMove={(g) => moveTo(a, g)}
      draggable={canDrag}
      dragging={dragId === a.id}
      onDragState={setDragId}
    />
  );
  const ghostTile = (
    <button
      onClick={() => setEditing("new")}
      className="grid min-h-[150px] place-items-center rounded-2xl border-2 border-dashed border-gray-200 text-gray-400 transition-colors hover:border-gray-400 hover:text-gray-600"
    >
      <span className="flex flex-col items-center gap-1.5">
        <span className="grid h-10 w-10 place-items-center rounded-full bg-gray-100"><Ic d={I.plus} s={18} sw={2.2} /></span>
        <span className="text-[13px] font-semibold">New filter</span>
      </span>
    </button>
  );

  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto p-1">
      <div className="mb-2 flex items-center gap-2 px-1">
        <p className="text-[12px] text-gray-400">The building blocks — playlists pick from these.</p>
        <div className="ml-auto flex items-center gap-2">
          <select
            value={groupBy}
            onChange={(e) => pickGroupBy(e.target.value as GroupBy)}
            title="How the library is grouped — drag between groups needs 'Group'"
            className="cursor-pointer rounded-full border border-white bg-white/70 px-3 py-2 text-[12px] font-semibold text-gray-600 shadow-[0_1px_2px_rgba(16,24,40,0.05)] outline-none hover:bg-white"
          >
            {GROUP_BY.map(([k, label]) => <option key={k} value={k}>Group by: {label}</option>)}
          </select>
          <button onClick={() => setEditing("new")} className="inline-flex items-center gap-1.5 rounded-full bg-gray-900 px-4 py-2 text-[12.5px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(16,24,40,0.5)] hover:bg-black">
            <Ic d={I.plus} s={13} sw={2.2} /> New filter
          </button>
        </div>
      </div>

      {props.agendas.length === 0 ? (
        <div className="grid h-[60%] place-items-center">
          <div className="text-center">
            <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-gray-100 text-gray-400"><Ic d={I.filter} s={22} /></span>
            <p className="text-[14px] font-semibold text-gray-700">No saved filters yet</p>
            <p className="mt-1 text-[12px] text-gray-400">A saved lead filter is the building block for playlists and agendas.</p>
            <button onClick={() => setEditing("new")} className="mt-4 rounded-full bg-gray-900 px-4 py-2 text-[13px] font-semibold text-white hover:bg-black">Create your first filter</button>
          </div>
        </div>
      ) : flat ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {sections[0][1].map(card)}
          {ghostTile}
        </div>
      ) : (
        <>
          {sections.map(([key, list]) => (
            <section
              key={key}
              {...dropHandlers(key)}
              className={cx("mb-4 rounded-2xl p-2 transition-colors", dragOver === key ? "bg-gray-900/[0.04] ring-2 ring-gray-900/25" : "ring-1 ring-transparent")}
            >
              <button onClick={() => toggle(key)} className="mb-2.5 flex w-full items-center gap-2 px-1 text-left">
                <span className={cx("grid place-items-center text-gray-400 transition-transform", !isCollapsed(key) && "rotate-90")}>
                  <Ic d={I.chevR} s={12} sw={2.6} />
                </span>
                <span className="text-[12px] font-bold uppercase tracking-wider text-gray-500">
                  {key === UNGROUPED ? UNGROUPED_LABEL[groupBy] : key}
                </span>
                <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-semibold text-gray-500 tnum">{list.length}</span>
              </button>
              {!isCollapsed(key) && (
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">{list.map(card)}</div>
              )}
            </section>
          ))}
          <div className="grid grid-cols-1 gap-4 px-2 sm:grid-cols-2 xl:grid-cols-3">{ghostTile}</div>
        </>
      )}
      {/* mid-drag target for a brand-new group (also the only target while the library is still flat) */}
      {canDrag && dragId != null && props.agendas.length > 0 && (
        <div
          onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (dragOver !== NEW_GROUP) setDragOver(NEW_GROUP); }}
          onDragLeave={(e) => { if (!(e.currentTarget as Node).contains(e.relatedTarget as Node)) setDragOver((k) => (k === NEW_GROUP ? null : k)); }}
          onDrop={dropInto(NEW_GROUP)}
          className={cx(
            "mt-4 grid h-20 place-items-center rounded-2xl border-2 border-dashed text-[12.5px] font-semibold transition-colors",
            dragOver === NEW_GROUP ? "border-gray-900 bg-gray-900/5 text-gray-900" : "border-gray-300 text-gray-400",
          )}
        >
          Drop here to create a new group
        </div>
      )}
      {(editing !== null || dupOf) && (
        <AgendaBuilder
          initial={dupOf ? { ...dupOf, name: `${dupOf.name} (copy)` } : editing === "new" ? null : editing}
          asCopy={!!dupOf}
          groups={groups}
          members={props.members}
          me={props.me}
          onClose={() => { setEditing(null); setDupOf(null); }}
          onSaved={() => { setEditing(null); setDupOf(null); props.onChange(); }}
        />
      )}
    </div>
  );
}

/* ================================================================= SHELL */
type View = "library" | "dialing" | "playlists" | "plans" | "schedule";
const VIEWS: [View, string][] = [
  ["library", "Filters"], ["dialing", "Dialing Patterns"], ["playlists", "Playlists"], ["plans", "Agendas"],
  ["schedule", "Assigned Agendas"],
];
const VIEW_DESC: Record<View, string> = {
  library: "Saved lead filters — the building blocks.",
  dialing: "Call cadence, voicemail drops and texting templates.",
  playlists: "Ordered filters + one dialing pattern = a runnable list.",
  plans: "String playlists into a day plan and assign it to the team.",
  schedule: "Who's assigned which agenda each day of the week.",
};

export function ManageAgendasPage() {
  const [view, setView] = useState<View>("library");
  const [agendas, setAgendas] = useState<Agenda[]>([]);
  const [playlists, setPlaylists] = useState<Playlist[]>([]);
  const [plans, setPlans] = useState<AgendaPlan[]>([]);
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [members, setMembers] = useState<TeamMember[]>([]);
  const [me, setMe] = useState<User | null>(null);

  const loadAgendas = () => fetchAgendas().then(setAgendas).catch(() => {});
  const loadPlaylists = () => fetchPlaylists().then(setPlaylists).catch(() => {});
  const loadPlans = () => fetchPlans().then(setPlans).catch(() => {});
  useEffect(() => {
    loadAgendas();
    loadPlaylists();
    loadPlans();
    // In the standalone preview the real /api/* calls have no backend and hang, so
    // seed the roster + strategies + identity synchronously instead of awaiting.
    if (isAgendasPreview()) {
      setMembers(DEMO_MEMBERS);
      setStrategies(DEMO_STRATEGIES);
      setMe(DEMO_ME);
      return;
    }
    fetchStrategies().then(setStrategies).catch(() => {});
    fetchTeamMembers().then(setMembers).catch(() => {});
    fetchMe().then(setMe).catch(() => {});
  }, []);
  // Self-heal: a transient backend blip during mount must not permanently hide
  // the manager-only controls (ScopePicker) or empty the roster — retry until
  // identity + roster are in.
  useEffect(() => {
    if (isAgendasPreview() || (me && members.length)) return;
    const t = setInterval(() => {
      if (!me) fetchMe().then((u) => u && setMe(u)).catch(() => {});
      if (!members.length) fetchTeamMembers().then((m) => m.length && setMembers(m)).catch(() => {});
      if (!strategies.length) fetchStrategies().then((s) => s.length && setStrategies(s)).catch(() => {});
    }, 5000);
    return () => clearInterval(t);
  }, [me, members.length, strategies.length]);

  return (
    <div className={cx(PANEL, "mx-4 mb-4 mt-1 flex min-h-0 flex-1 flex-col gap-2.5 p-3")}>
      {/* sub-nav */}
      <div className="flex items-center gap-2 px-1">
        <div className="flex items-center gap-1 rounded-full border border-white bg-white/60 p-1 shadow-[0_1px_2px_rgba(16,24,40,0.05)]">
          {VIEWS.map(([k, label]) => (
            <button
              key={k}
              onClick={() => setView(k)}
              className={cx("rounded-full px-4 py-1.5 text-[13px] font-semibold transition-colors", view === k ? "bg-gray-900 text-white shadow-sm" : "text-gray-500 hover:text-gray-900")}
            >
              {label}
              <span className={cx("ml-1.5 text-[11px] tnum", view === k ? "text-white/50" : "text-gray-400")}>
                {k === "library" ? agendas.length : k === "dialing" ? strategies.length : k === "playlists" ? playlists.length : k === "plans" ? plans.length : members.length}
              </span>
            </button>
          ))}
        </div>
        <p className="hidden text-[12px] text-gray-400 md:block">{VIEW_DESC[view]}</p>
      </div>

      {view === "library" && <AgendaLibrary agendas={agendas} members={members} me={me} onChange={loadAgendas} />}
      {view === "dialing" && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <StrategyManager playlists={playlists} />
        </div>
      )}
      {view === "playlists" && (
        <PlaylistsTab playlists={playlists} filters={agendas} strategies={strategies} members={members} me={me} onChange={loadPlaylists} />
      )}
      {view === "plans" && (
        <PlansTab plans={plans} playlists={playlists} members={members} me={me} onChange={loadPlans} />
      )}
      {view === "schedule" && (
        <ScheduleTab plans={plans} playlists={playlists} members={members} me={me} />
      )}
    </div>
  );
}
