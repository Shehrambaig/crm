import { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchChat,
  postChat,
  postChatRead,
  type ChatMessage,
  type StreamEvent,
} from "./api";

/* ============================================================================
 * Team chat rail — docked left of the content on EVERY tab (per user request):
 * expanded it's a full message panel with an @mention composer; minimized it's
 * a slim strip that keeps counting unread messages. One channel; mentions are
 * highlighted inline and fire the recipient's bell notification (backend).
 * ========================================================================== */

const cx = (...xs: (string | false | null | undefined)[]) => xs.filter(Boolean).join(" ");

const TINTS = [
  "bg-violet-100 text-violet-700",
  "bg-sky-100 text-sky-700",
  "bg-amber-100 text-amber-700",
  "bg-rose-100 text-rose-700",
  "bg-emerald-100 text-emerald-700",
  "bg-indigo-100 text-indigo-700",
] as const;
const tintFor = (s: string) => TINTS[[...s].reduce((a, c) => a + c.charCodeAt(0), 0) % TINTS.length];
const monogram = (name: string) => {
  const w = name.trim().split(/\s+/).filter(Boolean);
  return ((w[0]?.[0] ?? "") + (w[1]?.[0] ?? "")).toUpperCase() || "?";
};

const timeLabel = (iso: string) => {
  const d = new Date(iso);
  const today = new Date().toDateString() === d.toDateString();
  return today
    ? d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
};

