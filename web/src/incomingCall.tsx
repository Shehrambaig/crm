import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Phone, PhoneIncoming, PhoneSlash } from "@phosphor-icons/react";
import { searchLeads, type LeadSearchHit } from "./api";
import { useDialer } from "./dialer";
import { fetchHandoffInvite, type HandoffInvite } from "./handoff";

/* ============================================================================
 * Incoming-call banner — the browser-side answer surface for inbound calls.
 *
 * The backend simul-rings every agent's Twilio Device (twilio_routes.hooks_inbound);
 * the Device surfaces that leg as an `incoming` event which dialer.ts holds in
 * `state.incoming`. This banner shows WHO is calling (caller-ID lookup against the
 * lead universe), and Answer / Decline. First agent to answer wins — everyone
 * else's leg is cancelled by Twilio and the banner clears itself.
 *
 * Answering routes through dialer.acceptIncoming(), which reuses the outbound call
 * wiring — so the call timer, mute/hangup, live NEPQ coach and post-call notes card
 * all work on inbound calls with no extra plumbing.
 * ========================================================================== */

/** (555) 123-4567 out of an E.164 US number; anything else passes through as-is. */
function fmtPhone(raw: string): string {
  const d = raw.replace(/\D/g, "");
  const ten = d.length === 11 && d.startsWith("1") ? d.slice(1) : d;
  if (ten.length === 10) return `(${ten.slice(0, 3)}) ${ten.slice(3, 6)}-${ten.slice(6)}`;
  return raw;
}

/** "DS" out of "Derrek Shipley" — the avatar monogram for a matched lead. */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts[1]?.[0] ?? "")).toUpperCase() || "?";
}

/** The banner card itself (presentational) — rendered by the live wrapper below and
 *  by the `?ringui` dev harness, so the surface can be styled without a real call.
 *  Top-right, iOS-style circular Decline/Answer buttons (user-picked direction). */
