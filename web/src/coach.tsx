import { useEffect, useRef, useState, type ReactNode } from "react";
import { motion } from "framer-motion";
import { ChatCircleText, Flag, Lightbulb, Sparkle } from "@phosphor-icons/react";
import { API_BASE, type Lead } from "./api";
import { displayName } from "./lib";
import { getCurrentCall, waitForRemoteStream } from "./dialer";
import { streamTranscript } from "./transcript";

/* ============================================================================
 * NEPQ live coach — the silent co-pilot surfaced during a live seller call.
 *
 * `CoachCard` renders the READ / SAY / WHY anatomy from the backend coach.py
 * shape; `CoachStack` is the bottom-right stack on the Desk; the standalone
 * full-screen surface lives in coachPanel.tsx. Both read `CoachCardData`.
 *
 * DATA SOURCE: `useScriptedCoach` is a faithful stand-in for the design's
 * scripted stream. The real coach is a backend NEPQ service (see coach.py) that
 * will stream cards over a WebSocket — wire it in `useCoach` below and the UI
 * needs no changes. Until then we drive the cards off the call timer so the
 * surface is demonstrable end-to-end.
 * ========================================================================== */

export type CoachTrigger = "objection" | "motivation" | "buying_signal" | "stage_shift";

export interface CoachCardData {
  id: string | number;
  /** Key-moment type — sets the left accent + ⚑ tint. */
  trigger: CoachTrigger;
  /** ⚑ READ — ≤12 words naming what the seller just signaled. */
  read: string;
  /** NEPQ stage badge. */
  stage?: string;
  /** 🗣 SAY — the ONE calibrated question the rep reads aloud verbatim. */
  say: string;
  /** Tone cue from the NEPQ tonal toolkit (§3.1). */
  tone?: string;
  /** 💡 WHY — short rationale. */
  why?: string;
  /** Handbook section citation, e.g. "§8.2". */
  section?: string;
  /** Rep's share of talk time (%), from local mic VAD. >50 turns amber. */
  talkRatio?: number;
  /** Live-coach only: true while tokens are still streaming in (drives the caret and
   * suppresses the typewriter — the stream itself IS the reveal). `undefined` on static
   * cards (demos / scripted panel), where the typewriter still plays. */
  streaming?: boolean;
}

const TRIGGER: Record<
  CoachTrigger,
  { accent: string; chip: string; soft: string; fg: string; label: string }
> = {
  objection: { accent: "bg-rose-500", chip: "bg-rose-100/80 text-rose-700", soft: "bg-rose-50/90", fg: "text-rose-700", label: "OBJECTION" },
  motivation: { accent: "bg-violet-500", chip: "bg-violet-100/80 text-violet-700", soft: "bg-violet-50/90", fg: "text-violet-700", label: "MOTIVATION" },
  buying_signal: { accent: "bg-emerald-500", chip: "bg-emerald-100/80 text-emerald-700", soft: "bg-emerald-50/90", fg: "text-emerald-700", label: "BUYING SIGNAL" },
  stage_shift: { accent: "bg-blue-500", chip: "bg-blue-100/80 text-blue-700", soft: "bg-blue-50/90", fg: "text-blue-700", label: "STAGE SHIFT" },
};

/** Reveal `text` character-by-character when `on`; otherwise show it whole. */
export function useTyped(text: string, on: boolean) {
  const [out, setOut] = useState(on ? "" : text);
  useEffect(() => {
    if (!on) {
      setOut(text);
      return;
    }
    setOut("");
    let i = 0;
    const id = setInterval(() => {
      i += 2;
      setOut(text.slice(0, i));
      if (i >= text.length) clearInterval(id);
    }, 13);
    return () => clearInterval(id);
  }, [text, on]);
  return out;
}

/**
 * CoachCard — the READ / SAY / WHY card pushed at key moments of a live call.
 * `fresh` plays the entrance + types the SAY line in character-by-character.
 */