/** Body text with @Name runs highlighted (case-insensitive, longest-first). */
function Body({ text, mentions, me }: { text: string; mentions: string[]; me: string }) {
  const parts = useMemo(() => {
    if (!mentions.length) return [text];
    const names = [...mentions].sort((a, b) => b.length - a.length);
    const firsts = names.map((n) => n.split(" ")[0]);
    const pat = [...names, ...firsts].map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    return text.split(new RegExp(`(@(?:${pat}))`, "ig"));
  }, [text, mentions]);
  return (
    <>
      {parts.map((p, i) =>
        p.startsWith("@") ? (
          <mark
            key={i}
            className={cx(
              "rounded px-0.5 font-semibold",
              p.slice(1).toLowerCase().startsWith(me.split(" ")[0].toLowerCase())
                ? "bg-emerald-100 text-emerald-800"
                : "bg-violet-100 text-violet-700",
            )}
          >
            {p}
          </mark>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </>
  );
}

export function ChatRail(props: {
  user: { name: string; email?: string | null };
  /** Latest chat StreamEvent from the app's SSE connection. */
  chatEvent: StreamEvent | null;
}) {
  const [open, setOpen] = useState(() => localStorage.getItem("crm.chat.open") !== "0");
  const [msgs, setMsgs] = useState<ChatMessage[]>([]);
  const [roster, setRoster] = useState<{ email: string; name: string }[]>([]);
  const [lastRead, setLastRead] = useState(0);
  const [draft, setDraft] = useState("");
  const [mentionQ, setMentionQ] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const myEmail = (props.user.email || "").toLowerCase();

  const toggle = () =>
    setOpen((o) => {
      localStorage.setItem("crm.chat.open", o ? "0" : "1");
      return !o;
    });

  useEffect(() => {
    fetchChat()
      .then((r) => {
        setMsgs(r.messages);
        setRoster(r.roster);
        setLastRead(r.last_read_id);
      })
      .catch(() => {});
  }, []);

  // live messages ride the app-wide SSE stream
  useEffect(() => {
    const m = props.chatEvent?.message;
    if (!m) return;
    setMsgs((cur) => (cur.some((x) => x.id === m.id) ? cur : [...cur, m]));
  }, [props.chatEvent]);

  const latestId = msgs.length ? msgs[msgs.length - 1].id : 0;
  const unread = msgs.filter((m) => m.id > lastRead && m.author_email !== myEmail).length;

  // reading = rail open and messages present → advance the cursor
  useEffect(() => {
    if (!open || !latestId || latestId <= lastRead) return;
    setLastRead(latestId);
    postChatRead(latestId).catch(() => {});
  }, [open, latestId, lastRead]);

  // pin to bottom on new messages
  useEffect(() => {
    if (open) listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [msgs.length, open]);

  const send = async () => {
    const body = draft.trim();
    if (!body) return;
    setDraft("");
    const r = await postChat(body);
    if (!r.ok) setDraft(body); // failed — give the text back
  };

  // @mention autocomplete: token being typed after "@"
  const onDraft = (v: string) => {
    setDraft(v);
    const m = /(?:^|\s)@([\w ]{0,24})$/.exec(v);
    setMentionQ(m ? m[1].toLowerCase() : null);
  };
  const suggestions = useMemo(() => {
    if (mentionQ === null) return [];
    return roster
      .filter((r) => r.name.toLowerCase().includes(mentionQ) && r.email !== myEmail)
      .slice(0, 5);
  }, [mentionQ, roster, myEmail]);
  const pick = (name: string) => {
    setDraft((d) => d.replace(/@([\w ]{0,24})$/, `@${name} `));
    setMentionQ(null);
    inputRef.current?.focus();
  };

  /* ------------------------------------------------ collapsed: slim strip */
  if (!open) {
    return (
      <div className="flex w-[52px] shrink-0 flex-col items-center pt-5">
        <button
          onClick={toggle}
          title="Team chat"
          aria-label={`Team chat — ${unread} unread`}
          className="relative grid h-11 w-11 place-items-center rounded-full border border-white bg-white/70 text-gray-500 shadow-[0_1px_2px_rgba(16,24,40,0.05)] transition-all hover:bg-white hover:text-gray-900"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" className="h-[18px] w-[18px]">
            <path d="M21 11a8 8 0 0 1-8 8H4l1.5-3A8 8 0 1 1 21 11z" />
          </svg>
          {unread > 0 && (
            <span className="absolute -right-1.5 -top-1 grid h-[18px] min-w-[18px] place-items-center rounded-full bg-red-500 px-1 text-[10px] font-bold text-white ring-2 ring-canvas">
              {unread > 99 ? "99+" : unread}
            </span>
          )}
        </button>
      </div>
    );
  }

  /* ------------------------------------------------- expanded: full panel */
  return (
    <div className="flex w-[300px] shrink-0 flex-col py-4 pl-1 pr-0.5">
      <div className="flex min-h-0 flex-1 flex-col rounded-[28px] bg-white/85 shadow-[0_10px_30px_-15px_rgba(30,40,80,0.15)] backdrop-blur-md">
        {/* header */}
        <div className="flex items-center gap-2 px-4 pb-2 pt-4">
          <h2 className="text-[15px] font-bold tracking-[-0.01em] text-gray-900">Team chat</h2>
          {unread > 0 && (
            <span className="rounded-full bg-red-500 px-2 py-px text-[10px] font-bold text-white">{unread}</span>
          )}
          <div className="flex-1" />
          <button
            onClick={toggle}
            title="Minimize chat"
            className="grid h-7 w-7 place-items-center rounded-full text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" className="h-3.5 w-3.5">
              <path d="m15 6-6 6 6 6" />
            </svg>
          </button>
        </div>

        {/* messages */}
        <div ref={listRef} className="scroll min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-2">
          {msgs.length === 0 && (
            <p className="pt-8 text-center text-[12px] text-gray-400">
              No messages yet — say hi, or tag someone with @name.
            </p>
          )}
          {msgs.map((m, i) => {
            const name = m.author_name || m.author_email.split("@")[0];
            const mine = m.author_email === myEmail;
            const compact = i > 0 && msgs[i - 1].author_email === m.author_email;
            return (
              <div key={m.id} className={cx("flex gap-2.5", compact && "-mt-2")}>
                {compact ? (
                  <span className="w-7 shrink-0" />
                ) : (
                  <span className={cx("grid h-7 w-7 shrink-0 place-items-center rounded-full text-[10px] font-bold", tintFor(name))}>
                    {monogram(name)}
                  </span>
                )}
                <div className="min-w-0 flex-1">
                  {!compact && (
                    <p className="m-0 flex items-baseline gap-2">
                      <span className={cx("text-[12px] font-bold", mine ? "text-emerald-700" : "text-gray-900")}>
                        {mine ? "You" : name}
                      </span>
                      <span className="text-[10px] tabular-nums text-gray-300">{timeLabel(m.created_at)}</span>
                    </p>
                  )}
                  <p className="m-0 whitespace-pre-wrap break-words text-[12.5px] leading-snug text-gray-700">
                    <Body text={m.body} mentions={m.mentions} me={props.user.name} />
                  </p>
                </div>
              </div>
            );
          })}
        </div>

        {/* composer */}
        <div className="relative px-3 pb-3 pt-1">
          {suggestions.length > 0 && (
            <div className="absolute bottom-full left-3 right-3 mb-1 overflow-hidden rounded-2xl bg-white shadow-[0_12px_32px_-8px_rgba(16,24,40,0.25)] ring-1 ring-gray-100">
              {suggestions.map((s) => (
                <button
                  key={s.email}
                  onClick={() => pick(s.name)}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-gray-50"
                >
                  <span className={cx("grid h-6 w-6 place-items-center rounded-full text-[9px] font-bold", tintFor(s.name))}>
                    {monogram(s.name)}
                  </span>
                  <span className="text-[12px] font-semibold text-gray-800">{s.name}</span>
                </button>
              ))}
            </div>
          )}
          <div className="flex items-end gap-2 rounded-2xl border border-gray-100 bg-white px-3 py-2">
            <textarea
              ref={inputRef}
              value={draft}
              onChange={(e) => onDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  if (suggestions.length > 0) pick(suggestions[0].name);
                  else send();
                }
              }}
              placeholder="Message the team… @name to tag"
              rows={1}
              className="max-h-24 min-h-[22px] flex-1 resize-none bg-transparent text-[12.5px] text-gray-800 outline-none placeholder:text-gray-300"
            />
            <button
              onClick={send}
              disabled={!draft.trim()}
              aria-label="Send"
              className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-900 text-white transition-colors hover:bg-black disabled:opacity-30"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5">
                <path d="m22 2-7 20-4-9-9-4z" /><path d="M22 2 11 13" />
              </svg>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
