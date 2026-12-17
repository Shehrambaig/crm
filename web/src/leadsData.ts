import { API_BASE, type Lead } from "./api";

/* ============================================================================
 * Leads Database — data layer.
 *
 * One seam: `searchLeads(params)`. Real mode hits `/api/leads/search` (server
 * filters + paginates over crm.items). Dev preview (`?leadsui`) — and any dev
 * run where the API is unreachable — answers from a deterministic 744-lead
 * stub with identical semantics, so the page is fully drivable offline.
 * ========================================================================== */

export interface LeadsQuery {
  q: string;
  statuses: string[];
  temps: string[];
  states: string[];
  sources: string[];
  buckets: string[];
  assigned: string[];
  attempts: "any" | "none" | "1-3" | "4+";
  contacted: "any" | "7d" | "30d" | "never";
  sort: string; // "col" or "-col"
  page: number; // 1-based
  pageSize: number;
}

export interface Facet {
  value: string;
  count: number;
}
export interface LeadsResult {
  total: number; // rows matching current filters
  universe: number; // all open leads (unfiltered)
  leads: Lead[];
  facets: {
    statuses: Facet[];
    temps: Facet[];
    states: Facet[];
    sources: Facet[];
    buckets: Facet[];
    assigned: Facet[];
  };
}

export const DEFAULT_QUERY: LeadsQuery = {
  q: "",
  statuses: [],
  temps: [],
  states: [],
  sources: [],
  buckets: [],
  assigned: [],
  attempts: "any",
  contacted: "any",
  sort: "-last_contacted",
  page: 1,
  pageSize: 50,
};

const stubMode = () => {
  if (!import.meta.env.DEV || typeof location === "undefined") return false;
  const p = new URLSearchParams(location.search);
  // `agendasui` drives the agenda builder's live facets/counts off the same stub.
  return p.has("leadsui") || p.has("devui") || p.has("agendasui");
};

export async function searchLeads(qy: LeadsQuery): Promise<LeadsResult> {
  if (stubMode()) return stubSearch(qy);
  const p = new URLSearchParams();
  if (qy.q) p.set("q", qy.q);
  for (const [key, vals] of [
    ["status", qy.statuses],
    ["temp", qy.temps],
    ["state", qy.states],
    ["source", qy.sources],
    ["bucket", qy.buckets],
    ["assigned", qy.assigned],
  ] as const)
    for (const v of vals) p.append(key, v);
  if (qy.attempts !== "any") p.set("attempts", qy.attempts);
  if (qy.contacted !== "any") p.set("contacted", qy.contacted);
  p.set("sort", qy.sort);
  p.set("page", String(qy.page));
  p.set("page_size", String(qy.pageSize));
  const r = await fetch(`${API_BASE}/api/leads/search?${p}`, { credentials: "include" });
  if (!r.ok) throw new Error(`search failed: ${r.status}`);
  return (await r.json()) as LeadsResult;
}

/* ----------------------------------------------------------------------------
 * Saved playlists (static lead selections). localStorage-backed for now; the
 * shape matches what the Power Dialer board consumes so wiring it to a real
 * `/api/playlists` later is a drop-in.
 * -------------------------------------------------------------------------- */

export interface SavedPlaylist {
  id: string;
  name: string;
  leadIds: number[];
  createdAt: string;
}

const PL_KEY = "crm.playlists.v1";

export function loadPlaylists(): SavedPlaylist[] {
  try {
    return JSON.parse(localStorage.getItem(PL_KEY) || "[]") as SavedPlaylist[];
  } catch {
    return [];
  }
}

export function savePlaylist(name: string, leadIds: number[]): SavedPlaylist {
  const all = loadPlaylists();
  const pl: SavedPlaylist = {
    id: `pl_${Date.now().toString(36)}`,
    name,
    leadIds: [...new Set(leadIds)],
    createdAt: new Date().toISOString(),
  };
  localStorage.setItem(PL_KEY, JSON.stringify([pl, ...all]));
  return pl;
}

export function addToPlaylist(id: string, leadIds: number[]): SavedPlaylist | null {
  const all = loadPlaylists();
  const pl = all.find((p) => p.id === id);
  if (!pl) return null;
  pl.leadIds = [...new Set([...pl.leadIds, ...leadIds])];
  localStorage.setItem(PL_KEY, JSON.stringify(all));
  return pl;
}

/* ----------------------------------------------------------------------------
 * Stub dataset — 744 deterministic seller leads (mulberry32 PRNG, fixed seed)
 * so every dev screenshot is identical run to run.
 * -------------------------------------------------------------------------- */