function BannerCard({
  from,
  dialedLabel,
  lead,
  passoff,
  onAnswer,
  onDecline,
}: {
  from: string;
  dialedLabel?: string;
  lead: LeadSearchHit | null;
  /** present when a teammate is pulling this agent into their live seller call */
  passoff?: HandoffInvite | null;
  onAnswer: () => void;
  onDecline: () => void;
}) {
  return (
    <div className="fixed right-6 top-6 z-[70]">
      <motion.div
        initial={{ opacity: 0, x: 420, scale: 0.96 }}
        animate={{ opacity: 1, x: 0, scale: 1 }}
        exit={{ opacity: 0, x: 420, transition: { duration: 0.22, ease: [0.4, 0, 1, 1] } }}
        transition={{ type: "spring", stiffness: 320, damping: 27 }}
        className={
          "w-[360px] overflow-hidden rounded-[20px] border border-gray-200/80 bg-white " +
          (passoff
            ? "shadow-[0_24px_64px_-16px_rgba(124,58,237,0.35),0_12px_32px_-8px_rgba(0,0,0,0.18)]"
            : "shadow-[0_24px_64px_-16px_rgba(16,185,129,0.35),0_12px_32px_-8px_rgba(0,0,0,0.18)]")
        }
      >
        {/* hairline — the card reads "live" before any text is parsed */}
        <div
          className={
            "h-[3px] " +
            (passoff
              ? "bg-gradient-to-r from-violet-500 via-violet-400 to-fuchsia-400"
              : "bg-gradient-to-r from-emerald-500 via-emerald-400 to-teal-400")
          }
        />

        {/* header — direction + which of our numbers is ringing */}
        <div className="flex items-center gap-2 px-4 pb-1 pt-3">
          {passoff ? (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-violet-50 px-2.5 py-1 text-[10px] font-bold tracking-[0.08em] text-violet-700">
              <span className="pulse-ring h-[5px] w-[5px] rounded-full bg-violet-600 text-violet-600" />
              PASS-OFF · {(passoff.operator || "a teammate").toUpperCase()} NEEDS YOU
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-2.5 py-1 text-[10px] font-bold tracking-[0.08em] text-emerald-700">
              <span className="pulse-ring h-[5px] w-[5px] rounded-full bg-emerald-600 text-emerald-600" />
              INCOMING CALL
            </span>
          )}
          {!passoff && dialedLabel && (
            <span className="ml-auto text-[10px] font-semibold text-gray-400">to {dialedLabel}</span>
          )}
        </div>

        {/* caller — matched lead / pass-off seller, or just the number */}
        <div className="flex items-center gap-3 px-4 pb-1 pt-2">
          {passoff ? (
            <span className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-gradient-to-br from-violet-500 to-fuchsia-600 text-[15px] font-bold text-white shadow-inner">
              {passoff.seller_name ? initials(passoff.seller_name) : <PhoneIncoming size={20} weight="duotone" />}
            </span>
          ) : lead?.full_name ? (
            <span className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-gradient-to-br from-emerald-500 to-teal-600 text-[15px] font-bold text-white shadow-inner">
              {initials(lead.full_name)}
            </span>
          ) : (
            <span className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-emerald-50 text-emerald-600">
              <PhoneIncoming size={20} weight="duotone" />
            </span>
          )}
          <div className="min-w-0 flex-1">
            <p className="m-0 truncate text-[15px] font-bold leading-tight text-gray-900">
              {passoff ? passoff.seller_name || fmtPhone(passoff.seller_phone || "") || "Live seller call" : lead?.full_name || fmtPhone(from)}
            </p>
            <p className="m-0 truncate text-[12px] text-gray-500">
              {passoff ? (
                <>They'll brief you privately — the seller is on hold{passoff.seller_phone && <> · {fmtPhone(passoff.seller_phone)}</>}</>
              ) : lead ? (
                <>
                  {fmtPhone(from)}
                  {lead.property_address?.formatted && <> · {lead.property_address.formatted}</>}
                </>
              ) : (
                "No matching lead"
              )}
            </p>
            {!passoff && lead?.lead_status && (
              <span className="mt-1 inline-flex rounded-full bg-gray-100 px-2 py-0.5 text-[10px] font-semibold text-gray-500">
                {lead.lead_status}
              </span>
            )}
          </div>
        </div>

        {/* actions — iOS-style circles: red hang-up left, green answer (haloed) right */}
        <div className="flex items-start justify-center gap-16 px-4 pb-4 pt-3">
          <div className="flex flex-col items-center gap-1.5">
            <motion.button
              onClick={onDecline}
              whileHover={{ scale: 1.08 }}
              whileTap={{ scale: 0.9 }}
              transition={{ type: "spring", stiffness: 500, damping: 22 }}
              aria-label="Decline call"
              className="grid h-[52px] w-[52px] place-items-center rounded-full bg-gradient-to-b from-rose-500 to-red-600 text-white shadow-[0_8px_20px_-6px_rgba(225,29,72,0.55)]"
            >
              <PhoneSlash size={22} weight="fill" />
            </motion.button>
            <span className="text-[10px] font-semibold text-gray-400">Decline</span>
          </div>

          <div className="flex flex-col items-center gap-1.5">
            <div className="relative">
              <span className="call-ring" />
              <span className="call-ring call-ring--late" />
              <motion.button
                onClick={onAnswer}
                whileHover={{ scale: 1.08 }}
                whileTap={{ scale: 0.9 }}
                transition={{ type: "spring", stiffness: 500, damping: 22 }}
                aria-label="Answer call"
                className="relative grid h-[52px] w-[52px] place-items-center rounded-full bg-gradient-to-b from-emerald-400 to-emerald-600 text-white shadow-[0_10px_26px_-4px_rgba(16,185,129,0.6)]"
              >
                <Phone size={22} weight="fill" className="call-wiggle" />
              </motion.button>
            </div>
            <span className="text-[10px] font-semibold text-emerald-700">Answer</span>
          </div>
        </div>
      </motion.div>
    </div>
  );
}

