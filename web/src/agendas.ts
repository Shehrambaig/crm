import { API_BASE, type Lead } from "./api";
import { DEFAULT_QUERY, stubLeads, STUB_NOW, type LeadsQuery } from "./leadsData";

/* ============================================================================
 * Manage Agendas — data layer.
 *
 * An "agenda" = a saved Seller-Leads filter married to a dial Strategy (the
 * strategy is what "calls twice, drops a VM, texts on no-answer"). Patterns are
 * reusable Mon-Fri x Morning/Noon/Afternoon week templates of agendas; publishing
 * one to the team materializes each cell's matching leads into a per-agent
 * assignment (+ a crm.tasks row that surfaces on the agent's Playlist page).
 *
 * Real mode hits /api/agendas* etc. Dev preview (`?agendasui`) answers from a
 * localStorage-backed stub with client-side collision detection over the same
 * 744-lead deterministic dataset the Leads page uses, so the whole authoring →
 * assign → publish → collision-modal flow is drivable fully offline.
 * ========================================================================== */

export type Slot = "morning" | "noon" | "afternoon";
export const SLOTS: Slot[] = ["morning", "noon", "afternoon"];
export const SLOT_LABEL: Record<Slot, string> = { morning: "Morning", noon: "Noon", afternoon: "Afternoon" };
export const DAY_LABEL = ["Mon", "Tue", "Wed", "Thu", "Fri"]; // day 0..4
export const DAY_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"];

/** The filter half of an agenda — a LeadsQuery subset (no sort/paging). */
export type AgendaFilter = Pick<
  LeadsQuery,
  "q" | "statuses" | "temps" | "states" | "sources" | "buckets" | "assigned" | "attempts" | "contacted"
>;

export function emptyFilter(): AgendaFilter {
  const { q, statuses, temps, states, sources, buckets, assigned, attempts, contacted } = DEFAULT_QUERY;
  return { q, statuses: [...statuses], temps: [...temps], states: [...states], sources: [...sources], buckets: [...buckets], assigned: [...assigned], attempts, contacted };
}
/** Lift an agenda filter into a full LeadsQuery so searchLeads() drives the builder preview. */
export function filterToQuery(f: AgendaFilter): LeadsQuery {
  return { ...DEFAULT_QUERY, ...f };
}
export function activeFilterCount(f: AgendaFilter): number {
  return (
    f.statuses.length + f.temps.length + f.states.length + f.sources.length + f.buckets.length + f.assigned.length +
    (f.attempts !== "any" ? 1 : 0) + (f.contacted !== "any" ? 1 : 0) + (f.q ? 1 : 0)
  );
}

export interface Agenda {
  id: number;
  name: string;
  filter: AgendaFilter;
  strategy_id: number | null;
  color: string | null;
  group_name?: string | null;
  assignees?: string[];
  created_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}
/** v2 model: a playlist = ordered filters + a default dialing pattern, with
 * optional per-filter overrides. Empty assignees = global. */
export interface Playlist {
  id: number;
  name: string;
  filter_ids: number[];
  strategy_id: number | null;
  /** per-filter pattern overrides: {"<filter_id>": strategy_id}; missing = playlist default */
  filter_patterns?: Record<string, number>;
  color: string | null;
  group_name?: string | null;
  assignees: string[];
  created_by?: string | null;
}
/** v2 model: an agenda = ordered playlists, assignable to users. */
export interface AgendaPlan {
  id: number;
  name: string;
  playlist_ids: number[];
  assignees: string[];
  created_by?: string | null;
}

export interface PatternSlot { day: number; slot: Slot; agenda_id: number; position?: number }
export interface Pattern {
  id: number;
  name: string;
  slots: PatternSlot[];
  created_by?: string | null;
}
export interface Assignment {
  id: number;
  week_start: string;
  member_email: string | null;
  member_name: string;
  day: number;
  slot: Slot;
  agenda_id: number;
  pattern_id: number | null;
  lead_ids: number[];
  lead_count: number;
  task_id: number | null;
  status: string;
}
/** A proposed (unpublished) grid cell — member x day x slot -> agenda. */
export interface Cell {
  member_email?: string | null;
  member_name: string;
  day: number;
  slot: Slot;
  agenda_id: number;
  pattern_id?: number | null;
  scope_to_member?: boolean;
}
export interface Collision {
  lead_id: number;
  name: string;
  cells: { member_name: string; day: number; slot: Slot; agenda_id: number }[];
}
export interface PlanResult {
  cells: (Cell & { lead_ids: number[]; count: number })[];
  collisions: Collision[];
  collision_count: number;
}