const FIRST = ["Marcus", "Renata", "Walter", "Dolores", "Theo", "Priya", "Imani", "Garrett", "Faye", "Sol", "Hank", "Lucille", "Omar", "Bettye", "Cyrus", "Nadia", "Earl", "Tamika", "Vernon", "Rosa", "Clint", "Mabel", "Dre", "Iris", "Gus"];
const LAST = ["Delgado", "Okafor", "Hsu", "Whitfield", "Ramsey", "Anand", "Foster", "Boone", "Nakamura", "Berman", "Ledoux", "Tran", "Pemberton", "Vance", "Igwe", "Solano", "McCray", "Duval", "Ortiz", "Kaminski", "Bell", "Reaves", "Chow", "Slater", "Nunn"];
const CITIES: [string, string][] = [
  ["Bakersfield", "CA"], ["Marietta", "GA"], ["Tulsa", "OK"], ["Akron", "OH"], ["Cape Coral", "FL"],
  ["Mesa", "AZ"], ["Macon", "GA"], ["Dayton", "OH"], ["Joliet", "IL"], ["Reno", "NV"],
  ["Jackson", "MS"], ["Memphis", "TN"], ["Birmingham", "AL"], ["Wichita", "KS"], ["Toledo", "OH"],
  ["Augusta", "GA"], ["Shreveport", "LA"], ["Little Rock", "AR"], ["Amarillo", "TX"], ["Columbia", "SC"],
];
const STREETS = ["Maple St", "Oakwood Ave", "Cedar Ln", "Pinehurst Dr", "Willow Ct", "Sycamore Rd", "Juniper Way", "Magnolia Blvd", "Dogwood Ter", "Chestnut St"];
const STATUSES = ["New Lead", "Contacted", "Follow-Up", "Offer Made", "Qualified", "Negotiating", "Under Contract", "Nurture"];
const SOURCES = ["PPC", "Direct Mail", "Cold Call", "SEO / Organic", "Referral", "Probate List", "Driving for Dollars", "Web Form", "List Pull", "Wholesaler JV"];
const TEMPS = ["ULTRA", "HOT", "HOT", "WARM", "WARM", "WARM", "COLD", "COLD"]; // real Podio vocabulary + rough live distribution
const AGENTS = ["Tony Reyes", "Oscar Armando", "Libet Wright", "Erikson Diaz", "Walter Ortega"];
const AREA = [661, 770, 918, 330, 239, 480, 478, 937, 815, 775, 601, 901, 205, 316, 419];

const mulberry32 = (seed: number) => () => {
  let t = (seed += 0x6d2b79f5);
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};

let STUB: Lead[] | null = null;
// Fixed stub clock (≈ late June 2026) — deterministic buckets and "contacted
// within N days" math, identical screenshots run to run.
export const STUB_NOW = 1_782_000_000_000;

export function stubLeads(): Lead[] {
  if (STUB) return STUB;
  const rnd = mulberry32(360);
  const pick = <T,>(a: T[]): T => a[Math.floor(rnd() * a.length)];
  const DAY = 86400_000;
  const NOW = STUB_NOW;
  const leads: Lead[] = [];
  for (let i = 0; i < 744; i++) {
    const [city, state] = pick(CITIES);
    const name = `${pick(FIRST)} ${pick(LAST)}`;
    const asking = 40_000 + Math.floor(rnd() * 36) * 5_000;
    const attempts = rnd() < 0.18 ? 0 : Math.floor(rnd() * 11);
    const lastDays = attempts === 0 ? null : Math.floor(rnd() * 90);
    // follow-up: ~15% past due, ~10% today, ~35% future, rest unscheduled
    const roll = rnd();
    const fuDays = roll < 0.15 ? -(1 + Math.floor(rnd() * 21)) : roll < 0.25 ? 0 : roll < 0.6 ? 1 + Math.floor(rnd() * 30) : null;
    const iso = (ms: number) => new Date(ms).toISOString().slice(0, 10);
    leads.push({
      podio_item_id: 8_000_001 + i,
      app_item_id: 12_000 + i,
      title: name,
      full_name: name,
      phones: [`+1${pick(AREA)}555${String(100 + Math.floor(rnd() * 900)).padStart(4, "0")}`],
      lead_status: pick(STATUSES),
      lead_temperature: pick(TEMPS),
      follow_up_date: fuDays === null ? null : iso(NOW + fuDays * DAY),
      assigned_to: rnd() < 0.85 ? { title: pick(AGENTS) } : null,
      property_address: {
        formatted: `${100 + Math.floor(rnd() * 899)} ${pick(STREETS)}, ${city}, ${state}`,
        city,
        state,
      },
      market_state: state,
      lead_source: pick(SOURCES),
      attempt_count: attempts,
      seller_asking: asking,
      mao: Math.round(asking * (0.62 + rnd() * 0.18)),
      last_contacted: lastDays === null ? null : iso(NOW - lastDays * DAY),
      bucket: fuDays === null ? "none" : fuDays < 0 ? "past_due" : fuDays === 0 ? "today" : "future",
      compliance: { callable: rnd() > 0.07, reasons: [] },
    });
  }
  STUB = leads;
  return leads;
}

