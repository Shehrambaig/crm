import { useEffect, useRef, useState, type DragEvent, type ReactNode } from "react";
import type { Strategy, TeamMember, User } from "./api";
import { cx, Ic, I } from "./leadsPage";
import {
  CardMenu, COLOR, colorOf, customGroups, field, Modal, NEW_GROUP, ScopePicker, scopeLabel, sectionize, UNGROUPED,
} from "./libraryKit";
import {
  deletePlan, deletePlaylist, previewPlaylist, savePlan, savePlaylist,
  type Agenda, type AgendaColor, type AgendaPlan, type Playlist,
} from "./agendas";

/* ============================================================================
 * Playlists & Agendas tabs (v2 layered model).
 * A playlist = ordered filters + ONE dialing pattern; an agenda = ordered
 * playlists, assignable to users. Same library UX as the Filters tab:
 * groups + drag-and-drop, ⋯ menu (duplicate / rename / move), scope picker.
 * ========================================================================== */

type PlGroupBy = "custom" | "pattern" | "creator";
const PL_GROUP_BY: [PlGroupBy, string][] = [["custom", "Group"], ["pattern", "Dialing pattern"], ["creator", "Created by"]];
const PL_UNGROUPED_LABEL: Record<PlGroupBy, string> = { custom: "Ungrouped", pattern: "Manual dialing", creator: "Team" };

function plGroupOf(p: Playlist, mode: PlGroupBy, strategies: Strategy[]): string {
  if (mode === "custom") return p.group_name || UNGROUPED;
  if (mode === "pattern") {
    const s = strategies.find((x) => x.id === p.strategy_id);
    return s ? s.name : UNGROUPED;
  }
  return p.created_by || UNGROUPED;
}

/* ===================================================== ORDERED PICKER (shared) */
/** Pick + order items by id: available list (click to add) and the chosen,
 * reorderable column. Used for a playlist's filters and an agenda's playlists.
 * `rowExtra` renders a second line inside each chosen row (the playlist
 * builder's per-filter pattern picker). */
