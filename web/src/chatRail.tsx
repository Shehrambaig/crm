import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AgentAvatar } from "./avatar";
import {
  fetchChat,
  postChat,
  postChatRead,
  type ChatMessage,
  type SlackMessage,
  type StreamEvent,
} from "./api";
import {
  disconnectSlack,
  fetchSlackChannels,
  fetchSlackMessages,
  fetchSlackStatus,
  sendSlackMessage,
  slackConnectUrl,
  type SlackChannel,
  type SlackStatus,
} from "./slackApi";

/* ============================================================================
 * Team chat rail — docked left of the content on EVERY tab. It hosts multiple
 * conversations behind a switcher: the internal "Team" channel (crm.chat_messages,
 * @mentions + bells) PLUS each connected Slack channel. Slack messages appear
 * right here in the same rail; replies post back to Slack as the agent (their own
 * connected Slack account — see app/slack_bridge.py). Everything is live over the
 * app-wide SSE stream ({event:"chat"} and {event:"slack"}).
 * ========================================================================== */

const cx = (...xs: (string | false | null | undefined)[]) => xs.filter(Boolean).join(" ");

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

const mergeSlack = (prev: SlackMessage[], incoming: SlackMessage[]): SlackMessage[] => {
  const byTs = new Map<string, SlackMessage>();
  for (const m of [...prev, ...incoming]) byTs.set(m.slack_ts, m);
  return [...byTs.values()].sort((a, b) => a.id - b.id);
};