const norm = (s: string) => s.toLowerCase();

function stubSearch(qy: LeadsQuery): Promise<LeadsResult> {
  const all = stubLeads();
  const rows = all.filter((l) => stubHit(l, qy));

  // Facets count within the filtered set, except each facet ignores its own
  // dimension (standard faceted-search behavior — picking "GA" must not zero
  // out the other states).
  const facet = (dim: keyof LeadsQuery, key: (l: Lead) => string | null): Facet[] => {
    const relaxed = { ...qy, [dim]: [] } as LeadsQuery;
    const m = new Map<string, number>();
    for (const l of all) {
      if (!stubHit(l, relaxed)) continue;
      const k = key(l);
      if (k) m.set(k, (m.get(k) || 0) + 1);
    }
    return [...m.entries()].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count);
  };

  const desc = qy.sort.startsWith("-");
  const col = desc ? qy.sort.slice(1) : qy.sort;
  const val = (l: Lead): string | number => {
    switch (col) {
      case "name": return norm(l.full_name || "");
      case "status": return l.lead_status || "";
      case "temp": return ["ULTRA", "HOT", "WARM", "COLD"].indexOf((l.lead_temperature || "COLD").toUpperCase());
      case "state": return l.market_state || "";
      case "source": return l.lead_source || "";
      case "follow_up": return l.follow_up_date || "9999";
      case "attempts": return l.attempt_count || 0;
      case "asking": return l.seller_asking || 0;
      case "mao": return l.mao || 0;
      case "last_contacted": return l.last_contacted || "";
      default: return l.last_contacted || "";
    }
  };
  rows.sort((a, b) => (val(a) < val(b) ? -1 : val(a) > val(b) ? 1 : 0) * (desc ? -1 : 1));

  const start = (qy.page - 1) * qy.pageSize;
  return Promise.resolve({
    total: rows.length,
    universe: all.length,
    leads: rows.slice(start, start + qy.pageSize),
    facets: {
      statuses: facet("statuses", (l) => l.lead_status || null),
      temps: facet("temps", (l) => l.lead_temperature || null),
      states: facet("states", (l) => l.market_state || null),
      sources: facet("sources", (l) => l.lead_source || null),
      buckets: facet("buckets", (l) => l.bucket),
      assigned: facet("assigned", (l) => l.assigned_to?.title || null),
    },
  });
}

// hit() with one dimension relaxed — used for facet counts.
function stubHit(l: Lead, qy: LeadsQuery): boolean {
  const q = norm(qy.q.trim());
  return (
    (!q ||
      norm(l.full_name || "").includes(q) ||
      (l.phones || []).some((p) => p.replace(/\D/g, "").includes(q.replace(/\D/g, "")) && q.replace(/\D/g, "").length > 2) ||
      norm(l.property_address?.formatted || "").includes(q)) &&
    (!qy.statuses.length || qy.statuses.includes(l.lead_status || "")) &&
    (!qy.temps.length || qy.temps.includes(l.lead_temperature || "")) &&
    (!qy.states.length || qy.states.includes(l.market_state || "")) &&
    (!qy.sources.length || qy.sources.includes(l.lead_source || "")) &&
    (!qy.buckets.length || qy.buckets.includes(l.bucket)) &&
    (!qy.assigned.length || qy.assigned.includes(l.assigned_to?.title || "")) &&
    (qy.attempts === "any" ||
      (qy.attempts === "none" && !(l.attempt_count || 0)) ||
      (qy.attempts === "1-3" && (l.attempt_count || 0) >= 1 && (l.attempt_count || 0) <= 3) ||
      (qy.attempts === "4+" && (l.attempt_count || 0) >= 4)) &&
    (qy.contacted === "any" ||
      (qy.contacted === "never" && !l.last_contacted) ||
      (qy.contacted !== "never" &&
        !!l.last_contacted &&
        STUB_NOW - +new Date(l.last_contacted) <= (qy.contacted === "7d" ? 7 : 30) * 86400_000))
  );
}
