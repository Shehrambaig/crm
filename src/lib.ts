import type { Lead, Bucket } from "./api";

/* Temperature → the same pill vocabulary as the dashboard's PriorityBadge. */
export function tempMeta(t?: string | null) {
  const k = (t || "").toUpperCase();
  if (k.includes("ULTRA"))
    return { badge: "bg-fuchsia-100 text-fuchsia-800 border-fuchsia-300", dot: "bg-fuchsia-500", label: "Ultra" };
  if (k.includes("HOT"))
    return { badge: "bg-red-100 text-red-800 border-red-300", dot: "bg-red-500", label: "Hot" };
  if (k.includes("WARM"))
    return { badge: "bg-orange-100 text-orange-800 border-orange-300", dot: "bg-orange-500", label: "Warm" };
  if (k.includes("COLD"))
    return { badge: "bg-blue-100 text-blue-700 border-blue-300", dot: "bg-blue-500", label: "Cold" };
  return { badge: "bg-gray-100 text-gray-600 border-gray-300", dot: "bg-gray-400", label: k || "—" };
}

/* Bucket → stat-card tint + left-border urgency strip (mirrors getDeadlineBorder). */
export const BUCKETS: {
  key: Bucket;
  label: string;
  dot: string;
  leftBorder: string;
  tint: string;
  accent: string;
}[] = [
  { key: "past_due", label: "Past Due", dot: "bg-red-500", leftBorder: "border-l-red-500", tint: "bg-red-50", accent: "text-red-600" },
  { key: "today", label: "Today", dot: "bg-amber-500", leftBorder: "border-l-amber-400", tint: "bg-amber-50", accent: "text-amber-600" },
  { key: "future", label: "Upcoming", dot: "bg-emerald-500", leftBorder: "border-l-emerald-400", tint: "bg-emerald-50", accent: "text-emerald-600" },
  { key: "none", label: "Unscheduled", dot: "bg-gray-400", leftBorder: "border-l-gray-300", tint: "bg-gray-50", accent: "text-gray-500" },
];
export function bucketMeta(b: Bucket) {
  return BUCKETS.find((x) => x.key === b)!;
}

export const DISPOSITIONS = [
  "No Answer",
  "Left VM",
  "Bad Number",
  "Not Interested",
  "Callback",
  "Appt Set",
  "DNC",
] as const;
export type Disposition = (typeof DISPOSITIONS)[number];

export function dispoBtn(d: Disposition, active: boolean): string {
  const tone: Record<Disposition, string> = {
    "Appt Set": active ? "bg-emerald-600 text-white border-emerald-600" : "bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-100",
    Callback: active ? "bg-blue-600 text-white border-blue-600" : "bg-blue-50 text-blue-700 border-blue-200 hover:bg-blue-100",
    "Not Interested": active ? "bg-rose-600 text-white border-rose-600" : "bg-rose-50 text-rose-700 border-rose-200 hover:bg-rose-100",
    DNC: active ? "bg-rose-600 text-white border-rose-600" : "bg-rose-50 text-rose-700 border-rose-200 hover:bg-rose-100",
    "No Answer": active ? "bg-gray-700 text-white border-gray-700" : "bg-gray-50 text-gray-600 border-gray-200 hover:bg-gray-100",
    "Left VM": active ? "bg-gray-700 text-white border-gray-700" : "bg-gray-50 text-gray-600 border-gray-200 hover:bg-gray-100",
    "Bad Number": active ? "bg-gray-700 text-white border-gray-700" : "bg-gray-50 text-gray-600 border-gray-200 hover:bg-gray-100",
  };
  return tone[d];
}

export function displayName(l: Lead) {
  return (
    l.full_name ||
    [l.first_name, l.last_name].filter(Boolean).join(" ") ||
    l.title ||
    "Unknown lead"
  );
}
export function initials(l: Lead) {
  const parts = displayName(l).trim().split(/\s+/);
  return ((parts[0]?.[0] || "") + (parts[1]?.[0] || "")).toUpperCase() || "··";
}
export function firstPhone(l: Lead) {
  return l.phones?.[0] || null;
}
export function place(l: Lead) {
  const a = l.property_address;
  return a?.formatted || [a?.city, a?.state].filter(Boolean).join(", ") || l.market_state || "—";
}

