import { useEffect, useRef, useState, type ReactNode } from "react";
import { cx, Ic, I } from "./leadsPage";
import type { TeamMember } from "./api";

/* ============================================================================
 * Library kit — primitives shared by the Manage Agendas tabs (Filters,
 * Playlists, Agendas): accent colors, the card ⋯ menu, group sectioning,
 * the modal shell and the global/assigned visibility picker.
 * ========================================================================== */

/* Accent colors — full static Tailwind classes (never build them dynamically). */
export const COLOR: Record<string, { bar: string; soft: string; text: string; dot: string; border: string; swatch: string }> = {
  violet: { bar: "bg-violet-500", soft: "bg-violet-50", text: "text-violet-700", dot: "bg-violet-500", border: "border-violet-200", swatch: "bg-violet-500" },
  rose: { bar: "bg-rose-500", soft: "bg-rose-50", text: "text-rose-700", dot: "bg-rose-500", border: "border-rose-200", swatch: "bg-rose-500" },
  amber: { bar: "bg-amber-500", soft: "bg-amber-50", text: "text-amber-700", dot: "bg-amber-500", border: "border-amber-200", swatch: "bg-amber-500" },
  blue: { bar: "bg-blue-500", soft: "bg-blue-50", text: "text-blue-700", dot: "bg-blue-500", border: "border-blue-200", swatch: "bg-blue-500" },
  emerald: { bar: "bg-emerald-500", soft: "bg-emerald-50", text: "text-emerald-700", dot: "bg-emerald-500", border: "border-emerald-200", swatch: "bg-emerald-500" },
  sky: { bar: "bg-sky-500", soft: "bg-sky-50", text: "text-sky-700", dot: "bg-sky-500", border: "border-sky-200", swatch: "bg-sky-500" },
  fuchsia: { bar: "bg-fuchsia-500", soft: "bg-fuchsia-50", text: "text-fuchsia-700", dot: "bg-fuchsia-500", border: "border-fuchsia-200", swatch: "bg-fuchsia-500" },
  teal: { bar: "bg-teal-500", soft: "bg-teal-50", text: "text-teal-700", dot: "bg-teal-500", border: "border-teal-200", swatch: "bg-teal-500" },
};
export const colorOf = (c?: string | null) => COLOR[c || "blue"] || COLOR.blue;

// Sentinel section keys — sort last, can never collide with a real group name.
export const UNGROUPED = " ungrouped";
export const NEW_GROUP = " new-group";

/** Stable [key, items[]] sections — alphabetical, catch-all section last. */
export function sectionize<T>(list: T[], keyOf: (x: T) => string): [string, T[]][] {
  const m = new Map<string, T[]>();
  list.forEach((x) => {
    const k = keyOf(x);
    const arr = m.get(k);
    if (arr) arr.push(x); else m.set(k, [x]);
  });
  return [...m.entries()].sort(([x], [y]) => (x === UNGROUPED ? 1 : y === UNGROUPED ? -1 : x.localeCompare(y)));
}

/** Distinct custom group names (builder combobox + the Move-to-group menu). */
export function customGroups(list: { group_name?: string | null }[]): string[] {
  return [...new Set(list.map((a) => a.group_name).filter((g): g is string => !!g))].sort((a, b) => a.localeCompare(b));
}

/* ------------------------------------------------------------------ modal -- */
export function Modal(props: { children: ReactNode; onClose: () => void; className?: string }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && props.onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [props]);
  return (
    <div className="fixed inset-0 z-40 grid place-items-center bg-gray-900/30 p-5 backdrop-blur-sm" onClick={props.onClose}>
      <div onClick={(e) => e.stopPropagation()} className={cx("flex max-h-[90vh] w-full flex-col overflow-hidden rounded-[26px] bg-white shadow-[0_30px_80px_-20px_rgba(16,24,40,0.45)]", props.className)}>
        {props.children}
      </div>
    </div>
  );
}

export const field = "w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-[13px] text-gray-800 outline-none focus:border-gray-900/40 focus:ring-2 focus:ring-gray-900/5";

