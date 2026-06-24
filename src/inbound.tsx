import { useEffect, useState } from "react";
import { fetchInbound, type InboundCall } from "./api";

const when = (iso?: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(+d) ? "" : d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};

export function InboundView({ onOpenLead }: { onOpenLead: (id: number) => void }) {
  const [calls, setCalls] = useState<InboundCall[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    fetchInbound().then((c) => {
      if (alive) {
        setCalls(c);
        setLoading(false);
      }
    });
    return () => {
      alive = false;
    };
  }, []);

  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1100px] px-6 py-5">
        <div className="mb-4 flex items-center gap-2">
          <h2 className="text-base font-semibold text-gray-900">Inbound Calls</h2>
          {!loading && <span className="font-mono text-xs text-gray-400">{calls.length}</span>}
        </div>

        {loading && <div className="py-20 text-center text-sm text-gray-400">Loading…</div>}

        <div className="space-y-2">
          {calls.map((c) => {
            const name = [c.first_name, c.last_name].filter(Boolean).join(" ") || "Unknown caller";
            const body = c.transcription || c.follow_up_notes;
            return (
              <div
                key={c.podio_item_id}
                className="rounded-lg border border-gray-200 border-l-4 border-l-emerald-400 bg-white p-3 shadow-sm transition-shadow hover:shadow-md"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  {c.action_status && (
                    <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium text-gray-600">{c.action_status}</span>
                  )}
                  {c.lead_source && (
                    <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-600">{c.lead_source}</span>
                  )}
                  <span className="ml-auto text-xs text-gray-400">{when(c.podio_created)}</span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-gray-900">{name}</span>
                  <span className="font-mono text-xs text-gray-500">{c.phone}</span>
                  {c.acquisitions_manager_title && (
                    <span className="text-[11px] text-gray-400">· {c.acquisitions_manager_title}</span>
                  )}
                </div>
                {body && <p className="mt-1 line-clamp-2 text-[12px] leading-snug text-gray-500">{body}</p>}
                {c.seller_lead_podio_item_id ? (
                  <button
                    onClick={() => onOpenLead(c.seller_lead_podio_item_id!)}
                    className="mt-2 text-[11px] font-medium text-blue-600 hover:underline"
                  >
                    Open seller lead ↗
                  </button>
                ) : (
                  <span className="mt-2 inline-block text-[11px] text-gray-300">No linked lead</span>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