function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}
export function fmtDate(iso?: string | null) {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(+d) ? null : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}
export function dueLabel(iso?: string | null, now = new Date()) {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(+d)) return null;
  const days = Math.round((startOfDay(d) - startOfDay(now)) / 86400000);
  if (days < 0) return { text: `${Math.abs(days)}d overdue`, overdue: true };
  if (days === 0) return { text: "due today", overdue: false };
  if (days === 1) return { text: "tomorrow", overdue: false };
  return { text: `in ${days}d`, overdue: false };
}

/* ---------------- sortable lead-grid helpers ---------------- */
// Temperature → numeric rank for sorting (hottest first by default).
export function tempRank(t?: string | null): number {
  const k = (t || "").toUpperCase();
  if (k.includes("HOT")) return 3;
  if (k.includes("WARM")) return 2;
  if (k.includes("COLD")) return 1;
  return 0;
}
// "$185k" style; "—" when the lead genuinely has no number (probate / fresh / cold).
export function money(n?: number | null): string {
  return n == null ? "—" : "$" + Math.round(n / 1000) + "k";
}
// Whole days since an ISO date, or null when never contacted.
export function daysSince(iso?: string | null, now = new Date()): number | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(+d)) return null;
  return Math.max(0, Math.round((startOfDay(now) - startOfDay(d)) / 86400000));
}
// Compact relative label for the "Last" column (2d / 1w / 7mo / never).
export function lastLabel(days?: number | null): string {
  if (days == null) return "never";
  if (days >= 30) return Math.round(days / 30) + "mo";
  if (days >= 7) return Math.round(days / 7) + "w";
  return days + "d";
}
// Signed days until follow-up (negative = overdue); null when unscheduled.
// Smaller = more urgent, so this doubles as the "Next" sort key.
export function dueDays(iso?: string | null, now = new Date()): number | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(+d)) return null;
  return Math.round((startOfDay(d) - startOfDay(now)) / 86400000);
}

export type SortKey =
  | "name" | "place" | "phone" | "temp" | "status" | "source"
  | "att" | "want" | "mao" | "last" | "due" | "assignee";
export interface LeadSort {
  key: SortKey;
  dir: 1 | -1;
}
// Keys that default to ascending when first clicked (text + chronological);
// the rest (temp/att/$/recency) default to descending (biggest/hottest first).
export const ASC_SORT_KEYS: SortKey[] = ["name", "place", "phone", "status", "source", "assignee", "last", "due"];
const STR_SORT_KEYS: SortKey[] = ["name", "place", "phone", "status", "source", "assignee"];

function sortValue(l: Lead, key: SortKey): number {
  switch (key) {
    case "temp": return tempRank(l.lead_temperature);
    case "att": return l.attempt_count ?? 0;
    case "want": return l.seller_asking == null ? -1 : l.seller_asking;
    case "mao": return l.mao == null ? -1 : l.mao;
    case "last": return daysSince(l.last_contacted) ?? 1e9; // never → bottom
    case "due": return dueDays(l.follow_up_date) ?? 1e9; // unscheduled → bottom
    default: return 0;
  }
}
function sortText(l: Lead, key: SortKey): string {
  switch (key) {
    case "name": return displayName(l);
    case "place": return place(l);
    case "phone": return firstPhone(l) || "";
    case "status": return l.lead_status || "";
    case "source": return l.lead_source || "";
    case "assignee": return l.assigned_to?.title || "";
    default: return "";
  }
}
// Synthetic test contacts (seeded with these high ids) are always pinned to the very
// top of the grid so they're one click away while testing — independent of the active
// column sort. Mirrors the backend's agenda ordering (app/main.py).
const TEST_LEAD_FLOOR = 9999999000;
const isTestLead = (l: Lead) => (l.podio_item_id ?? 0) >= TEST_LEAD_FLOOR;

export function sortLeads(list: Lead[], sort: LeadSort): Lead[] {
  const { key, dir } = sort;
  const isStr = STR_SORT_KEYS.includes(key);
  return [...list].sort((a, b) => {
    const ta = isTestLead(a), tb = isTestLead(b);
    if (ta !== tb) return ta ? -1 : 1; // test contacts first, always
    return isStr
      ? sortText(a, key).toLowerCase().localeCompare(sortText(b, key).toLowerCase()) * dir
      : (sortValue(a, key) - sortValue(b, key)) * dir;
  });
}