export function ChatRail(props: {
  user: { name: string; email?: string | null };
  /** Latest {event:"chat"} StreamEvent from the app's SSE connection. */
  chatEvent: StreamEvent | null;
  /** Latest {event:"slack"} StreamEvent from the app's SSE connection. */
  slackEvent: StreamEvent | null;
}) {
  const [open, setOpen] = useState(() => localStorage.getItem("crm.chat.open") !== "0");
  const [msgs, setMsgs] = useState<ChatMessage[]>([]);
  const [roster, setRoster] = useState<{ email: string; name: string }[]>([]);
  const [lastRead, setLastRead] = useState(0);
  const [draft, setDraft] = useState("");
  const [mentionQ, setMentionQ] = useState<string | null>(null);
  // conversations: "team" | a Slack channel id
  const [active, setActive] = useState<string>("team");
  const [slack, setSlack] = useState<SlackStatus | null>(null);
  const [channels, setChannels] = useState<SlackChannel[]>([]);
  const [slackMsgs, setSlackMsgs] = useState<SlackMessage[]>([]);
  const [unseen, setUnseen] = useState<Record<string, boolean>>({});
  const [slackErr, setSlackErr] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  // filters (search text + from-date) — server-backed so they hit stored history
  const [query, setQuery] = useState("");
  const [since, setSince] = useState("");
  const [showFilter, setShowFilter] = useState(false);
  const [searchMsgs, setSearchMsgs] = useState<ChatMessage[]>([]);
  const [searchSlack, setSearchSlack] = useState<SlackMessage[]>([]);
  const filtering = query.trim() !== "" || since !== "";
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const myEmail = (props.user.email || "").toLowerCase();
  const onTeam = active === "team";

  const toggle = () =>
    setOpen((o) => {
      localStorage.setItem("crm.chat.open", o ? "0" : "1");
      return !o;
    });

  // --- team chat: initial load ---
  useEffect(() => {
    fetchChat()
      .then((r) => {
        setMsgs(r.messages);
        setRoster(r.roster);
        setLastRead(r.last_read_id);
      })
      .catch(() => {});
  }, []);

  // --- slack: status (+ channels once connected); strip the OAuth return param ---
  const loadSlack = useCallback(async () => {
    const st = await fetchSlackStatus();
    setSlack(st);
    if (st.connected) setChannels(await fetchSlackChannels());
    else setChannels([]);
  }, []);
  useEffect(() => {
    loadSlack();
    const q = new URLSearchParams(location.search);
    const s = q.get("slack");
    if (s === "error") setSlackErr("Couldn't connect Slack — please try again.");
    if (s === "connected" || s === "error") {
      q.delete("slack");
      history.replaceState(null, "", location.pathname + (q.toString() ? `?${q}` : ""));
    }
  }, [loadSlack]);

  // --- load a Slack channel's history when it becomes active ---
  useEffect(() => {
    if (onTeam) return;
    let alive = true;
    fetchSlackMessages(active).then((ms) => alive && setSlackMsgs(ms));
    setUnseen((u) => (u[active] ? { ...u, [active]: false } : u));
    return () => {
      alive = false;
    };
  }, [active, onTeam]);

  // --- live: team messages ---
  useEffect(() => {
    const m = props.chatEvent?.message;
    if (!m || !("mentions" in m)) return; // ChatMessage
    setMsgs((cur) => (cur.some((x) => x.id === m.id) ? cur : [...cur, m]));
  }, [props.chatEvent]);

  // --- live: slack messages (merge into the open channel, else flag the pill) ---
  useEffect(() => {
    const m = props.slackEvent?.message;
    if (!m || !("channel_id" in m)) return; // SlackMessage
    if (m.channel_id === active) setSlackMsgs((cur) => mergeSlack(cur, [m]));
    else setUnseen((u) => ({ ...u, [m.channel_id]: true }));
  }, [props.slackEvent, active]);

  const latestId = msgs.length ? msgs[msgs.length - 1].id : 0;
  const myFull = props.user.name.toLowerCase();
  const myFirst = myFull.split(" ")[0];
  const mentionsMe = (m: ChatMessage) =>
    m.mentions.some((n) => {
      const nl = n.toLowerCase();
      return nl === myFull || nl.split(" ")[0] === myFirst;
    });
  const teamUnread = msgs.filter((m) => m.id > lastRead && m.author_email !== myEmail).length;
  // The red count on the chat icon = @-mentions of you (tags), like the inbox badge.
  const tagCount = msgs.filter((m) => m.id > lastRead && m.author_email !== myEmail && mentionsMe(m)).length;
  const slackUnseen = Object.values(unseen).filter(Boolean).length;
  // A neutral dot signals other unread/activity when you have no unread tags.
  const hasOtherActivity = teamUnread - tagCount > 0 || slackUnseen > 0;

  // team read cursor (only while viewing the live team channel, not a filtered view)
  useEffect(() => {
    if (!open || !onTeam || filtering || !latestId || latestId <= lastRead) return;
    setLastRead(latestId);
    postChatRead(latestId).catch(() => {});
  }, [open, onTeam, filtering, latestId, lastRead]);

  // filters run server-side over stored history (debounced)
  useEffect(() => {
    if (!filtering) return;
    let alive = true;
    const t = setTimeout(() => {
      if (onTeam) fetchChat({ q: query, since, limit: 200 }).then((r) => alive && setSearchMsgs(r.messages)).catch(() => {});
      else fetchSlackMessages(active, { q: query, since, limit: 200 }).then((ms) => alive && setSearchSlack(ms)).catch(() => {});
    }, 250);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [filtering, query, since, onTeam, active]);

  // pin to bottom on new messages
  useEffect(() => {
    if (open) listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [msgs.length, slackMsgs.length, searchMsgs.length, searchSlack.length, filtering, active, open]);

  const send = async () => {
    const body = draft.trim();
    if (!body || sending) return;
    if (onTeam) {
      setDraft("");
      const r = await postChat(body);
      if (!r.ok) setDraft(body);
      return;
    }
    // Slack channel
    setSending(true);
    setSlackErr(null);
    const r = await sendSlackMessage(active, body);
    setSending(false);
    if (!r.ok) {
      setSlackErr(r.error || "Failed to send");
      return;
    }
    setDraft("");
    if (r.message) setSlackMsgs((cur) => mergeSlack(cur, [r.message!]));
  };

  // @mention autocomplete (team channel only)
  const onDraft = (v: string) => {
    setDraft(v);
    if (!onTeam) return;
    const m = /(?:^|\s)@([\w ]{0,24})$/.exec(v);
    setMentionQ(m ? m[1].toLowerCase() : null);
  };
  const suggestions = useMemo(() => {
    if (!onTeam || mentionQ === null) return [];
    return roster
      .filter((r) => r.name.toLowerCase().includes(mentionQ) && r.email !== myEmail)
      .slice(0, 5);
  }, [onTeam, mentionQ, roster, myEmail]);
  const pick = (name: string) => {
    setDraft((d) => d.replace(/@([\w ]{0,24})$/, `@${name} `));
    setMentionQ(null);
    inputRef.current?.focus();
  };

  const activeChannel = channels.find((c) => c.id === active) || null;
  const convLabel = onTeam ? "Team chat" : `# ${activeChannel?.name || active}`;

  /* ------------------------------------------------ collapsed: slim strip */
  if (!open) {
    return (
      <div className="flex w-[52px] shrink-0 flex-col items-center pt-5">
        <button
          onClick={toggle}
          title="Team chat"
          aria-label={`Team chat — ${tagCount} tag${tagCount === 1 ? "" : "s"}`}
          className="relative grid h-11 w-11 place-items-center rounded-full border border-white bg-white/70 text-gray-500 shadow-[0_1px_2px_rgba(16,24,40,0.05)] transition-all hover:bg-white hover:text-gray-900"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" className="h-[18px] w-[18px]">
            <path d="M21 11a8 8 0 0 1-8 8H4l1.5-3A8 8 0 1 1 21 11z" />
          </svg>
          {tagCount > 0 ? (
            <span className="absolute -right-1.5 -top-1 grid h-[18px] min-w-[18px] place-items-center rounded-full bg-red-500 px-1 text-[10px] font-bold text-white ring-2 ring-canvas">
              {tagCount > 99 ? "99+" : tagCount}
            </span>
          ) : hasOtherActivity ? (
            <span className="absolute right-0 top-0 h-2.5 w-2.5 rounded-full bg-gray-400 ring-2 ring-canvas" />
          ) : null}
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
          <h2 className="truncate text-[15px] font-bold tracking-[-0.01em] text-gray-900">{convLabel}</h2>
          {onTeam && tagCount > 0 && (
            <span title={`${tagCount} tag${tagCount === 1 ? "" : "s"}`} className="rounded-full bg-red-500 px-2 py-px text-[10px] font-bold text-white">
              {tagCount}
            </span>
          )}
          <div className="flex-1" />
          <button
            onClick={() => setShowFilter((s) => !s)}
            title="Search / filter"
            className={cx(
              "grid h-7 w-7 place-items-center rounded-full transition-colors",
              showFilter || filtering ? "bg-gray-900 text-white" : "text-gray-400 hover:bg-gray-100 hover:text-gray-700",
            )}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5">
              <circle cx="11" cy="11" r="7" />
              <path d="m21 21-3.5-3.5" />
            </svg>
          </button>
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

        {/* conversation switcher: Team + Slack channels (+ connect) */}
        <div className="scroll flex items-center gap-1.5 overflow-x-auto px-4 pb-2">
          <ConvPill label="Team" active={onTeam} onClick={() => setActive("team")} />
          {channels.map((c) => (
            <ConvPill
              key={c.id}
              label={`#${c.name || c.id}`}
              active={active === c.id}
              dot={!!unseen[c.id]}
              onClick={() => setActive(c.id)}
            />
          ))}
          {slack?.configured && !slack.connected && (
            <a
              href={slackConnectUrl}
              className="shrink-0 whitespace-nowrap rounded-full border border-violet-200 bg-violet-50 px-2.5 py-1 text-[11px] font-semibold text-violet-700 transition hover:bg-violet-100"
            >
              + Connect Slack
            </a>
          )}
        </div>

        {/* search / date filter */}
        {showFilter && (
          <div className="space-y-1.5 px-4 pb-2">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={onTeam ? "Search team chat…" : "Search this channel…"}
              className="w-full rounded-xl border border-gray-200 bg-white px-3 py-1.5 text-[12px] outline-none focus:border-violet-400"
            />
            <div className="flex items-center gap-1.5">
              <label className="text-[10px] font-semibold uppercase tracking-wide text-gray-400">From</label>
              <input
                type="date"
                value={since}
                onChange={(e) => setSince(e.target.value)}
                className="flex-1 rounded-xl border border-gray-200 bg-white px-2 py-1 text-[11px] text-gray-600 outline-none focus:border-violet-400"
              />
              {filtering && (
                <button
                  onClick={() => { setQuery(""); setSince(""); }}
                  className="rounded-lg px-2 py-1 text-[11px] font-medium text-gray-400 hover:bg-gray-100 hover:text-gray-700"
                >
                  Clear
                </button>
              )}
            </div>
          </div>
        )}

        {/* messages */}
        <div ref={listRef} className="scroll min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-2">
          {filtering && (onTeam ? searchMsgs : searchSlack).length === 0 ? (
            <p className="pt-8 text-center text-[12px] text-gray-400">No matches.</p>
          ) : onTeam ? (
            <TeamMessages msgs={filtering ? searchMsgs : msgs} myEmail={myEmail} me={props.user.name} />
          ) : (
            <SlackMessages msgs={filtering ? searchSlack : slackMsgs} myEmail={myEmail} />
          )}
        </div>

        {/* composer */}
        <div className="relative px-3 pb-3 pt-1">
          {slackErr && !onTeam && <p className="px-1 pb-1 text-[11px] text-rose-600">{slackErr}</p>}
          {suggestions.length > 0 && (
            <div className="absolute bottom-full left-3 right-3 mb-1 overflow-hidden rounded-2xl bg-white shadow-[0_12px_32px_-8px_rgba(16,24,40,0.25)] ring-1 ring-gray-100">
              {suggestions.map((s) => (
                <button
                  key={s.email}
                  onClick={() => pick(s.name)}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-gray-50"
                >
                  <AgentAvatar email={s.email} name={s.name} size={24} textClass="text-[9px]" />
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
              placeholder={onTeam ? "Message the team… @name to tag" : `Message ${convLabel}`}
              rows={1}
              className="max-h-24 min-h-[22px] flex-1 resize-none bg-transparent text-[12.5px] text-gray-800 outline-none placeholder:text-gray-300"
            />
            <button
              onClick={send}
              disabled={!draft.trim() || sending}
              aria-label="Send"
              className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-900 text-white transition-colors hover:bg-black disabled:opacity-30"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5">
                <path d="m22 2-7 20-4-9-9-4z" /><path d="M22 2 11 13" />
              </svg>
            </button>
          </div>
          {!onTeam && slack?.connected && (
            <button
              onClick={() => disconnectSlack().then(loadSlack)}
              className="mt-1 px-1 text-[10px] font-medium text-gray-300 transition hover:text-gray-500"
            >
              Disconnect Slack
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function ConvPill({
  label,
  active,
  dot,
  onClick,
}: {
  label: string;
  active: boolean;
  dot?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      className={cx(
        "relative shrink-0 whitespace-nowrap rounded-full px-2.5 py-1 text-[11px] font-semibold transition",
        active ? "bg-gray-900 text-white" : "bg-gray-100 text-gray-600 hover:bg-gray-200",
      )}
    >
      {label}
      {dot && !active && (
        <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-red-500 ring-2 ring-white" />
      )}
    </button>
  );
}

function TeamMessages({ msgs, myEmail, me }: { msgs: ChatMessage[]; myEmail: string; me: string }) {
  if (msgs.length === 0)
    return (
      <p className="pt-8 text-center text-[12px] text-gray-400">
        No messages yet — say hi, or tag someone with @name.
      </p>
    );
  return (
    <>
      {msgs.map((m, i) => {
        const name = m.author_name || m.author_email.split("@")[0];
        const mine = m.author_email === myEmail;
        const compact = i > 0 && msgs[i - 1].author_email === m.author_email;
        return (
          <div key={m.id} className={cx("flex gap-2.5", compact && "-mt-2")}>
            {compact ? (
              <span className="w-7 shrink-0" />
            ) : (
              <AgentAvatar email={m.author_email} name={name} size={28} textClass="text-[10px]" />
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
                <Body text={m.body} mentions={m.mentions} me={me} />
              </p>
            </div>
          </div>
        );
      })}
    </>
  );
}

function SlackMessages({ msgs, myEmail }: { msgs: SlackMessage[]; myEmail: string }) {
  if (msgs.length === 0)
    return <p className="pt-8 text-center text-[12px] text-gray-400">No messages in this channel yet.</p>;
  return (
    <>
      {msgs.map((m, i) => {
        const name = m.author_name || m.slack_user_id || "Someone";
        const mine = m.direction === "out" || (!!m.author_email && m.author_email === myEmail);
        const compact = i > 0 && (msgs[i - 1].author_name || msgs[i - 1].slack_user_id) === (m.author_name || m.slack_user_id);
        return (
          <div key={m.slack_ts} className={cx("flex gap-2.5", compact && "-mt-2")}>
            {compact ? (
              <span className="w-7 shrink-0" />
            ) : (
              <AgentAvatar email={m.author_email || m.slack_user_id || "?"} name={name} size={28} textClass="text-[10px]" />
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
              <p className="m-0 whitespace-pre-wrap break-words text-[12.5px] leading-snug text-gray-700">{m.body}</p>
            </div>
          </div>
        );
      })}
    </>
  );
}
