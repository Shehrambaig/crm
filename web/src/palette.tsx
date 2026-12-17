import { useEffect, useRef, useState } from "react";
import { Command } from "cmdk";
import type { Lead } from "./api";
import { DEFAULT_QUERY, searchLeads } from "./leadsData";
import { displayName, firstPhone, place, tempMeta } from "./lib";

const HEADING =
  "[&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[10px] [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-wide [&_[cmdk-group-heading]]:text-gray-400 [&_[cmdk-group-heading]]:font-medium";

export function CommandPalette(props: {
  open: boolean;
  setOpen: (v: boolean) => void;
  /** the agenda leads — shown instantly for quick access while the box is empty */
  leads: Lead[];
  /** open a lead (App routes this to the Seller Leads grid + its popup) */
  onSelect: (id: number) => void;
}) {
  const { open, setOpen } = props;
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Lead[] | null>(null); // null until a search runs
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  // fresh box on every open
  useEffect(() => {
    if (open) { setQuery(""); setResults(null); setLoading(false); }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);

  // Debounced search over the FULL seller-leads database (server-side), so leads
  // outside the agenda are findable — the old palette only fuzzy-matched the ~200
  // agenda leads already in memory.
  useEffect(() => {
    const q = query.trim();
    if (!q) { setResults(null); setLoading(false); return; }
    const id = ++seq.current;
    setLoading(true);
    const t = setTimeout(() => {
      searchLeads({ ...DEFAULT_QUERY, q, pageSize: 8 })
        .then((r) => { if (seq.current === id) setResults(r.leads); })
        .catch(() => { if (seq.current === id) setResults([]); })
        .finally(() => { if (seq.current === id) setLoading(false); });
    }, 200);
    return () => clearTimeout(t);
  }, [query]);

  if (!open) return null;
  const close = () => setOpen(false);

  const q = query.trim().toLowerCase();
  const searching = q.length > 0;
  const leadRows = searching ? results ?? [] : props.leads.slice(0, 8);

  return (
    <div className="fixed inset-0 z-50" onMouseDown={close}>
      <div className="absolute inset-0 bg-gray-900/20 backdrop-blur-[1px]" />
      <div className="absolute left-1/2 top-[15vh] w-[min(600px,92vw)] -translate-x-1/2" onMouseDown={(e) => e.stopPropagation()}>
        <Command label="Command Menu" shouldFilter={false} className="overflow-hidden rounded-xl border border-gray-200 bg-white shadow-2xl">
          <div className="flex items-center gap-3 border-b border-gray-100 px-4">
            <span className="text-sm text-gray-400">⌘</span>
            <Command.Input
              autoFocus
              value={query}
              onValueChange={setQuery}
              placeholder="Search all seller leads by name, phone, city…"
              className="h-12 w-full bg-transparent text-sm text-gray-900 outline-none placeholder:text-gray-400"
            />
            {loading && <span className="shrink-0 text-[11px] text-gray-400">Searching…</span>}
            <kbd className="rounded border border-gray-200 bg-gray-50 px-1.5 py-px font-mono text-[10px] text-gray-400">esc</kbd>
          </div>
          <Command.List className="scroll max-h-[52vh] overflow-y-auto p-2">
            {leadRows.length > 0 && (
              <Command.Group heading={searching ? "Leads" : "Your leads"} className={HEADING}>
                {leadRows.map((l) => {
                  const t = tempMeta(l.lead_temperature);
                  return (
                    <Command.Item
                      key={l.podio_item_id}
                      value={`lead-${l.podio_item_id}`}
                      onSelect={() => { props.onSelect(l.podio_item_id); close(); }}
                      className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2 text-sm text-gray-700 data-[selected=true]:bg-blue-50"
                    >
                      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${t.dot}`} />
                      <span className="font-medium text-gray-900">{displayName(l)}</span>
                      <span className="font-mono text-[11px] text-gray-400">{firstPhone(l)}</span>
                      <span className="ml-auto truncate text-[11px] text-gray-400">{place(l)}</span>
                    </Command.Item>
                  );
                })}
              </Command.Group>
            )}

            {searching && !loading && leadRows.length === 0 && (
              <div className="px-3 py-8 text-center text-sm text-gray-400">
                No leads match “{query.trim()}”.
              </div>
            )}
          </Command.List>
        </Command>
      </div>
    </div>
  );
}