export function CoachCard({
  card,
  fresh = false,
  actions,
}: {
  card: CoachCardData;
  fresh?: boolean;
  /** Optional footer action row (Pin / Used / Help me). */
  actions?: ReactNode;
}) {
  const t = TRIGGER[card.trigger] ?? TRIGGER.objection;
  // Live cards arrive already animated by the token stream; only static cards (where
  // `streaming` is undefined — demos / scripted panel) get the local typewriter.
  const isLive = card.streaming !== undefined;
  const typed = useTyped(card.say, fresh && !isLive);
  return (
    /* perfect-pixels reference anatomy: frosted card, left accent bar, chip
       header, READ + stage pill, tinted SAY block, lightbulb WHY. */
    <div className="relative overflow-hidden rounded-2xl border border-white bg-white/90 shadow-[0_10px_30px_-15px_rgba(60,60,120,0.25)] backdrop-blur-md">
      <span className={`absolute bottom-3 left-0 top-3 w-[3px] rounded-full ${t.accent}`} />

      {/* header — AI provenance + trigger + talk ratio */}
      <div className="flex items-center gap-2 px-4 pb-2.5 pt-3.5">
        <span className="inline-flex items-center gap-1 rounded-full bg-violet-100/70 px-2.5 py-1 text-[10px] font-bold tracking-[0.08em] text-violet-700">
          <Sparkle size={10} weight="fill" />
          NEPQ COACH
        </span>
        <span className={`rounded-md px-2.5 py-1 text-[10px] font-bold tracking-[0.08em] ${t.chip}`}>{t.label}</span>
        {card.talkRatio != null && (
          <span
            title="Your share of talk time this call (lower is better)"
            className={`ml-auto inline-flex items-center gap-1.5 text-[10px] font-semibold ${card.talkRatio > 50 ? "text-amber-700" : "text-gray-500"}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${card.talkRatio > 50 ? "bg-amber-500" : "bg-emerald-500"}`} />
            {card.talkRatio}% you
          </span>
        )}
      </div>

      <div className="border-t border-gray-100/80 px-4 pb-4 pt-3">
        {/* READ + stage pill */}
        <p className="m-0 text-[13px] leading-snug text-gray-700">
          <Flag size={13} weight="fill" className={`-mt-0.5 mr-1.5 inline-block ${t.fg}`} />
          <span className="font-bold text-gray-900">READ&nbsp;</span>
          {card.read}
        </p>
        {card.stage && (
          <span className="mt-2 inline-flex items-center gap-1.5 rounded-full bg-gray-100 px-2.5 py-1 text-[11px] font-medium text-gray-600">
            <span className={`h-1.5 w-1.5 rounded-full ${t.accent}`} />
            {card.stage}
          </span>
        )}

        {/* SAY — the one line the rep reads aloud */}
        <div className={`mt-3 rounded-2xl p-3.5 ${t.soft}`}>
          <div className="flex items-center justify-between">
            <span className={`flex items-center gap-1.5 text-[11px] font-bold tracking-wider ${t.fg}`}>
              <ChatCircleText size={13} weight="fill" />
              SAY
            </span>
            {card.tone && <span className="text-[11px] italic text-gray-400">{card.tone} tone</span>}
          </div>
          <p className="m-0 mt-2 text-[14px] font-bold leading-snug text-gray-900">
            "{typed}"
            {(card.streaming || (fresh && typed.length < card.say.length)) && (
              <span className="ml-0.5 inline-block h-[1.05em] w-[7px] -translate-y-px animate-pulse bg-gray-900 align-middle" />
            )}
          </p>
        </div>

        {/* WHY */}
        {(card.why || card.section) && (
          <p className="m-0 mt-3 text-[12.5px] leading-snug text-gray-500">
            <Lightbulb size={13} weight="fill" className="-mt-0.5 mr-1.5 inline-block text-amber-500" />
            <span className="font-bold text-gray-800">WHY&nbsp;</span>
            {card.why}
            {card.section && <span className="ml-1.5 font-mono text-gray-400">{card.section}</span>}
          </p>
        )}

        {actions && <div className="mt-3 flex items-center gap-1.5">{actions}</div>}
      </div>
    </div>
  );
}

/**
 * CoachStack — the bottom-right stack on the Desk during a live call. Up to 3
 * cards, newest on top; an "Open full coach ↗" link sits above the stack.
 */
export function CoachStack({ cards, onOpenFullCoach }: { cards: CoachCardData[]; onOpenFullCoach?: () => void }) {
  if (cards.length === 0) return null;
  return (
    <div className="fixed bottom-[60px] right-6 z-40 flex w-[372px] flex-col gap-3">
      <div className="flex items-center justify-end">
        <button
          onClick={onOpenFullCoach}
          className="inline-flex items-center gap-1.5 rounded-full border border-gray-200 bg-white px-2.5 py-1 text-[11px] font-semibold text-gray-500 shadow-sm transition-colors hover:text-gray-800"
        >
          Open full coach ↗
        </button>
      </div>
      {cards.map((c, i) => (
        <motion.div
          key={c.id}
          initial={{ opacity: 0, y: 14 }}
          animate={{ opacity: i === 0 ? 1 : 0.92, y: 0 }}
          transition={{ duration: 0.34, ease: [0.2, 0.8, 0.2, 1] }}
        >
          <CoachCard card={c} fresh={i === 0} />
        </motion.div>
      ))}
    </div>
  );
}