/* ----------------------------------------------------------------- ⋯ menu -- */
/* The card menu: Edit / Duplicate / Rename / Move to group / Delete. */
export function CardMenu(props: {
  groups: string[];
  current: string | null;
  onEdit: () => void;
  onDuplicate: () => void;
  onRename: () => void;
  onMove: (group: string | null) => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [sub, setSub] = useState(false);
  useEffect(() => {
    const onDoc = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) props.onClose(); };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [props]);
  const item = "flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12.5px] font-medium text-gray-700 hover:bg-gray-50";
  return (
    <div ref={ref} className="absolute right-3 top-11 z-30 w-52 rounded-xl bg-white p-1.5 shadow-[0_20px_48px_-12px_rgba(16,24,40,0.28)] ring-1 ring-gray-100">
      {!sub ? (
        <>
          <button className={item} onClick={props.onEdit}>Edit</button>
          <button className={item} onClick={props.onDuplicate}>Duplicate</button>
          <button className={item} onClick={props.onRename}>Rename</button>
          <button className={item} onClick={() => setSub(true)}>
            <span className="flex-1">Move to group</span>
            <Ic d={I.chevR} s={12} />
          </button>
          <div className="my-1 h-px bg-gray-100" />
          <button className={cx(item, "text-rose-600 hover:bg-rose-50")} onClick={props.onDelete}>Delete</button>
        </>
      ) : (
        <>
          <button className={cx(item, "text-gray-400")} onClick={() => setSub(false)}>
            <Ic d={I.chevL} s={12} /> Back
          </button>
          {props.groups.map((g) => (
            <button key={g} className={item} onClick={() => props.onMove(g)}>
              <span className="flex-1 truncate">{g}</span>
              {g === props.current && <Ic d={I.check} s={12} sw={2.6} />}
            </button>
          ))}
          {props.current && (
            <button className={item} onClick={() => props.onMove(null)}>Remove from group</button>
          )}
          <button
            className={cx(item, "text-gray-500")}
            onClick={() => { const g = prompt("New group name"); if (g && g.trim()) props.onMove(g.trim()); }}
          >
            <Ic d={I.plus} s={12} sw={2.2} /> New group…
          </button>
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- visibility -- */
/** A member's assignment token: email when the employee row has one, else the
 * lowercased name — the backend matches either, so email-less members are
 * still assignable. */
export const memberToken = (m: TeamMember) => (m.email || m.name || "").toLowerCase();

/** Global (whole team) vs assigned-to-specific-people. Value = list of member
 * tokens; empty = global. Only managers see this — everyone else's items are
 * personal. */
export function ScopePicker(props: { members: TeamMember[]; value: string[]; onChange: (v: string[]) => void }) {
  const global = props.value.length === 0;
  const pill = (on: boolean) =>
    cx("rounded-full px-3 py-1.5 text-[12px] font-semibold transition-colors", on ? "bg-gray-900 text-white" : "border border-gray-200 bg-white text-gray-600 hover:bg-gray-50");
  return (
    <div>
      <label className="mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400">Visibility</label>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={() => props.onChange([])} className={pill(global)}>Global — whole team</button>
        <button
          type="button"
          onClick={() => { if (global && props.members.length) props.onChange([memberToken(props.members[0])]); }}
          className={pill(!global)}
        >
          Assigned to…
        </button>
      </div>
      {!global && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {props.members.map((m) => {
            const tok = memberToken(m);
            const on = !!tok && props.value.includes(tok);
            return (
              <button
                type="button"
                key={tok || m.name}
                disabled={!tok}
                onClick={() => props.onChange(on ? props.value.filter((x) => x !== tok) : [...props.value, tok])}
                className={cx(
                  "rounded-full px-2.5 py-1 text-[12px] font-semibold transition-colors disabled:opacity-40",
                  on ? "bg-gray-900 text-white" : "border border-gray-200 bg-white text-gray-600 hover:bg-gray-50",
                )}
              >
                {m.name}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** Card-footer label for a scope. */
export function scopeLabel(assignees?: string[]): string {
  const n = (assignees || []).length;
  return n === 0 ? "Global" : n === 1 ? (assignees![0].split("@")[0] || "1 person") : `${n} people`;
}
