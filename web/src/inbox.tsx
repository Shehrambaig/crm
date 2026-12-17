// Unified Inbox — RYVEN-light 3-pane: thread list | conversation | lead context.
// SMS threads come from crm.inbound_sms + crm.outbound_sms grouped by counterpart;
// the Voicemail tab reads crm.inbound_voicemails with read-state + inline playback.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchThread,
  fetchThreads,
  fetchVoicemails,
  markThreadRead,
  markVoicemailRead,
  replyThread,
  voicemailAudioUrl,
  type Thread,
  type ThreadMessage,
  type Voicemail,
} from "./phoneApi";
import { fmtPhone, timeAgo } from "./admin";
import { fetchTemplates } from "./api";

const when = (iso?: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(+d)
    ? ""
    : d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};

export function InboxView(props: { onOpenLead: (id: number) => void }) {
  const [mode, setMode] = useState<"sms" | "voicemail">("sms");
  const [threads, setThreads] = useState<Thread[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null); // phone10
  const [vms, setVms] = useState<Voicemail[] | null>(null);
  const [vmUnread, setVmUnread] = useState(0);
  // non-admin mailbox scope: the assigned numbers this inbox is limited to
  const [scope, setScope] = useState<{ numbers: string[] } | null>(null);

  const loadThreads = useCallback(() => {
    fetchThreads()
      .then((d) => {
        setThreads(d.threads);
        setScope(d.scope ?? null);
      })
      .catch(() => setThreads([]));
  }, []);
  const loadVms = useCallback(() => {
    fetchVoicemails().then((d) => { setVms(d.voicemails); setVmUnread(d.unread); }).catch(() => setVms([]));
  }, []);
  useEffect(() => {
    loadThreads();
    loadVms();
    const t = setInterval(() => { loadThreads(); loadVms(); }, 20000);
    return () => clearInterval(t);
  }, [loadThreads, loadVms]);

  useEffect(() => {
    if (mode === "sms" && !selected && threads?.length) setSelected(threads[0].phone10);
  }, [mode, threads, selected]);

  const smsUnread = useMemo(() => (threads ?? []).reduce((n, t) => n + (t.unread > 0 ? 1 : 0), 0), [threads]);
  const active = (threads ?? []).find((t) => t.phone10 === selected) ?? null;

  return (
    <div className="min-h-0 flex-1">
      <div className="mx-auto flex h-full w-full max-w-[1440px] gap-5 px-6 py-5">
        {/* -------- pane 1: threads / voicemail list -------- */}
        <div className="flex w-[340px] shrink-0 flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
          <div className="border-b border-gray-100 p-3">
            <div className="flex overflow-hidden rounded-lg border border-gray-200">
              {(
                [
                  ["sms", `Messages${smsUnread ? ` · ${smsUnread}` : ""}`],
                  ["voicemail", `Voicemail${vmUnread ? ` · ${vmUnread}` : ""}`],
                ] as const
              ).map(([k, label]) => (
                <button
                  key={k}
                  onClick={() => setMode(k)}
                  className={`flex-1 px-3 py-2 text-[11px] font-semibold transition-colors ${
                    mode === k ? "bg-gray-900 text-white" : "bg-white text-gray-500 hover:bg-gray-50"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            {scope && (
              <p className="m-0 mt-2 px-1 text-[10px] leading-snug text-gray-400">
                {scope.numbers.length
                  ? `Your numbers: ${scope.numbers.map(fmtPhone).join(", ")}`
                  : "No numbers assigned to you yet — an admin can assign one in Twilio → Assign & Route."}
              </p>
            )}
          </div>

          <div className="scroll min-h-0 flex-1 overflow-y-auto">
            {mode === "sms" ? (
              !threads ? (
                <ListHint>Loading…</ListHint>
              ) : threads.length === 0 ? (
                <ListHint>No conversations yet — texts to and from your numbers appear here.</ListHint>
              ) : (
                threads.map((t) => (
                  <button
                    key={t.phone10}
                    onClick={() => setSelected(t.phone10)}
                    className={`flex w-full items-start gap-3 border-b border-gray-50 px-4 py-3 text-left transition-colors ${
                      selected === t.phone10 ? "bg-blue-50/60" : "hover:bg-gray-50"
                    }`}
                  >
                    <div className={`mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-full text-[11px] font-bold ${
                      t.unread ? "bg-blue-600 text-white" : "bg-gray-100 text-gray-500"
                    }`}>
                      {(t.lead?.title || fmtPhone(t.phone))[0]?.toUpperCase()}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline gap-2">
                        <span className={`truncate text-xs ${t.unread ? "font-bold text-gray-900" : "font-semibold text-gray-700"}`}>
                          {t.lead?.title?.split("·")[0]?.trim() || fmtPhone(t.phone)}
                        </span>
                        <span className="ml-auto shrink-0 text-[10px] text-gray-400">{timeAgo(t.last_at)}</span>
                      </div>
                      <div className="mt-0.5 flex items-center gap-1.5">
                        {t.last_dir === "out" && <span className="text-[10px] text-gray-300">You:</span>}
                        <span className={`truncate text-[11px] ${t.unread ? "font-medium text-gray-700" : "text-gray-400"}`}>
                          {t.last_body || "…"}
                        </span>
                        {t.unread > 0 && (
                          <span className="ml-auto grid h-4 min-w-[16px] shrink-0 place-items-center rounded-full bg-blue-600 px-1 text-[9px] font-bold text-white">
                            {t.unread}
                          </span>
                        )}
                      </div>
                    </div>
                  </button>
                ))
              )
            ) : !vms ? (
              <ListHint>Loading…</ListHint>
            ) : vms.length === 0 ? (
              <ListHint>No voicemails — missed inbound calls that leave a message appear here.</ListHint>
            ) : (
              vms.map((v) => <VoicemailRow key={v.id} vm={v} onRead={loadVms} onOpenLead={props.onOpenLead} />)
            )}
          </div>
        </div>

        {/* -------- panes 2+3: conversation + context -------- */}
        {mode === "sms" ? (
          <ThreadPane
            thread={active}
            onOpenLead={props.onOpenLead}
            onActivity={loadThreads}
          />
        ) : (
          <div className="grid flex-1 place-items-center rounded-2xl border border-dashed border-gray-200 text-xs text-gray-400">
            Select the Messages tab to open a conversation — voicemails play inline on the left.
          </div>
        )}
      </div>
    </div>
  );
}

function ListHint({ children }: { children: React.ReactNode }) {
  return <div className="px-5 py-10 text-center text-xs leading-relaxed text-gray-400">{children}</div>;
}

/* ------------------------------ voicemail row ------------------------------ */

function VoicemailRow(props: { vm: Voicemail; onRead: () => void; onOpenLead: (id: number) => void }) {
  const { vm } = props;
  const [open, setOpen] = useState(false);
  const unread = !vm.read_at;
  const toggle = () => {
    setOpen((o) => !o);
    if (unread) markVoicemailRead(vm.id).then(props.onRead).catch(() => {});
  };
  return (
    <div className={`border-b border-gray-50 ${unread ? "bg-blue-50/40" : ""}`}>
      <button onClick={toggle} className="flex w-full items-start gap-3 px-4 py-3 text-left transition-colors hover:bg-gray-50">
        <div className={`mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-full ${unread ? "bg-violet-600 text-white" : "bg-gray-100 text-gray-500"}`}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} className="h-4 w-4">
            <circle cx="6.5" cy="12" r="2.8" />
            <circle cx="17.5" cy="12" r="2.8" />
            <path d="M6.5 14.8h11" />
          </svg>
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2">
            <span className={`text-xs ${unread ? "font-bold text-gray-900" : "font-semibold text-gray-700"}`}>
              {fmtPhone(vm.from_phone)}
            </span>
            <span className="ml-auto shrink-0 text-[10px] text-gray-400">{timeAgo(vm.created_at)}</span>
          </div>
          <div className="mt-0.5 flex items-center gap-2 text-[11px] text-gray-400">
            <span>{vm.duration_secs ?? 0}s</span>
            {vm.read_by && <span>· heard by {vm.read_by}</span>}
          </div>
          {vm.transcription && (
            <p className={`mt-1 text-[11px] leading-relaxed text-gray-500 ${open ? "" : "line-clamp-2"}`}>
              “{vm.transcription}”
            </p>
          )}
        </div>
      </button>
      {open && (
        <div className="px-4 pb-3 pl-16">
          <audio controls preload="none" src={voicemailAudioUrl(vm.id)} className="h-8 w-full" />
        </div>
      )}
    </div>
  );
}

/* ------------------------------- thread pane ------------------------------- */

function ThreadPane(props: {
  thread: Thread | null;
  onOpenLead: (id: number) => void;
  onActivity: () => void;
}) {
  const { thread } = props;
  const [messages, setMessages] = useState<ThreadMessage[] | null>(null);
  const [suppressed, setSuppressed] = useState(false);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [templates, setTemplates] = useState<{ id: number; title: string; preview: string }[]>([]);
  const [tplOpen, setTplOpen] = useState(false);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const load = useCallback(() => {
    if (!thread) return;
    fetchThread(thread.phone10)
      .then((d) => { setMessages(d.messages); setSuppressed(d.suppressed); })
      .catch(() => setMessages([]));
  }, [thread?.phone10]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setMessages(null);
    setError(null);
    load();
    if (thread && thread.unread > 0) markThreadRead(thread.phone10).then(props.onActivity).catch(() => {});
    const t = setInterval(load, 12000);
    return () => clearInterval(t);
  }, [thread?.phone10]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    fetchTemplates().then(setTemplates).catch(() => {});
  }, []);
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages?.length]);

  const send = () => {
    if (!thread || !draft.trim() || sending) return;
    setSending(true);
    setError(null);
    replyThread(thread.phone10, draft.trim())
      .then(() => { setDraft(""); load(); props.onActivity(); })
      .catch((e) => setError(String(e.message || e)))
      .finally(() => setSending(false));
  };

  if (!thread) {
    return (
      <div className="grid flex-1 place-items-center rounded-2xl border border-dashed border-gray-200 text-xs text-gray-400">
        Select a conversation.
      </div>
    );
  }

  return (
    <>
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
        <header className="flex items-center gap-3 border-b border-gray-100 px-5 py-3">
          <div>
            <div className="text-sm font-bold text-gray-900">
              {thread.lead?.title?.split("·")[0]?.trim() || fmtPhone(thread.phone)}
            </div>
            <div className="font-mono text-[11px] tnum text-gray-400">{fmtPhone(thread.phone)}</div>
          </div>
          {suppressed && (
            <span className="rounded-full border border-rose-200 bg-rose-50 px-2.5 py-1 text-[10px] font-bold text-rose-600">
              ⛔ Opted out — replies blocked
            </span>
          )}
          <div className="ml-auto text-[11px] text-gray-400">{thread.total} messages</div>
        </header>

        <div className="scroll min-h-0 flex-1 space-y-2.5 overflow-y-auto bg-gray-50/50 px-5 py-4">
          {!messages ? (
            <div className="py-10 text-center text-xs text-gray-400">Loading…</div>
          ) : (
            messages.map((m) => (
              <div key={`${m.dir}-${m.id}`} className={`flex ${m.dir === "out" ? "justify-end" : "justify-start"}`}>
                <div
                  className={`max-w-[70%] rounded-2xl px-3.5 py-2 text-xs leading-relaxed shadow-sm ${
                    m.dir === "out"
                      ? "rounded-br-md bg-blue-600 text-white"
                      : "rounded-bl-md border border-gray-200 bg-white text-gray-800"
                  }`}
                >
                  <p className="whitespace-pre-wrap break-words">{m.body}</p>
                  <div className={`mt-1 flex items-center gap-1.5 text-[9px] ${m.dir === "out" ? "text-blue-100" : "text-gray-400"}`}>
                    <span>{when(m.at)}</span>
                    {m.dir === "out" && m.agent && <span>· {m.agent}</span>}
                    {m.dir === "out" && m.status && <span>· {m.status}</span>}
                  </div>
                </div>
              </div>
            ))
          )}
          <div ref={bottomRef} />
        </div>

        <footer className="border-t border-gray-100 p-3">
          {error && <div className="mb-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-[11px] text-rose-600">{error}</div>}
          <div className="flex items-end gap-2">
            <div className="relative">
              <button
                onClick={() => setTplOpen((o) => !o)}
                title="Insert a template"
                className="grid h-9 w-9 place-items-center rounded-lg border border-gray-200 text-gray-400 transition-colors hover:bg-gray-50 hover:text-gray-700"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} className="h-4 w-4">
                  <path d="M4 6h16M4 12h10M4 18h7" />
                </svg>
              </button>
              {tplOpen && templates.length > 0 && (
                <div className="absolute bottom-11 left-0 z-20 w-72 overflow-hidden rounded-xl border border-gray-200 bg-white shadow-lg">
                  {templates.slice(0, 6).map((t) => (
                    <button
                      key={t.id}
                      onClick={() => { setDraft(t.preview); setTplOpen(false); }}
                      className="block w-full border-b border-gray-50 px-3 py-2 text-left transition-colors last:border-0 hover:bg-gray-50"
                    >
                      <div className="text-[11px] font-semibold text-gray-800">{t.title}</div>
                      <div className="truncate text-[10px] text-gray-400">{t.preview}</div>
                    </button>
                  ))}
                </div>
              )}
            </div>
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
              }}
              rows={1}
              placeholder={suppressed ? "This number opted out — sending is blocked" : "Write a message…  (Enter to send)"}
              disabled={suppressed}
              className="max-h-28 min-h-[36px] flex-1 resize-y rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-800 placeholder-gray-300 outline-none transition-colors focus:border-blue-400 disabled:bg-gray-50"
            />
            <button
              onClick={send}
              disabled={suppressed || sending || !draft.trim()}
              className="grid h-9 w-9 place-items-center rounded-lg bg-blue-600 text-white shadow-sm transition-colors hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} className="h-4 w-4">
                <path d="m22 2-7 20-4-9-9-4 20-7z" />
              </svg>
            </button>
          </div>
          <p className="mt-1.5 text-[10px] text-gray-300">
            Compliance-gated: suppression + 8am–9pm recipient-local window checked at send; STOP footer appended.
          </p>
        </footer>
      </div>

      {/* -------- pane 3: lead context -------- */}
      <div className="hidden w-[280px] shrink-0 flex-col gap-4 xl:flex">
        <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
          <div className="mx-auto mb-3 grid h-14 w-14 place-items-center rounded-full bg-gray-100 text-lg font-bold text-gray-500">
            {(thread.lead?.title || fmtPhone(thread.phone))[0]?.toUpperCase()}
          </div>
          <div className="text-center">
            <div className="text-sm font-bold text-gray-900">
              {thread.lead?.title?.split("·")[0]?.trim() || "Unknown contact"}
            </div>
            <div className="mt-0.5 font-mono text-[11px] tnum text-gray-400">{fmtPhone(thread.phone)}</div>
          </div>
          {thread.lead ? (
            <button
              onClick={() => props.onOpenLead(thread.lead!.podio_item_id)}
              className="mt-4 w-full rounded-lg bg-gray-900 px-3 py-2 text-xs font-semibold text-white shadow-sm transition-colors hover:bg-gray-800"
            >
              Open lead on the Desk →
            </button>
          ) : (
            <p className="mt-4 text-center text-[11px] leading-relaxed text-gray-400">
              No seller lead matches this number.
            </p>
          )}
        </div>
        {thread.lead?.title && (
          <div className="rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
            <div className="mb-1.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">Lead</div>
            <p className="text-xs leading-relaxed text-gray-600">{thread.lead.title}</p>
          </div>
        )}
      </div>
    </>
  );
}