export function IncomingCallBanner({
  onAnswered,
}: {
  /** Fired on Answer with the matched lead (if any) — App uses it to screen-pop the lead. */
  onAnswered?: (lead: LeadSearchHit | null) => void;
}) {
  const { incoming, callerIds, acceptIncoming, rejectIncoming } = useDialer();
  // Lookup result keyed by WHO it was for — a result for a previous caller never
  // bleeds onto the next call's banner, with no state reset needed per ring.
  const [lookup, setLookup] = useState<{ for: string; hit: LeadSearchHit | null } | null>(null);
  const [invite, setInvite] = useState<{ for: string; ctx: HandoffInvite } | null>(null);

  const from = incoming?.from ?? "";
  // A client: caller is a teammate pulling us into their live seller call — the
  // pass-off registry has the context (who, and which seller). One quick retry:
  // the ring can beat the registry write by a beat.
  const isPassoff = from.startsWith("client:");
  useEffect(() => {
    if (!from || !isPassoff) return;
    let on = true;
    const load = (attempt: number) =>
      fetchHandoffInvite()
        .then((ctx) => {
          if (!on) return;
          if (ctx.found) setInvite({ for: from, ctx });
          else if (attempt < 3) setTimeout(() => load(attempt + 1), 700);
        })
        .catch(() => {
          /* the banner still works without context */
        });
    load(0);
    return () => {
      on = false;
    };
  }, [from, isPassoff]);

  // Caller-ID lookup: match the caller's digits against the lead universe (the
  // /api/leads/search phone match is substring-on-digits, so the bare 10 digits hit
  // any stored format). Renders progressively — number first, name when it lands.
  useEffect(() => {
    if (!from || isPassoff) return;
    const d = from.replace(/\D/g, "");
    const q = d.length === 11 && d.startsWith("1") ? d.slice(1) : d;
    if (q.length < 7) return; // too short to be a searchable number
    let on = true;
    searchLeads(q, 1)
      .then((hits) => {
        if (on) setLookup({ for: from, hit: hits[0] ?? null });
      })
      .catch(() => {
        /* lookup is best-effort — the banner works fine with just the number */
      });
    return () => {
      on = false;
    };
  }, [from, isPassoff]);
  const lead = lookup?.for === from ? lookup.hit : null;
  const passoff = isPassoff ? (invite?.for === from ? invite.ctx : { found: false }) : null;

  const answer = () => {
    acceptIncoming({
      name: (passoff ? passoff.seller_name : lead?.full_name) || undefined,
      podioItemId: (passoff ? passoff.podio_item_id : lead?.podio_item_id) || undefined,
    });
    if (passoff?.podio_item_id) {
      // screen-pop the seller the teammate is handing over
      onAnswered?.({ podio_item_id: passoff.podio_item_id, full_name: passoff.seller_name } as LeadSearchHit);
    } else {
      onAnswered?.(lead);
    }
  };

  return (
    <AnimatePresence>
      {incoming && (
        <BannerCard
          from={incoming.from}
          // which of our numbers they dialed (useful when the team runs several)
          dialedLabel={callerIds[incoming.to] || fmtPhone(incoming.to)}
          lead={lead}
          passoff={passoff}
          onAnswer={answer}
          onDecline={rejectIncoming}
        />
      )}
    </AnimatePresence>
  );
}

/* DEV-ONLY visual harness (`?ringui`) so the banner can be seen and styled without
 * a real inbound call. Gated to dev builds in App.tsx — never reachable in prod. */
const DEMO_HIT: LeadSearchHit = {
  podio_item_id: 11874,
  full_name: "Derrek Shipley",
  phones: ["+1 (602) 503-3011"],
  property_address: { formatted: "Angola, IN" },
  lead_status: "Interested — Set Offer",
};

export function IncomingCallPreview() {
  const [state, setState] = useState<"ringing" | "answered" | "declined">("ringing");
  const [passoff, setPassoff] = useState(false);
  return (
    <div className="grid h-full place-items-center bg-gray-50">
      <div className="text-center text-sm text-gray-400">
        <p className="font-semibold">?ringui — incoming-call banner preview</p>
        <p>state: {state}</p>
        <button
          onClick={() => setPassoff((p) => !p)}
          className="mt-2 rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-semibold text-gray-600"
        >
          {passoff ? "Show inbound variant" : "Show pass-off variant"}
        </button>
        {state !== "ringing" && (
          <button
            onClick={() => setState("ringing")}
            className="ml-2 mt-2 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-semibold text-white"
          >
            Ring again
          </button>
        )}
      </div>
      <AnimatePresence>
        {state === "ringing" && (
          <BannerCard
            from={passoff ? "client:agent_oscar" : "+16025033011"}
            dialedLabel="Main line"
            lead={passoff ? null : DEMO_HIT}
            passoff={
              passoff
                ? { found: true, operator: "Oscar", seller_name: "Derrek Shipley", seller_phone: "+16025033011" }
                : null
            }
            onAnswer={() => setState("answered")}
            onDecline={() => setState("declined")}
          />
        )}
      </AnimatePresence>
    </div>
  );
}