/* ---------------- rep-facing coach on/off switch (persisted per rep) ---------------- */

const COACH_PREF_KEY = "crm.coach.enabled";

/** The rep's coach preference. Persisted across calls/sessions; default ON. Feed it into
 * `useCoach`'s `active` — flipping it mid-call tears down / restarts the transcription +
 * coach socket cleanly (the remote stream resolves immediately on an already-live call). */
export function useCoachEnabled(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => localStorage.getItem(COACH_PREF_KEY) !== "off");
  const set = (v: boolean) => {
    try {
      localStorage.setItem(COACH_PREF_KEY, v ? "on" : "off");
    } catch {
      /* private mode — preference just won't stick */
    }
    setOn(v);
  };
  return [on, set];
}

/** Small pill that enables/disables the live NEPQ coach — render it with the in-call
 * controls so it's available the moment the call connects. */
export function CoachToggle({ on, onChange }: { on: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      onClick={() => onChange(!on)}
      title={on ? "NEPQ coach is listening — click to turn off" : "NEPQ coach is off — click to resume live coaching"}
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[11.5px] font-bold transition-colors ${
        on
          ? "border-violet-200 bg-white/90 text-violet-700 hover:bg-white"
          : "border-gray-200 bg-white/70 text-gray-400 hover:text-gray-600"
      }`}
    >
      <Sparkle size={12} weight="fill" className={on ? "text-violet-500" : "text-gray-300"} />
      Coach {on ? "on" : "off"}
    </button>
  );
}

/* ---------------- live coach source (backend WS + seller transcription) ---------------- */
// The seller profile the backend coach grounds its cards in (kept to what our projection has).
function leadProfile(lead?: Lead | null): Record<string, string> {
  if (!lead) return {};
  const p: Record<string, string> = {};
  const name = displayName(lead);
  if (name) p.name = name;
  if (lead.lead_status) p.lead_status = lead.lead_status;
  if (lead.property_address?.formatted) p.address = lead.property_address.formatted;
  if (lead.seller_asking != null) p.asking_price = String(lead.seller_asking);
  const notes = lead.latest_conv_notes || lead.ai_summary;
  if (notes) p.notes = notes;
  return p;
}

function coachWsUrl(): string {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}${API_BASE}/api/coach/ws`;
}

/**
 * Live coach cards for the active call. Transcribes the seller's audio (AssemblyAI),
 * streams each completed turn to the backend NEPQ coach over a WebSocket, and surfaces
 * a SINGLE coaching card that streams in token-by-token — each new key moment REPLACES
 * the card in place (no growing stack; the rep watches one live card). Returns a 0-or-1
 * element `CoachCardData[]` so existing consumers (`CoachStack`, `coach[0]`) are unchanged.
 */
export function useCoach({ active, lead }: { active: boolean; lead?: Lead | null; callSecs?: number }): CoachCardData[] {
  const [card, setCard] = useState<CoachCardData | null>(null);
  const leadRef = useRef(lead);
  leadRef.current = lead;

  useEffect(() => {
    if (!active) {
      setCard(null);
      return;
    }
    let cancelled = false;
    let stopTranscript: (() => void) | null = null;
    let ws: WebSocket | null = null;

    let wsRetries = 0;
    // Turns that arrive while the socket is still connecting are QUEUED, not dropped —
    // the seller's opening line is often the most coachable one on the call.
    const pending: string[] = [];
    // The Twilio CallSid, once known — bound to the coach socket so the server can save
    // the seller-side live transcript at hangup (works even with recording off).
    let boundSid: string | null = null;
    const bind = () => {
      if (boundSid && ws?.readyState === WebSocket.OPEN)
        ws.send(JSON.stringify({ type: "bind", call_sid: boundSid }));
    };
    // The coach socket must survive blips (nginx reload, network hiccup, a server
    // restart mid-call) — without reconnection the coach just goes silent and the rep
    // has no idea why. Same fresh-socket + backoff pattern as transcript.ts.
    const openWs = () => {
      if (cancelled) return;
      const sock = new WebSocket(coachWsUrl());
      ws = sock;
      sock.onopen = () => {
        wsRetries = 0;
        console.log("[coach] ws connected");
        sock.send(JSON.stringify({ type: "hello", profile: leadProfile(leadRef.current) }));
        bind(); // re-bind the CallSid after a reconnect
        for (const t of pending.splice(0)) sock.send(JSON.stringify({ type: "turn", text: t }));
      };
      sock.onmessage = (m) => {
        let msg: { type?: string; id?: number; card?: Omit<CoachCardData, "id">; message?: string };
        try {
          msg = JSON.parse(m.data);
        } catch {
          return;
        }
        // `skip`/`thinking` keep the current card on screen (the rep always has
        // the last guidance to read). Only a `card` message swaps/updates the card —
        // same id streams in place (READ/SAY/WHY + accent settle as tokens arrive); a new
        // id replaces it (a new key moment), so there's only ever ONE card on screen.
        if (msg.type === "card" && msg.card) {
          if (!(msg.card as { streaming?: boolean }).streaming)
            console.log(`[coach] card #${msg.id}:`, (msg.card as { say?: string }).say);
          setCard({ ...msg.card, id: msg.id ?? Date.now() });
        } else if (msg.type === "skip") {
          console.log("[coach] model says NOCOACH (not a key moment)");
        } else if (msg.type === "error") {
          console.warn("[coach] server error:", msg.message);
        }
      };
      sock.onclose = () => {
        if (cancelled || ws !== sock) return;
        if (wsRetries >= 6) {
          console.warn("[coach] ws gave up reconnecting — coach is OFF for this call");
          return;
        }
        const delay = Math.min(4000, 400 * 2 ** wsRetries);
        wsRetries += 1;
        console.log(`[coach] ws closed — reconnecting #${wsRetries} in ${delay}ms`);
        setTimeout(() => {
          if (!cancelled) openWs();
        }, delay);
      };
    };

    (async () => {
      try {
        openWs();

        const stream = await waitForRemoteStream();
        // The call is connected now — its sid rides on the coach socket so the server
        // can persist the live transcript when the call ends.
        const sid = (getCurrentCall()?.parameters as Record<string, string> | undefined)?.CallSid;
        if (sid) {
          boundSid = sid;
          bind();
        }
        // Bail BEFORE minting anything if the call never connected (ring-out / no-answer —
        // common on the Desk, where the coach arms at ringing). The AssemblyAI token is
        // minted inside streamTranscript below, i.e. only once we have real audio, so a call
        // that never connects never mints a token we'd just throw away.
        if (cancelled || !stream) return;

        const send = (text: string, speculative?: boolean) => {
          if (ws?.readyState !== WebSocket.OPEN) {
            if (!speculative) pending.push(text); // flushed on (re)connect — never drop a real turn
            return;
          }
          ws.send(JSON.stringify(speculative ? { type: "turn", text, speculative: true } : { type: "turn", text }));
        };
        // Speculative coaching: when the seller pauses mid-utterance (the interim transcript
        // stops changing) we fire the partial as a PROVISIONAL turn ~before AssemblyAI
        // declares end-of-turn — a head start on the card. If the seller keeps talking, the
        // real (longer) turn lands and the server preempts the speculative card. The backend
        // gates + dedups, so a complete-already partial costs no extra Claude call.
        let specTimer: ReturnType<typeof setTimeout> | undefined;
        let lastSpec = "";
        const stop = await streamTranscript(stream, {
          onTurn: (text) => {
            console.log("[coach] seller turn:", text);
            if (specTimer) { clearTimeout(specTimer); specTimer = undefined; }
            lastSpec = "";
            send(text);
          },
          onPartial: (text) => {
            if (specTimer) clearTimeout(specTimer);
            const t = text.trim();
            if (t.split(/\s+/).length < 3 || t === lastSpec) return; // too short / already sent
            // 200ms of partial stability ≈ the seller pausing — fire the provisional
            // turn now; the server dedups/preempts so a wrong guess costs nothing extra.
            specTimer = setTimeout(() => { lastSpec = t; send(t, true); }, 200);
          },
          onError: (e) => console.warn("[coach] transcript error", e),
        });
        // If the call ended while STT was opening, tear it down now — otherwise the cleanup
        // below already ran (with stopTranscript still null) and would leak the AssemblyAI
        // socket + AudioContext.
        if (cancelled) { stop(); return; }
        stopTranscript = stop;
      } catch (e) {
        console.warn("[coach] could not start live coach:", e);
      }
    })();

    return () => {
      cancelled = true;
      stopTranscript?.();
      try {
        ws?.close();
      } catch {
        /* ignore */
      }
    };
  }, [active]);

  return card ? [card] : [];
}

/** Greeting line used by the live-coach surfaces' "Listening…" idle state. */
export function coachIdleLabel(lead?: Lead | null) {
  return lead ? `Listening to ${displayName(lead)}…` : "Listening…";
}