/* -------------------------------------------------------- week-date helpers */
export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
export function mondayOf(d: Date): Date {
  const x = new Date(d);
  x.setHours(0, 0, 0, 0);
  x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); // 0=Mon
  return x;
}
export function addDays(d: Date, n: number): Date {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
}
export function weekLabel(weekStartISO: string): string {
  const s = new Date(weekStartISO + "T00:00:00");
  const e = addDays(s, 4);
  const fmt = (d: Date) => d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return `${fmt(s)} – ${fmt(e)}`;
}

/* ------------------------------------------------------------- agenda color */
export const AGENDA_COLORS = ["violet", "rose", "amber", "blue", "emerald", "sky", "fuchsia", "teal"] as const;
export type AgendaColor = (typeof AGENDA_COLORS)[number];

/* ============================================================================
 * Real API
 * ========================================================================== */
async function jget(path: string) {
  const r = await fetch(API_BASE + path, { credentials: "include" });
  if (!r.ok) throw new Error(`${path} → ${r.status}`);
  return r.json();
}
async function jsend(method: string, path: string, body?: unknown) {
  const r = await fetch(API_BASE + path, {
    method,
    credentials: "include",
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `${path} → ${r.status}`);
  return r.status === 204 ? null : r.json();
}

const stubMode = () => {
  if (!import.meta.env.DEV || typeof location === "undefined") return false;
  const p = new URLSearchParams(location.search);
  return p.has("agendasui") || p.has("devui");
};

export async function fetchAgendas(): Promise<Agenda[]> {
  if (stubMode()) return loadDB().agendas;
  return (await jget("/api/agendas")).agendas as Agenda[];
}
export async function saveAgenda(a: Partial<Agenda> & { name: string; filter: AgendaFilter }): Promise<Agenda> {
  if (stubMode()) return stubSaveAgenda(a);
  const body = { name: a.name, filter: a.filter, strategy_id: a.strategy_id ?? null, color: a.color ?? null, group_name: a.group_name ?? null, assignees: a.assignees ?? [] };
  return (a.id ? jsend("PUT", `/api/agendas/${a.id}`, body) : jsend("POST", "/api/agendas", body)) as Promise<Agenda>;
}
export async function deleteAgenda(id: number): Promise<void> {
  if (stubMode()) { const db = loadDB(); db.agendas = db.agendas.filter((x) => x.id !== id); saveDB(db); return; }
  await jsend("DELETE", `/api/agendas/${id}`);
}
export async function previewCount(filter: AgendaFilter): Promise<number> {
  if (stubMode()) return stubLeads().filter((l) => matchesFilter(l, filter)).length;
  return (await jsend("POST", "/api/agendas/preview", filter)).count as number;
}

/* --------------------------------------------------- playlists & agenda plans */
export async function fetchPlaylists(): Promise<Playlist[]> {
  if (stubMode()) return loadDB().playlists;
  return (await jget("/api/playlists")).playlists as Playlist[];
}
export async function savePlaylist(p: Partial<Playlist> & { name: string }): Promise<Playlist> {
  const body = {
    name: p.name, filter_ids: p.filter_ids ?? [], strategy_id: p.strategy_id ?? null,
    filter_patterns: p.filter_patterns ?? {},
    color: p.color ?? null, group_name: p.group_name ?? null, assignees: p.assignees ?? [],
  };
  if (stubMode()) return stubSavePlaylist({ ...body, id: p.id });
  return (p.id ? jsend("PUT", `/api/playlists/${p.id}`, body) : jsend("POST", "/api/playlists", body)) as Promise<Playlist>;
}
export async function deletePlaylist(id: number): Promise<void> {
  if (stubMode()) { const db = loadDB(); db.playlists = db.playlists.filter((x) => x.id !== id); saveDB(db); return; }
  await jsend("DELETE", `/api/playlists/${id}`);
}
/** Live union count for an ordered set of filter ids (drives playlist cards + builder). */
export async function previewPlaylist(filterIds: number[]): Promise<number> {
  if (stubMode()) return stubResolveFilters(filterIds).length;
  return (await jsend("POST", "/api/playlists/preview", { filter_ids: filterIds })).count as number;
}
/** Materialize a fresh run for ME right now → crm.tasks row id (0 in the offline stub). */
export async function playPlaylist(id: number): Promise<{ task_id: number; count: number }> {
  if (stubMode()) { const db = loadDB(); const p = db.playlists.find((x) => x.id === id); return { task_id: 0, count: p ? stubResolveFilters(p.filter_ids).length : 0 }; }
  return (await jsend("POST", `/api/playlists/${id}/play`)) as { task_id: number; count: number };
}

export async function fetchPlans(): Promise<AgendaPlan[]> {
  if (stubMode()) return loadDB().plans;
  return (await jget("/api/agenda-plans")).plans as AgendaPlan[];
}
export async function savePlan(p: Partial<AgendaPlan> & { name: string }): Promise<AgendaPlan> {
  const body = { name: p.name, playlist_ids: p.playlist_ids ?? [], assignees: p.assignees ?? [] };
  if (stubMode()) return stubSavePlan({ ...body, id: p.id });
  return (p.id ? jsend("PUT", `/api/agenda-plans/${p.id}`, body) : jsend("POST", "/api/agenda-plans", body)) as Promise<AgendaPlan>;
}
export async function deletePlan(id: number): Promise<void> {
  if (stubMode()) { const db = loadDB(); db.plans = db.plans.filter((x) => x.id !== id); saveDB(db); return; }
  await jsend("DELETE", `/api/agenda-plans/${id}`);
}

/* ---- Weekly schedule grid ("Assigned Agendas" tab) ---- */
export interface ScheduleCell {
  week_start: string;
  member_email: string;
  member_name: string | null;
  day: number; // 0=Mon..4=Fri
  plan_id: number;
}
export async function fetchSchedule(weekStart: string): Promise<ScheduleCell[]> {
  if (stubMode()) return [];
  return (await jget(`/api/agenda-schedule?week_start=${weekStart}`)).cells as ScheduleCell[];
}
export async function setScheduleCell(c: {
  week_start: string; member_email: string; member_name?: string | null; day: number; plan_id: number | null;
}): Promise<void> {
  if (stubMode()) return;
  await jsend("PUT", "/api/agenda-schedule/cell", c);
}
export async function copyScheduleWeek(from_week: string, to_week: string): Promise<{ copied: number }> {
  if (stubMode()) return { copied: 0 };
  return (await jsend("POST", "/api/agenda-schedule/copy", { from_week, to_week })) as { copied: number };
}

export async function fetchPatterns(): Promise<Pattern[]> {
  if (stubMode()) return loadDB().patterns;
  return (await jget("/api/agenda-patterns")).patterns as Pattern[];
}
export async function savePattern(p: Partial<Pattern> & { name: string; slots: PatternSlot[] }): Promise<Pattern> {
  if (stubMode()) return stubSavePattern(p);
  const body = { name: p.name, slots: p.slots };
  return (p.id ? jsend("PUT", `/api/agenda-patterns/${p.id}`, body) : jsend("POST", "/api/agenda-patterns", body)) as Promise<Pattern>;
}
export async function deletePattern(id: number): Promise<void> {
  if (stubMode()) { const db = loadDB(); db.patterns = db.patterns.filter((x) => x.id !== id); saveDB(db); return; }
  await jsend("DELETE", `/api/agenda-patterns/${id}`);
}

export async function fetchWeekAssignments(weekStart: string): Promise<Assignment[]> {
  if (stubMode()) return loadDB().assignments.filter((a) => a.week_start === weekStart);
  return (await jget(`/api/agenda-assignments?week_start=${weekStart}`)).assignments as Assignment[];
}
export async function fetchMyAssignments(weekStart: string, meName?: string): Promise<Assignment[]> {
  if (stubMode()) return loadDB().assignments.filter((a) => a.week_start === weekStart && (!meName || a.member_name === meName));
  return (await jget(`/api/agenda-assignments/mine?week_start=${weekStart}`)).assignments as Assignment[];
}
export async function planWeek(weekStart: string, cells: Cell[]): Promise<PlanResult> {
  if (stubMode()) return stubPlan(cells);
  return (await jsend("POST", "/api/agenda-assignments/plan", { week_start: weekStart, cells })) as PlanResult;
}
export async function publishWeek(weekStart: string, cells: Cell[], resolution: "proceed" | "dedupe"): Promise<{ published: number }> {
  if (stubMode()) return stubPublish(weekStart, cells, resolution);
  return (await jsend("POST", "/api/agenda-assignments/publish", { week_start: weekStart, cells, resolution })) as { published: number };
}
export async function editAssignment(id: number, patch: { agenda_id?: number; status?: string }): Promise<Assignment> {
  if (stubMode()) return stubEditAssignment(id, patch);
  return (await jsend("PUT", `/api/agenda-assignments/${id}`, patch)) as Assignment;
}

/* ============================================================================
 * Stub store (localStorage) + client-side materialization for `?agendasui`.
 * ========================================================================== */
interface StubDB { agendas: Agenda[]; patterns: Pattern[]; assignments: Assignment[]; playlists: Playlist[]; plans: AgendaPlan[]; seq: number }
const LS = "crm.agendas.stub.v4"; // v4: playlists + agenda plans (layered model)

function seedDB(): StubDB {
  const agendas: Agenda[] = [
    { id: 1, name: "ULTRA · never called", filter: { ...emptyFilter(), temps: ["ULTRA"], attempts: "none" }, strategy_id: 1, color: "violet", group_name: "Morning push", created_by: "Tony Reyes" },
    { id: 2, name: "Hot follow-ups due", filter: { ...emptyFilter(), temps: ["HOT"], buckets: ["past_due", "today"] }, strategy_id: 2, color: "rose", group_name: "Follow-ups", created_by: "Oscar Armando" },
    { id: 3, name: "Warm · 30-day cold", filter: { ...emptyFilter(), temps: ["WARM"], contacted: "30d" }, strategy_id: null, color: "amber", group_name: "Follow-ups", created_by: "Tony Reyes" },
    { id: 4, name: "New leads today", filter: { ...emptyFilter(), statuses: ["New Lead"], buckets: ["today"] }, strategy_id: 1, color: "blue", group_name: null, created_by: "Oscar Armando" },
  ];
  const slots: PatternSlot[] = [];
  for (let d = 0; d < 5; d++) {
    slots.push({ day: d, slot: "morning", agenda_id: 1 });
    slots.push({ day: d, slot: "noon", agenda_id: 4 });
    slots.push({ day: d, slot: "afternoon", agenda_id: 2 });
  }
  const patterns: Pattern[] = [
    { id: 1, name: "Standard Week", slots },
    { id: 2, name: "Follow-up Push", slots: [0, 1, 2, 3, 4].flatMap((d) => [
      { day: d, slot: "morning" as Slot, agenda_id: 2 },
      { day: d, slot: "afternoon" as Slot, agenda_id: 3 },
    ]) },
  ];
  const playlists: Playlist[] = [
    { id: 11, name: "Morning attack", filter_ids: [1, 4], strategy_id: 1, color: "violet", group_name: "AM", assignees: [], created_by: "Tony Reyes" },
    { id: 12, name: "Follow-up sweep", filter_ids: [2], strategy_id: 2, color: "rose", group_name: null, assignees: [], created_by: "Oscar Armando" },
    { id: 13, name: "Oscar · warm revival", filter_ids: [3], strategy_id: null, color: "amber", group_name: null, assignees: ["oscar@360homeoffers.com"], created_by: "Tony Reyes" },
  ];
  const plans: AgendaPlan[] = [
    { id: 21, name: "Standard day", playlist_ids: [11, 12], assignees: [], created_by: "Tony Reyes" },
  ];
  return { agendas, patterns, assignments: [], playlists, plans, seq: 100 };
}

/** Ordered union of filter matches over the stub dataset (mirrors resolve_playlist). */
function stubResolveFilters(filterIds: number[]): number[] {
  const db = loadDB();
  const leads = stubLeads();
  const seen = new Set<number>();
  const out: number[] = [];
  filterIds.forEach((fid) => {
    const f = db.agendas.find((a) => a.id === fid);
    if (!f) return;
    leads.forEach((l) => {
      if (!seen.has(l.podio_item_id) && matchesFilter(l, f.filter)) { seen.add(l.podio_item_id); out.push(l.podio_item_id); }
    });
  });
  return out;
}

function stubSavePlaylist(p: Partial<Playlist> & { name: string }): Playlist {
  const db = loadDB();
  if (p.id) {
    const i = db.playlists.findIndex((x) => x.id === p.id);
    if (i >= 0) db.playlists[i] = { ...db.playlists[i], ...p, id: p.id } as Playlist;
    saveDB(db);
    return db.playlists[i];
  }
  const created: Playlist = {
    id: ++db.seq, name: p.name, filter_ids: p.filter_ids ?? [], strategy_id: p.strategy_id ?? null,
    color: p.color ?? null, group_name: p.group_name ?? null, assignees: p.assignees ?? [], created_by: "You",
  };
  db.playlists.push(created);
  saveDB(db);
  return created;
}
function stubSavePlan(p: Partial<AgendaPlan> & { name: string }): AgendaPlan {
  const db = loadDB();
  if (p.id) {
    const i = db.plans.findIndex((x) => x.id === p.id);
    if (i >= 0) db.plans[i] = { ...db.plans[i], ...p, id: p.id } as AgendaPlan;
    saveDB(db);
    return db.plans[i];
  }
  const created: AgendaPlan = { id: ++db.seq, name: p.name, playlist_ids: p.playlist_ids ?? [], assignees: p.assignees ?? [], created_by: "You" };
  db.plans.push(created);
  saveDB(db);
  return created;
}
function loadDB(): StubDB {
  try {
    const raw = localStorage.getItem(LS);
    if (raw) return JSON.parse(raw) as StubDB;
  } catch { /* fall through */ }
  const db = seedDB();
  saveDB(db);
  return db;
}
function saveDB(db: StubDB) {
  try { localStorage.setItem(LS, JSON.stringify(db)); } catch { /* ignore quota */ }
}

function stubSaveAgenda(a: Partial<Agenda> & { name: string; filter: AgendaFilter }): Agenda {
  const db = loadDB();
  if (a.id) {
    const i = db.agendas.findIndex((x) => x.id === a.id);
    if (i >= 0) db.agendas[i] = { ...db.agendas[i], ...a, id: a.id } as Agenda;
    saveDB(db);
    return db.agendas[i];
  }
  const created: Agenda = { id: ++db.seq, name: a.name, filter: a.filter, strategy_id: a.strategy_id ?? null, color: a.color ?? null, group_name: a.group_name ?? null, created_by: "You" };
  db.agendas.push(created);
  saveDB(db);
  return created;
}
function stubSavePattern(p: Partial<Pattern> & { name: string; slots: PatternSlot[] }): Pattern {
  const db = loadDB();
  if (p.id) {
    const i = db.patterns.findIndex((x) => x.id === p.id);
    if (i >= 0) db.patterns[i] = { ...db.patterns[i], name: p.name, slots: p.slots };
    saveDB(db);
    return db.patterns[i];
  }
  const created: Pattern = { id: ++db.seq, name: p.name, slots: p.slots };
  db.patterns.push(created);
  saveDB(db);
  return created;
}

/** Mirror of the backend agendas.matches() predicate over the stub dataset. */
function matchesFilter(l: Lead, f: AgendaFilter): boolean {
  const q = (f.q || "").trim().toLowerCase();
  if (q) {
    const qd = q.replace(/\D/g, "");
    const blob = `${l.full_name || ""} ${l.title || ""} ${l.property_address?.formatted || ""}`.toLowerCase();
    const phoneHit = qd.length > 2 && (l.phones || []).some((p) => p.replace(/\D/g, "").includes(qd));
    if (!blob.includes(q) && !phoneHit) return false;
  }
  if (f.statuses.length && !f.statuses.includes(l.lead_status || "")) return false;
  if (f.temps.length && !f.temps.includes(l.lead_temperature || "")) return false;
  if (f.states.length && !f.states.includes(l.market_state || "")) return false;
  if (f.sources.length && !f.sources.includes(l.lead_source || "")) return false;
  if (f.buckets.length && !f.buckets.includes(l.bucket)) return false;
  if (f.assigned.length && !f.assigned.includes(l.assigned_to?.title || "")) return false;
  const att = l.attempt_count || 0;
  if (f.attempts === "none" && att) return false;
  if (f.attempts === "1-3" && !(att >= 1 && att <= 3)) return false;
  if (f.attempts === "4+" && att < 4) return false;
  if (f.contacted !== "any") {
    if (f.contacted === "never" && l.last_contacted) return false;
    if (f.contacted !== "never" && (!l.last_contacted || STUB_NOW - +new Date(l.last_contacted) > (f.contacted === "7d" ? 7 : 30) * 86400_000)) return false;
  }
  return true;
}

function stubMaterialize(cells: Cell[]): { per: number[][]; collisions: Collision[] } {
  const leads = stubLeads();
  const byId = new Map(leads.map((l) => [l.podio_item_id, l]));
  const agById = new Map(loadDB().agendas.map((a) => [a.id, a]));
  const per = cells.map((c) => {
    const a = agById.get(c.agenda_id);
    if (!a) return [] as number[];
    return leads
      .filter((l) => matchesFilter(l, a.filter) && (!c.scope_to_member || l.assigned_to?.title === c.member_name))
      .map((l) => l.podio_item_id);
  });
  const owner = new Map<number, number[]>();
  per.forEach((ids, idx) => ids.forEach((lid) => { const arr = owner.get(lid) || []; arr.push(idx); owner.set(lid, arr); }));
  const collisions: Collision[] = [];
  owner.forEach((idxs, lid) => {
    if (idxs.length > 1) {
      const l = byId.get(lid);
      collisions.push({
        lead_id: lid,
        name: l?.full_name || l?.title || `#${lid}`,
        cells: idxs.map((i) => ({ member_name: cells[i].member_name, day: cells[i].day, slot: cells[i].slot, agenda_id: cells[i].agenda_id })),
      });
    }
  });
  collisions.sort((a, b) => a.name.localeCompare(b.name));
  return { per, collisions };
}

function stubPlan(cells: Cell[]): PlanResult {
  const { per, collisions } = stubMaterialize(cells);
  return {
    cells: cells.map((c, i) => ({ ...c, lead_ids: per[i], count: per[i].length })),
    collisions,
    collision_count: collisions.length,
  };
}
function stubPublish(weekStart: string, cells: Cell[], resolution: "proceed" | "dedupe"): { published: number } {
  const db = loadDB();
  let { per } = stubMaterialize(cells);
  if (resolution === "dedupe") {
    const seen = new Set<number>();
    per = per.map((ids) => {
      const keep = ids.filter((lid) => !seen.has(lid));
      keep.forEach((lid) => seen.add(lid));
      return keep;
    });
  }
  db.assignments = db.assignments.filter((a) => a.week_start !== weekStart);
  cells.forEach((c, i) => {
    db.assignments.push({
      id: ++db.seq, week_start: weekStart, member_email: c.member_email ?? null, member_name: c.member_name,
      day: c.day, slot: c.slot, agenda_id: c.agenda_id, pattern_id: c.pattern_id ?? null,
      lead_ids: per[i], lead_count: per[i].length, task_id: per[i].length ? ++db.seq : null, status: "assigned",
    });
  });
  saveDB(db);
  return { published: cells.length };
}
function stubEditAssignment(id: number, patch: { agenda_id?: number; status?: string }): Assignment {
  const db = loadDB();
  const a = db.assignments.find((x) => x.id === id)!;
  if (patch.agenda_id != null && patch.agenda_id !== a.agenda_id) {
    a.agenda_id = patch.agenda_id;
    const ag = db.agendas.find((x) => x.id === patch.agenda_id);
    const ids = ag ? stubLeads().filter((l) => matchesFilter(l, ag.filter)).map((l) => l.podio_item_id) : [];
    a.lead_ids = ids;
    a.lead_count = ids.length;
  }
  if (patch.status) a.status = patch.status;
  saveDB(db);
  return a;
}
