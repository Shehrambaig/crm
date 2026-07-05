import { useEffect } from "react";
import { Command } from "cmdk";
import type { Lead } from "./api";
import { displayName, firstPhone, place, tempMeta } from "./lib";

const HEADING =
  "[&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[10px] [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-wide [&_[cmdk-group-heading]]:text-gray-400 [&_[cmdk-group-heading]]:font-medium";

export function CommandPalette(props: {
  open: boolean;
  setOpen: (v: boolean) => void;
  leads: Lead[];
  onSelect: (id: number) => void;
  onCall: () => void;
  onView: (v: "all" | "past_due" | "today" | "future") => void;
}) {
  const { open, setOpen } = props;
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);

  if (!open) return null;
  const close = () => setOpen(false);

  return (
    <div className="fixed inset-0 z-50" onMouseDown={close}>
      <div className="absolute inset-0 bg-gray-900/20 backdrop-blur-[1px]" />
      <div className="absolute left-1/2 top-[15vh] w-[min(600px,92vw)] -translate-x-1/2" onMouseDown={(e) => e.stopPropagation()}>
        <Command label="Command Menu" className="overflow-hidden rounded-xl border border-gray-200 bg-white shadow-2xl">
          <div className="flex items-center gap-3 border-b border-gray-100 px-4">
            <span className="text-sm text-gray-400">⌘</span>
            <Command.Input
              autoFocus
              placeholder="Search leads, phone, city — or run an action…"
              className="h-12 w-full bg-transparent text-sm text-gray-900 outline-none placeholder:text-gray-400"
            />
            <kbd className="rounded border border-gray-200 bg-gray-50 px-1.5 py-px font-mono text-[10px] text-gray-400">esc</kbd>
          </div>
          <Command.List className="scroll max-h-[52vh] overflow-y-auto p-2">
            <Command.Empty className="px-3 py-8 text-center text-sm text-gray-400">No matches.</Command.Empty>

            <Command.Group heading="Actions" className={HEADING}>
              <Action label="Call selected lead" hint="C" onSelect={() => { props.onCall(); close(); }} />
              <Action label="Go to Past Due" hint="1" onSelect={() => { props.onView("past_due"); close(); }} />
              <Action label="Go to Today" hint="2" onSelect={() => { props.onView("today"); close(); }} />
              <Action label="Show all leads" onSelect={() => { props.onView("all"); close(); }} />
            </Command.Group>

            <Command.Group heading="Leads" className={HEADING}>
              {props.leads.map((l) => {
                const t = tempMeta(l.lead_temperature);
                return (
                  <Command.Item
                    key={l.podio_item_id}
                    value={`${displayName(l)} ${firstPhone(l) ?? ""} ${place(l)}`}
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
          </Command.List>
        </Command>
      </div>
    </div>
  );
}

function Action({ label, hint, onSelect }: { label: string; hint?: string; onSelect: () => void }) {
  return (
    <Command.Item
      onSelect={onSelect}
      className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2 text-sm text-gray-700 data-[selected=true]:bg-blue-50"
    >
      <span>{label}</span>
      {hint && <kbd className="ml-auto rounded border border-gray-200 bg-gray-50 px-1.5 py-px font-mono text-[10px] text-gray-400">{hint}</kbd>}
    </Command.Item>
  );
}