function OrderedPicker(props: {
  all: { id: number; name: string; color?: string | null }[];
  value: number[];
  onChange: (ids: number[]) => void;
  addLabel: string;
  emptyHint: string;
  rowExtra?: (id: number) => ReactNode;
}) {
  const byId = new Map(props.all.map((x) => [x.id, x]));
  const move = (i: number, d: number) => {
    const n = [...props.value];
    const j = i + d;
    if (j < 0 || j >= n.length) return;
    [n[i], n[j]] = [n[j], n[i]];
    props.onChange(n);
  };
  const avail = props.all.filter((x) => !props.value.includes(x.id));
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <div className="rounded-xl border border-gray-200 bg-white p-2">
        <p className="px-1 pb-1 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">{props.addLabel}</p>
        <div className="scroll max-h-44 overflow-y-auto">
          {avail.length === 0 && <p className="px-1 py-1.5 text-[12px] text-gray-400">Everything's added.</p>}
          {avail.map((x) => (
            <button key={x.id} type="button" onClick={() => props.onChange([...props.value, x.id])} className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] font-medium text-gray-700 hover:bg-gray-50">
              <span className={cx("h-2 w-2 shrink-0 rounded-full", colorOf(x.color).dot)} />
              <span className="flex-1 truncate">{x.name}</span>
              <Ic d={I.plus} s={12} sw={2.4} />
            </button>
          ))}
        </div>
      </div>
      <div className="rounded-xl border border-gray-200 bg-gray-50/60 p-2">
        <p className="px-1 pb-1 text-[10.5px] font-bold uppercase tracking-wider text-gray-400">In order — top runs first</p>
        <div className="scroll max-h-44 overflow-y-auto">
          {props.value.length === 0 && <p className="px-1 py-1.5 text-[12px] text-gray-400">{props.emptyHint}</p>}
          {props.value.map((id, i) => {
            const x = byId.get(id);
            if (!x) return null;
            return (
              <div key={id} className="rounded-lg bg-white px-2 py-1.5 shadow-sm ring-1 ring-gray-100 [&+&]:mt-1">
                <div className="flex items-center gap-1.5">
                  <span className="w-4 text-center text-[11px] font-bold text-gray-400 tnum">{i + 1}</span>
                  <span className={cx("h-2 w-2 shrink-0 rounded-full", colorOf(x.color).dot)} />
                  <span className="flex-1 truncate text-[12.5px] font-medium text-gray-700">{x.name}</span>
                  <button type="button" onClick={() => move(i, -1)} disabled={i === 0} className="grid h-6 w-6 place-items-center rounded-full text-gray-400 hover:bg-gray-100 disabled:opacity-30"><Ic d={<path d="M12 19V5m-6 6 6-6 6 6" />} s={12} /></button>
                  <button type="button" onClick={() => move(i, 1)} disabled={i === props.value.length - 1} className="grid h-6 w-6 place-items-center rounded-full text-gray-400 hover:bg-gray-100 disabled:opacity-30"><Ic d={<path d="M12 5v14m-6-6 6 6 6-6" />} s={12} /></button>
                  <button type="button" onClick={() => props.onChange(props.value.filter((v) => v !== id))} className="grid h-6 w-6 place-items-center rounded-full text-gray-400 hover:bg-rose-50 hover:text-rose-600"><Ic d={I.x} s={12} /></button>
                </div>
                {props.rowExtra && <div className="mt-1 pl-[22px]">{props.rowExtra(id)}</div>}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

/* ============================================================ PLAYLIST BUILDER */
function PlaylistBuilder(props: {
  initial?: Playlist | null;
  asCopy?: boolean;
  filters: Agenda[];
  strategies: Strategy[];
  groups: string[];
  members: TeamMember[];
  me: User | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { initial } = props;
  const [name, setName] = useState(initial?.name || "");
  const [filterIds, setFilterIds] = useState<number[]>(initial?.filter_ids || []);
  const [strategyId, setStrategyId] = useState(initial?.strategy_id ? String(initial.strategy_id) : "");
  // per-filter pattern overrides — no entry = "use the playlist pattern"
  const [filterPatterns, setFilterPatterns] = useState<Record<string, number>>(initial?.filter_patterns || {});
  const [color, setColor] = useState<AgendaColor>((initial?.color as AgendaColor) || "violet");
  const [group, setGroup] = useState(initial?.group_name || "");
  const [assignees, setAssignees] = useState<string[]>(initial?.assignees || []);
  const [count, setCount] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);

  useEffect(() => {
    const id = ++seq.current;
    if (!filterIds.length) { setCount(0); return; }
    previewPlaylist(filterIds).then((n) => { if (seq.current === id) setCount(n); }).catch(() => {});
  }, [filterIds]);

  const strat = props.strategies.find((s) => String(s.id) === strategyId);
  const setPattern = (filterId: number, v: string) =>
    setFilterPatterns((m) => {
      const n = { ...m };
      if (v) n[String(filterId)] = Number(v);
      else delete n[String(filterId)];
      return n;
    });
  const save = async () => {
    setBusy(true);
    try {
      // drop overrides for filters no longer in the playlist
      const patterns = Object.fromEntries(
        Object.entries(filterPatterns).filter(([fid]) => filterIds.includes(Number(fid))),
      );
      await savePlaylist({
        id: props.asCopy ? undefined : initial?.id,
        name: name.trim() || "Untitled playlist",
        filter_ids: filterIds,
        strategy_id: strategyId ? Number(strategyId) : null,
        filter_patterns: patterns,
        color, group_name: group.trim() || null, assignees,
      });
      props.onSaved();
    } finally { setBusy(false); }
  };

  return (
    <Modal onClose={props.onClose} className="max-w-3xl">
      <div className="flex items-center gap-3 border-b border-gray-100 px-6 py-4">
        <span className={cx("h-8 w-1.5 rounded-full", colorOf(color).bar)} />
        <div>
          <h2 className="text-[17px] font-bold text-gray-900">{props.asCopy ? "Duplicate playlist" : initial ? "Edit playlist" : "New playlist"}</h2>
          <p className="text-[12px] text-gray-400">Ordered filters + one dialing pattern = a runnable call list.</p>
        </div>
        <button onClick={props.onClose} className="ml-auto grid h-9 w-9 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
          <Ic d={I.x} s={15} sw={2} />
        </button>
      </div>

      <div className="scroll flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto bg-gray-50/60 p-5">
        {/* live count */}
        <div className={cx("flex items-center gap-3 rounded-2xl border p-4", colorOf(color).border, colorOf(color).soft)}>
          <span className={cx("text-[30px] font-extrabold leading-none tnum tracking-tight", colorOf(color).text)}>{count == null ? "—" : count.toLocaleString()}</span>
          <div>
            <p className="text-[13px] font-semibold text-gray-600">leads in this run right now</p>
            <p className="text-[11.5px] text-gray-400">Resolved fresh every time it's played — duplicates across filters are dialed once.</p>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Playlist name</label>
            <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Morning attack" className={field} />
          </div>
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Group — optional</label>
            <input value={group} onChange={(e) => setGroup(e.target.value)} placeholder="e.g. AM runs" list="playlist-group-options" className={field} />
            <datalist id="playlist-group-options">
              {props.groups.map((g) => <option key={g} value={g} />)}
            </datalist>
          </div>
        </div>

        <div>
          <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Filters — who gets called, and how</label>
          <OrderedPicker
            all={props.filters.map((f) => ({ id: f.id, name: f.name, color: f.color }))}
            value={filterIds}
            onChange={setFilterIds}
            addLabel="Saved filters — click to add"
            emptyHint="Add at least one filter."
            rowExtra={(id) => (
              <select
                value={filterPatterns[String(id)] ?? ""}
                onChange={(e) => setPattern(id, e.target.value)}
                title="Dialing pattern for this filter's leads"
                className={cx(
                  "w-full cursor-pointer rounded-md border px-1.5 py-1 text-[11px] font-medium outline-none focus:border-gray-900/40",
                  filterPatterns[String(id)] != null
                    ? "border-gray-300 bg-white text-gray-700"
                    : "border-transparent bg-gray-50 text-gray-400 hover:border-gray-200",
                )}
              >
                <option value="">↳ Playlist pattern{strat ? ` — ${strat.name}` : " — manual dialing"}</option>
                {props.strategies.map((s) => (
                  <option key={s.id} value={s.id}>{s.name}</option>
                ))}
              </select>
            )}
          />
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Playlist pattern — the default</label>
            <select value={strategyId} onChange={(e) => setStrategyId(e.target.value)} className={field}>
              <option value="">No pattern — agent dials manually</option>
              {props.strategies.map((s) => (
                <option key={s.id} value={s.id}>{s.name}{s.is_default ? " (default)" : ""}</option>
              ))}
            </select>
            <p className="mt-1.5 text-[12px] text-gray-400">
              {strat
                ? `${strat.max_attempts} attempt${strat.max_attempts === 1 ? "" : "s"}${strat.vm_recording_id ? " · drops a voicemail" : ""}${strat.sms_enabled ? " · texts on no-answer" : ""}. Each filter above can override this.`
                : "Every filter without its own pick dials manually. Patterns live on the Dialing Patterns tab."}
            </p>
          </div>
          <div>
            <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Calendar color</label>
            {/* padded so the selected swatch's ring-offset halo doesn't collide with the labels */}
            <div className="flex flex-wrap gap-2.5 px-2 py-2.5">
              {(Object.keys(COLOR) as AgendaColor[]).map((c) => (
                <button key={c} type="button" onClick={() => setColor(c)} aria-label={c} className={cx("h-7 w-7 rounded-full transition-transform", COLOR[c].swatch, color === c ? "scale-110 ring-2 ring-gray-900 ring-offset-2" : "hover:scale-105")} />
              ))}
            </div>
          </div>
        </div>

        {props.me?.is_manager ? (
          <ScopePicker members={props.members} value={assignees} onChange={setAssignees} />
        ) : (
          <p className="text-[12px] text-gray-400">Personal playlist — only you see it.</p>
        )}
      </div>

      <div className="flex items-center gap-2 border-t border-gray-100 px-6 py-3.5">
        <p className="text-[12px] text-gray-400">Reps play these from their Playlist page.</p>
        <div className="ml-auto flex gap-2">
          <button onClick={props.onClose} className="rounded-full border border-gray-200 bg-white px-4 py-2 text-[13px] font-semibold text-gray-600 hover:bg-gray-50">Cancel</button>
          <button onClick={save} disabled={busy || !name.trim() || filterIds.length === 0} className="rounded-full bg-gray-900 px-5 py-2 text-[13px] font-semibold text-white shadow-sm hover:bg-black disabled:cursor-not-allowed disabled:opacity-40">
            {busy ? "Saving…" : initial && !props.asCopy ? "Save changes" : "Create playlist"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

/* =============================================================== PLAYLIST CARD */
function PlaylistCard(props: {
  playlist: Playlist;
  filters: Agenda[];
  strategies: Strategy[];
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
  const p = props.playlist;
  const c = colorOf(p.color);
  const [count, setCount] = useState<number | null>(null);
  const [menu, setMenu] = useState(false);
  const [ren, setRen] = useState<string | null>(null);
  const strat = props.strategies.find((s) => s.id === p.strategy_id);
  const overrides = p.filter_patterns || {};
  // the pattern this filter actually dials with: its override, else the playlist default
  const patName = (fid: number) => {
    const sid = overrides[String(fid)] ?? p.strategy_id;
    const s = sid != null ? props.strategies.find((x) => x.id === sid) : null;
    return s ? s.name : null;
  };
  const rows = p.filter_ids
    .map((id) => {
      const f = props.filters.find((x) => x.id === id);
      return f ? { name: f.name, pattern: patName(id) } : null;
    })
    .filter(Boolean) as { name: string; pattern: string | null }[];
  const nOverrides = p.filter_ids.filter((id) => overrides[String(id)] != null).length;
  useEffect(() => {
    let alive = true;
    previewPlaylist(p.filter_ids).then((n) => alive && setCount(n)).catch(() => {});
    return () => { alive = false; };
  }, [p.filter_ids]);
  const commitRename = () => { if (ren != null) { props.onRename(ren); setRen(null); } };
  return (
    <div
      draggable={props.draggable && ren == null}
      onDragStart={(e) => { e.dataTransfer.setData("text/plain", String(p.id)); e.dataTransfer.effectAllowed = "move"; props.onDragState(p.id); }}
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
            <h3 onDoubleClick={() => setRen(p.name)} className="truncate text-[15px] font-bold text-gray-900">{p.name}</h3>
          ) : (
            <input
              autoFocus value={ren} onChange={(e) => setRen(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") commitRename(); if (e.key === "Escape") setRen(null); }}
              onBlur={commitRename}
              className="w-full rounded-lg border border-gray-300 px-2 py-0.5 text-[14px] font-bold text-gray-900 outline-none focus:border-gray-900/50"
            />
          )}
          <p className="mt-0.5 text-[12px] text-gray-400">
            {count == null ? "counting…" : <><span className="font-bold text-gray-700 tnum">{count.toLocaleString()}</span> leads right now</>}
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
          current={p.group_name || null}
          onEdit={() => { setMenu(false); props.onEdit(); }}
          onDuplicate={() => { setMenu(false); props.onDuplicate(); }}
          onRename={() => { setMenu(false); setRen(p.name); }}
          onMove={(g) => { setMenu(false); props.onMove(g); }}
          onDelete={() => { setMenu(false); props.onDelete(); }}
          onClose={() => setMenu(false)}
        />
      )}
      <div className="flex flex-wrap gap-1.5 px-5 py-3">
        {rows.length ? rows.slice(0, 4).map((r, i) => (
          <span
            key={i}
            title={r.pattern ? `Dials with “${r.pattern}”` : "Manual dialing"}
            className={cx("inline-flex items-baseline gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold", c.soft, c.text)}
          >
            {i + 1}. {r.name}
            {r.pattern && <span className="inline-flex items-center gap-0.5 font-medium opacity-60">· <Ic d={I.bolt} s={9} /> {r.pattern}</span>}
          </span>
        )) : <span className="text-[12px] text-rose-500">No filters — add some</span>}
        {rows.length > 4 && <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-semibold text-gray-500">+{rows.length - 4}</span>}
      </div>
      <div className="mt-auto flex items-center gap-1.5 border-t border-gray-100 px-5 py-2.5">
        <Ic d={I.bolt} s={12} />
        <span className="truncate text-[12px] font-medium text-gray-500">
          {strat ? strat.name : "Manual dialing"}
          {nOverrides > 0 && <span className="text-gray-400"> · {nOverrides} filter{nOverrides === 1 ? "" : "s"} override</span>}
        </span>
        <span className="ml-auto rounded-full bg-gray-100 px-2 py-0.5 text-[10.5px] font-semibold text-gray-500">{scopeLabel(p.assignees)}</span>
      </div>
    </div>
  );
}

/* ============================================================= PLAYLISTS TAB */
export function PlaylistsTab(props: {
  playlists: Playlist[];
  filters: Agenda[];
  strategies: Strategy[];
  members: TeamMember[];
  me: User | null;
  onChange: () => void;
}) {
  const [editing, setEditing] = useState<Playlist | null | "new">(null);
  const [dupOf, setDupOf] = useState<Playlist | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [dragId, setDragId] = useState<number | null>(null);
  const [dragOver, setDragOver] = useState<string | null>(null);
  const [groupBy, setGroupBy] = useState<PlGroupBy>(() => {
    const v = typeof localStorage !== "undefined" ? localStorage.getItem("crm.playlists.groupby") : null;
    return PL_GROUP_BY.some(([k]) => k === v) ? (v as PlGroupBy) : "custom";
  });
  const pickGroupBy = (g: PlGroupBy) => { setGroupBy(g); try { localStorage.setItem("crm.playlists.groupby", g); } catch { /* private mode */ } };

  const groups = customGroups(props.playlists);
  const sections = sectionize(props.playlists, (p) => plGroupOf(p, groupBy, props.strategies));
  const canDrag = groupBy === "custom";
  const flat = canDrag && sections.length === 1 && sections[0][0] === UNGROUPED;

  const del = async (p: Playlist) => {
    if (!confirm(`Delete the “${p.name}” playlist?`)) return;
    await deletePlaylist(p.id);
    props.onChange();
  };
  const moveTo = async (p: Playlist, g: string | null) => {
    if ((p.group_name || null) === g) return;
    await savePlaylist({ ...p, group_name: g });
    props.onChange();
  };
  const renameTo = async (p: Playlist, name: string) => {
    const n = name.trim();
    if (!n || n === p.name) return;
    await savePlaylist({ ...p, name: n });
    props.onChange();
  };
  const dropInto = (key: string) => (e: DragEvent) => {
    e.preventDefault();
    const id = Number(e.dataTransfer.getData("text/plain"));
    setDragOver(null); setDragId(null);
    const p = props.playlists.find((x) => x.id === id);
    if (!p) return;
    if (key === NEW_GROUP) {
      const g = prompt("New group name");
      if (g && g.trim()) moveTo(p, g.trim());
      return;
    }
    moveTo(p, key === UNGROUPED ? null : key);
  };
  const dropHandlers = (key: string) => canDrag ? {
    onDragOver: (e: DragEvent) => { if (dragId == null) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (dragOver !== key) setDragOver(key); },
    onDragLeave: (e: DragEvent) => { if (!(e.currentTarget as Node).contains(e.relatedTarget as Node)) setDragOver((k) => (k === key ? null : k)); },
    onDrop: dropInto(key),
  } : {};
  const toggle = (key: string) =>
    setCollapsed((s) => { const n = new Set(s); const k = `${groupBy}:${key}`; if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const isCollapsed = (key: string) => collapsed.has(`${groupBy}:${key}`);

  const card = (p: Playlist) => (
    <PlaylistCard
      key={p.id} playlist={p} filters={props.filters} strategies={props.strategies} groups={groups}
      onEdit={() => setEditing(p)} onDelete={() => del(p)} onDuplicate={() => setDupOf(p)}
      onRename={(n) => renameTo(p, n)} onMove={(g) => moveTo(p, g)}
      draggable={canDrag} dragging={dragId === p.id} onDragState={setDragId}
    />
  );
  const ghostTile = (
    <button onClick={() => setEditing("new")} className="grid min-h-[150px] place-items-center rounded-2xl border-2 border-dashed border-gray-200 text-gray-400 transition-colors hover:border-gray-400 hover:text-gray-600">
      <span className="flex flex-col items-center gap-1.5">
        <span className="grid h-10 w-10 place-items-center rounded-full bg-gray-100"><Ic d={I.plus} s={18} sw={2.2} /></span>
        <span className="text-[13px] font-semibold">New playlist</span>
      </span>
    </button>
  );

  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto p-1">
      <div className="mb-2 flex items-center gap-2 px-1">
        <p className="text-[12px] text-gray-400">A playlist is what a rep actually plays — leads resolve fresh on every run.</p>
        <div className="ml-auto flex items-center gap-2">
          <select value={groupBy} onChange={(e) => pickGroupBy(e.target.value as PlGroupBy)} className="cursor-pointer rounded-full border border-white bg-white/70 px-3 py-2 text-[12px] font-semibold text-gray-600 shadow-[0_1px_2px_rgba(16,24,40,0.05)] outline-none hover:bg-white">
            {PL_GROUP_BY.map(([k, label]) => <option key={k} value={k}>Group by: {label}</option>)}
          </select>
          <button onClick={() => setEditing("new")} className="inline-flex items-center gap-1.5 rounded-full bg-gray-900 px-4 py-2 text-[12.5px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(16,24,40,0.5)] hover:bg-black">
            <Ic d={I.plus} s={13} sw={2.2} /> New playlist
          </button>
        </div>
      </div>

      {props.playlists.length === 0 ? (
        <div className="grid h-[60%] place-items-center">
          <div className="text-center">
            <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-gray-100 text-gray-400"><Ic d={I.bolt} s={22} /></span>
            <p className="text-[14px] font-semibold text-gray-700">No playlists yet</p>
            <p className="mt-1 text-[12px] text-gray-400">Pick filters, attach a dialing pattern, and reps can play it.</p>
            <button onClick={() => setEditing("new")} className="mt-4 rounded-full bg-gray-900 px-4 py-2 text-[13px] font-semibold text-white hover:bg-black">Create your first playlist</button>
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
            <section key={key} {...dropHandlers(key)} className={cx("mb-4 rounded-2xl p-2 transition-colors", dragOver === key ? "bg-gray-900/[0.04] ring-2 ring-gray-900/25" : "ring-1 ring-transparent")}>
              <button onClick={() => toggle(key)} className="mb-2.5 flex w-full items-center gap-2 px-1 text-left">
                <span className={cx("grid place-items-center text-gray-400 transition-transform", !isCollapsed(key) && "rotate-90")}>
                  <Ic d={I.chevR} s={12} sw={2.6} />
                </span>
                <span className="text-[12px] font-bold uppercase tracking-wider text-gray-500">{key === UNGROUPED ? PL_UNGROUPED_LABEL[groupBy] : key}</span>
                <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-semibold text-gray-500 tnum">{list.length}</span>
              </button>
              {!isCollapsed(key) && <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">{list.map(card)}</div>}
            </section>
          ))}
          <div className="grid grid-cols-1 gap-4 px-2 sm:grid-cols-2 xl:grid-cols-3">{ghostTile}</div>
        </>
      )}
      {canDrag && dragId != null && props.playlists.length > 0 && (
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
        <PlaylistBuilder
          initial={dupOf ? { ...dupOf, name: `${dupOf.name} (copy)` } : editing === "new" ? null : editing}
          asCopy={!!dupOf}
          filters={props.filters}
          strategies={props.strategies}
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

/* ================================================================ PLANS TAB */
function PlanBuilder(props: {
  initial?: AgendaPlan | null;
  asCopy?: boolean;
  playlists: Playlist[];
  members: TeamMember[];
  me: User | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { initial } = props;
  const [name, setName] = useState(initial?.name || "");
  const [playlistIds, setPlaylistIds] = useState<number[]>(initial?.playlist_ids || []);
  const [assignees, setAssignees] = useState<string[]>(initial?.assignees || []);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      await savePlan({ id: props.asCopy ? undefined : initial?.id, name: name.trim() || "Untitled agenda", playlist_ids: playlistIds, assignees });
      props.onSaved();
    } finally { setBusy(false); }
  };
  return (
    <Modal onClose={props.onClose} className="max-w-2xl">
      <div className="flex items-center gap-3 border-b border-gray-100 px-6 py-4">
        <div>
          <h2 className="text-[17px] font-bold text-gray-900">{props.asCopy ? "Duplicate agenda" : initial ? "Edit agenda" : "New agenda"}</h2>
          <p className="text-[12px] text-gray-400">String playlists together — the rep runs them top to bottom.</p>
        </div>
        <button onClick={props.onClose} className="ml-auto grid h-9 w-9 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
          <Ic d={I.x} s={15} sw={2} />
        </button>
      </div>
      <div className="scroll flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto bg-gray-50/60 p-5">
        <div>
          <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Agenda name</label>
          <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Standard day" className={field} />
        </div>
        <div>
          <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Playlists — in play order</label>
          <OrderedPicker
            all={props.playlists.map((p) => ({ id: p.id, name: p.name, color: p.color }))}
            value={playlistIds}
            onChange={setPlaylistIds}
            addLabel="Playlists — click to add"
            emptyHint="Add at least one playlist."
          />
        </div>
        {props.me?.is_manager ? (
          <ScopePicker members={props.members} value={assignees} onChange={setAssignees} />
        ) : (
          <p className="text-[12px] text-gray-400">Personal agenda — only you see it.</p>
        )}
      </div>
      <div className="flex items-center gap-2 border-t border-gray-100 px-6 py-3.5">
        <p className="text-[12px] text-gray-400">Assigned agendas show up on the rep's Playlist page.</p>
        <div className="ml-auto flex gap-2">
          <button onClick={props.onClose} className="rounded-full border border-gray-200 bg-white px-4 py-2 text-[13px] font-semibold text-gray-600 hover:bg-gray-50">Cancel</button>
          <button onClick={save} disabled={busy || !name.trim() || playlistIds.length === 0} className="rounded-full bg-gray-900 px-5 py-2 text-[13px] font-semibold text-white shadow-sm hover:bg-black disabled:cursor-not-allowed disabled:opacity-40">
            {busy ? "Saving…" : initial && !props.asCopy ? "Save changes" : "Create agenda"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function PlansTab(props: {
  plans: AgendaPlan[];
  playlists: Playlist[];
  members: TeamMember[];
  me: User | null;
  onChange: () => void;
}) {
  const [editing, setEditing] = useState<AgendaPlan | null | "new">(null);
  const [dupOf, setDupOf] = useState<AgendaPlan | null>(null);
  const del = async (p: AgendaPlan) => {
    if (!confirm(`Delete the “${p.name}” agenda?`)) return;
    await deletePlan(p.id);
    props.onChange();
  };
  const memberName = (email: string) => props.members.find((m) => (m.email || "").toLowerCase() === email)?.name || email.split("@")[0];
  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto p-1">
      <div className="mb-2 flex items-center gap-2 px-1">
        <p className="text-[12px] text-gray-400">An agenda is a rep's day: playlists in order, assigned by a manager or built for yourself.</p>
        <button onClick={() => setEditing("new")} className="ml-auto inline-flex items-center gap-1.5 rounded-full bg-gray-900 px-4 py-2 text-[12.5px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(16,24,40,0.5)] hover:bg-black">
          <Ic d={I.plus} s={13} sw={2.2} /> New agenda
        </button>
      </div>
      {props.plans.length === 0 ? (
        <div className="grid h-[60%] place-items-center">
          <div className="text-center">
            <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-gray-100 text-gray-400"><Ic d={I.check} s={22} /></span>
            <p className="text-[14px] font-semibold text-gray-700">No agendas yet</p>
            <p className="mt-1 text-[12px] text-gray-400">String playlists together and assign the plan to the team.</p>
            <button onClick={() => setEditing("new")} className="mt-4 rounded-full bg-gray-900 px-4 py-2 text-[13px] font-semibold text-white hover:bg-black">Create your first agenda</button>
          </div>
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {props.plans.map((p) => (
            <div key={p.id} className="group flex flex-col gap-2 rounded-2xl border border-gray-200/80 bg-white px-5 py-4 shadow-sm transition-shadow hover:shadow-md sm:flex-row sm:items-center">
              <div className="min-w-0 sm:w-[220px]">
                <h3 className="truncate text-[15px] font-bold text-gray-900">{p.name}</h3>
                <p className="text-[11.5px] text-gray-400">{scopeLabel(p.assignees)}{p.created_by ? ` · by ${p.created_by}` : ""}</p>
              </div>
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
                {p.playlist_ids.map((id, i) => {
                  const pl = props.playlists.find((x) => x.id === id);
                  if (!pl) return null;
                  const c = colorOf(pl.color);
                  return (
                    <span key={`${id}-${i}`} className={cx("inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11.5px] font-semibold", c.soft, c.text)}>
                      <span className="tnum">{i + 1}.</span> {pl.name}
                    </span>
                  );
                })}
                {(p.assignees || []).length > 0 && (
                  <span className="ml-1 truncate text-[11.5px] text-gray-400">→ {(p.assignees || []).map(memberName).join(", ")}</span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1 opacity-0 transition-opacity group-hover:opacity-100">
                <button onClick={() => setEditing(p)} title="Edit" className="grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
                  <Ic d={<path d="M4 20h4L18.5 9.5a2.12 2.12 0 0 0-3-3L5 17v3zM13.5 6.5l3 3" />} s={14} />
                </button>
                <button onClick={() => setDupOf(p)} title="Duplicate" className="grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
                  <Ic d={<path d="M8 8h11v13H8zM5 16H4V3h13v1" />} s={14} />
                </button>
                <button onClick={() => del(p)} title="Delete" className="grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-rose-50 hover:text-rose-600">
                  <Ic d={<path d="M4 7h16M9 7V5h6v2M6 7l1 13h10l1-13" />} s={14} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
      {(editing !== null || dupOf) && (
        <PlanBuilder
          initial={dupOf ? { ...dupOf, name: `${dupOf.name} (copy)` } : editing === "new" ? null : editing}
          asCopy={!!dupOf}
          playlists={props.playlists}
          members={props.members}
          me={props.me}
          onClose={() => { setEditing(null); setDupOf(null); }}
          onSaved={() => { setEditing(null); setDupOf(null); props.onChange(); }}
        />
      )}
    </div>
  );
}
