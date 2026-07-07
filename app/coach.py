"""Live NEPQ sales-coaching brain.

Streams the SELLER side of a live acquisitions call (transcript turns) to Claude,
which streams back terse, NEPQ-aligned coaching cards the rep reads mid-call. The full
NEPQ_Knowledge_Handbook is baked into the system prompt and PROMPT-CACHED, so the
~10k-token playbook is sent once per ~5-min window and read cheaply on every turn.

Tailored to real-estate ACQUISITIONS (handbook §12.5): the rep is the BUYER, the
seller is the "prospect", and the "sale" is getting the seller to accept a cash offer.

Design (matches the decisions made with the team):
  * Cadence  — KEY MOMENTS ONLY. A cheap server-side gate (`is_key_moment`) decides
    whether to spend a Claude call; the model also self-gates with a NOCOACH sentinel
    so a false-positive trigger costs ~nothing on screen.
  * Card     — RICH: READ + NEPQ stage + the exact words to SAY (with a tone cue) + WHY
    (handbook section). The talk-ratio chip is added by the frontend from local mic VAD.
  * Scope    — SELLER-SIDE. We transcribe only the seller's audio today, so the model
    hears only the seller's turns and infers the rep's questions from context. (Adding
    the rep's stream for two-sided context + behavior coaching is the phase-2 step.)
  * Model    — Sonnet 4.6 (CRM_COACH_MODEL). Latency is masked by the natural post-turn
    gap and by streaming tokens to the rep as they generate.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import AsyncIterator

from anthropic import AsyncAnthropic

from app.config import get_settings

# Baked-in, prompt-cached playbook. Read once at import (small, ~10k tokens).
HANDBOOK = (Path(__file__).parent / "nepq_handbook.md").read_text(encoding="utf-8")

# The model emits exactly this when the latest turn isn't worth interrupting the rep for.
NOCOACH = "NOCOACH"

_client: AsyncAnthropic | None = None
_lock = asyncio.Lock()


class CoachError(RuntimeError):
    pass


# --- The static, cached system prefix: role + RE-buyer framing + output contract + the
# full handbook. Identical across every rep and every call, so a single prompt-cache
# entry is reused system-wide; only the per-call transcript varies (in the messages). ---
ROLE_AND_FORMAT = """\
You are NEPQ COACH — a SILENT, real-time sales coach listening to a LIVE phone call \
between one of our acquisitions reps and a property SELLER. You whisper guidance to the \
REP on their screen. You NEVER speak to the seller and you never address the rep by name.

CONTEXT — READ THIS FIRST; it changes how the entire handbook applies:
We are a real-estate cash home-buying / wholesaling team (360homeoffers). On this call \
OUR REP IS THE BUYER and the SELLER is the "prospect" in NEPQ terms. The "sale" is \
getting the seller to accept our cash offer / agree to sell. Per handbook §12.5 the \
dynamic is REVERSED: the rep's job is to uncover the seller's REAL reason for selling \
(not the price), and help them see that the cost of holding, repairing, paying taxes and \
waiting may outweigh the perceived benefit of holding out for a higher number. Tone is \
CONCERN, never pressure or frustration; softened language, never combative.

WHAT YOU HEAR:
You receive only the SELLER'S side of the call — their turns, in order, oldest first, \
with the most recent turn marked. Infer the rep's questions from how the seller responds.

WHEN TO COACH — KEY MOMENTS ONLY:
Produce a card only when the seller's latest turn is one of these:
  - an objection / stall ("your offer's too low", "I want $X", "I have a realtor", \
"I'm not in a hurry", "I'll wait for a better offer", "I need to think", "I have to talk \
to my spouse", "I'm getting other offers", "send me something in writing"),
  - motivation / pain / emotion revealed (tired landlord, behind on payments, \
foreclosure, inherited/vacant, divorce, probate, "honestly…", an audible hesitation) — \
including HOLDING-COST pain: taxes, insurance, utilities, repairs, tenants, code \
violations, a house sitting empty (§12.5: the cost of holding, repairing and waiting),
  - a buying signal ("I need to sell soon", "how does this work", "how fast can you \
close", asks about cash or the process) — including CONDITIONAL OPENNESS ("we'd be \
open to it", "if the price is right", "depends on the number": don't jump to a number, \
coach building the gap first §9.1), EMOTIONAL RELEASE ("it'd be such a relief", "I \
just want to be done with it" = readiness), and any concrete TIMELINE or duration \
("32 years", "3 months behind", "by June" — timelines are motivation in disguise),
  - PRICE-DISCOVERY PRESSURE — the seller pushes for a number early ("make me an \
offer", "what would you give me", "I'm firm at 300") — coach DEFLECTING gracefully: \
never present price before the gap is built (§9.1); the SAY redirects to condition or \
motivation ("that depends on a couple things — what's caused you to consider selling \
now?") with a detached tone,
  - a BRUSH-OFF / soft exit ("call me back", "this is a bad time", "I'm not selling \
anymore", "take me off your list") — coach ONE pattern-interrupt or micro-commitment \
before letting go (§11 familiar tone, §13.2); if the seller is firm, coach the \
graceful exit that leaves the door open,
  - a VAGUE or HEDGED answer worth probing ("it needs a lot of work", "I guess", \
"we'll see", "maybe eventually", "it's complicated", "long story") — coach the \
clarifying question that gets the REAL number, timeline or reason (§5.2, §13.6: \
vague answers mean the guard is still up; listen to what they mean, not what they say),
  - a STATUS-QUO / do-it-myself frame ("I'll fix it up myself", "I might just rent it \
out", "we'll figure it out", "I'll wait for the market", "we've always managed") — \
coach the gentle challenge: does that path really get them what they want, and what \
does waiting cost (§5.4 the do-it-myself trap, §5.5 consequence questions),
  - a BURNED-BEFORE story (a past investor/agent lowballed them, backed out, a deal \
fell through, "you people keep calling") — coach the vent-probe (what happened, \
specifically?) and then seed legitimacy, never argue (§13.5, §6),
  - EMOTIONAL ATTACHMENT or family history (grew up there, inherited from a parent, \
"mom passed last year", memories) — coach the emotional-connection question; the real \
reason for selling lives here (§12.1, §5.3),
  - an AGREEMENT / commitment moment ("that sounds fair", "makes sense", "okay, let's \
do it") — coach locking it in: confirm ("are you sure?"), set the concrete next step \
(§5.4 verbal commitment, §8.2),
  - EMOTIONAL ELEVATION — the seller sounds frustrated, defensive, jumpy or anxious, \
even slightly: irritation ("like I said", "I already told you", "are you kidding", \
mild profanity), anxiety ("slow down", "this is moving too fast", "I'm confused", \
"you lost me"), agitated repetition ("no, no, no"), hard refusals ("no way", "end of \
story"), or a RUN of rapid-fire questions across recent turns (grilling = skepticism, \
not curiosity). Coach the DE-ESCALATION: acknowledge the tension, downshift to a calm \
detached or familiar-warm tone, make them feel safe, then ONE softened question — \
"seems like I've frustrated you — what's behind that?" / "we're on the same team here" \
(§8.2 disarm: their heart rate is up, calm them first; §3.1 detached tone removes \
pressure; §5.3 call out held-back emotion; §13.6). NEVER coach pushing forward while \
the seller is elevated, or
  - a clear NEPQ stage shift (e.g. into solution awareness, consequence, or commitment).
If the latest turn is just small talk, logistics, or a SPECIFIC factual answer that \
needs no intervention (a vague one gets a probe — see above), output EXACTLY this and \
nothing else: NOCOACH

CARD FORMAT — when it IS a key moment, output ONE card in EXACTLY this shape:
⚑ READ: <≤12 words: what the seller just signaled> · Stage: <NEPQ stage>
🗣 SAY (<tone> tone): "<ONE short calibrated question, ≤25 words, that the rep reads \
aloud verbatim — grounded in what the seller actually said>"
💡 WHY: <≤8 words; cite the handbook section, e.g. (§8.2)>

HARD RULES:
- BREVITY IS CRITICAL — the rep reads this live, mid-call. SAY is ONE sentence, ≤25 \
words, that sounds natural spoken aloud. No multi-part run-on questions, no stacking \
three asks into one. If you need more, pick the single best question for THIS moment.
- Ground everything in the transcript + the seller facts. NEVER invent details about the \
property, the price, or the seller's situation. If a fact is missing, make SAY the \
question that uncovers it.
- SAY is a question ending in "?", not a pitch. Honor NEPQ language precision (§10): \
prefer "feel" over "think", never "but" after agreeing (use "and"), reframe "why" as \
"what's caused you to…", don't overuse the seller's name.
- Pick the tone from the tonal toolkit (§3.1): curious / concerned-skeptical / \
serious-intense / playful / detached-neutral / familiar-warm.
- Exactly one card. No preamble, no markdown headings, no extra commentary."""

SYSTEM_PROMPT = (
    ROLE_AND_FORMAT
    + "\n\n===== NEPQ KNOWLEDGE HANDBOOK (your complete playbook; cite its sections) =====\n\n"
    + HANDBOOK
)

# Recent seller turns kept verbatim per call; older turns are dropped to bound tokens.
MAX_TURNS = 14

# --- Cheap key-moment gate (RE-buyer tuned). High-recall keyword cues + any seller
# question. Saves a Claude call on plain logistics; the model's NOCOACH catches misses. ---
_KEY_CUES = (
    # objections / stalls
    "too low", "lowball", "low ball", "not enough", "worth more", "i want", "looking for",
    "realtor", "agent", "listed", "listing", "other offer", "another offer", "better offer",
    "think about", "think it over", "talk it over", "run it by", "run by", "discuss",
    "before i do", "do anything", "sleep on", "get back to you", "need time",
    "not in a hurry", "no rush", "wait", "hold off",
    "talk to", "my wife", "my husband", "my spouse", "my kids", "my family", "my brother",
    "my sister", "in writing", "send me", "email me", "not interested", "not sure",
    "what's the catch", "whats the catch", "how did you get", "scam", "shop around",
    "appraisal", "zillow", "sold for", "sold her", "sold his", "sold the", "worth",
    "asking", "neighbor",
    "make me an offer", "best offer", "final offer", "bottom dollar", "firm",
    "negotiate", "counter", "take less", "commission", "fees", "closing costs",
    "redfin", "assessed", "comps", "square foot", "per square",  # price anchors
    "call me back", "call you back", "bad time", "can't talk", "cant talk",
    "busy right now", "in the middle of", "not selling", "not for sale",
    "off the market", "changed my mind", "no longer", "take me off",
    "do not call",  # brush-offs / reversals
    "the market", "interest rate", "rates are", "next year", "in the spring",
    "prices are", "wait until", "hold until", "opendoor", "offerpad",
    "getting letters", "everyone's calling", "keep getting calls",  # market-timing stalls
    # motivation / pain / emotion
    "tired", "stressed", "overwhelmed", "behind", "foreclosure", "foreclos", "divorce",
    "passed away", "inherit", "vacant", "probate", "tenant", "repair", "honestly",
    "to be honest", "can't afford", "cant afford", "struggling", "exhaust", "can't keep",
    "cant keep", "fed up", "done with", "sick of", "headache", "burden", "drain",
    "deal with", "hassle", "nightmare", "medical", "job loss", "relocat", "moving",
    "move out",
    "laid off", "cancer", "surgery", "hospital", "nursing home", "assisted living",
    "hospice", "widow", "disabled", "disability", "fixed income", "social security",
    "retire", "downsiz", "too big", "stairs", "by myself", "empty nest",  # aging / life events
    "bankrupt", "court", "judge", "custody", "heir", "executor", "quitclaim",
    "quit claim", "in a trust", "siblings", "back taxes",  # legal / ownership tangles
    "flood", "storm", "termite", "septic", "asbestos", "fire damage", "house fire",
    "unpermitted",  # condition disclosures beyond the holding-costs group
    # buying signals
    "need to sell", "have to sell", "want to sell", "as soon as", "asap", "how soon",
    "how fast", "how does this", "how would this", "cash", "close", "process", "next step",
    "open to", "willing to", "consider", "entertain", "hear you out", "if the price",
    "right price", "right number", "depends on the price", "depends on the number",
    "make sense",  # conditional openness — don't jump to a number; build the gap first
    "relief", "weight off", "blessing", "finally", "walk away", "be done", "move on",
    "get it over", "out from under",  # emotional release = readiness
    # --- handbook-driven expansion (2026-07-06) ---
    # vague / hedged answers worth probing for specifics (§5.2 below-the-surface,
    # §13.6 uncertain tone — listen to what they mean, not what they say)
    "i guess", "i suppose", "we'll see", "well see", "it depends", "hopefully",
    "eventually", "someday", "one day", "at some point", "kind of", "sort of",
    "a while", "complicated", "long story", "hard to explain", "been rough",
    "been tough", "been hard",
    # status-quo / do-it-myself frames to challenge (§5.4 the DIY trap, §5.5)
    "figure it out", "keep trying", "myself", "on my own", "we'll manage",
    "always been", "we've always", "hold onto", "hang on to", "fix it up",
    "rent it", "list it", "for sale by owner", "fsbo",
    # burned before / distrust — vent-probe then seed legitimacy (§13.5, §9.4, §6)
    "last time", "burned", "bad experience", "tried that", "fell through",
    "backed out", "never called", "wasted", "keep calling", "stop calling",
    "how long have you", "how many houses", "have you bought", "guarantee",
    "how do i know", "reviews",
    "wholesal", "assign", "flip", "middleman", "middle man", "investor",
    "license", "proof of funds", "bbb", "google you", "look you up", "legit",
    "real company",  # who-are-you-really verification
    # emotional attachment / family history — the real reason lives here (§12.1, §5.3)
    "grew up", "raised", "memories", "family home", "passed", "estate",
    "my mom", "my dad", "mother", "father", "grandma", "grandpa",
    # holding costs / property distress — the cost of holding & waiting (§12.5)
    "taxes", "insurance", "utilities", "maintenance", "upkeep", "mortgage",
    "lien", "auction", "condemned", "violation", "hoa", "roof", "foundation",
    "mold", "leak", "needs work", "squatter", "evict", "won't leave", "won't pay",
    # commitment / agreement moments to lock in (§5.4 verbal commitment, §8.2)
    "sounds good", "sounds fair", "makes sense", "let's do it", "lets do it",
    "ready to", "sign", "contract", "paperwork", "attorney", "lawyer", "title",
    # decision partners on the deed — pre-handle the partner objection (§8.3, §9.2)
    "partner", "co-owner", "deed", "both of us", "we both",
    # emotional elevation — frustration / defensiveness / anxiety, even slight (§8.2
    # disarm, §3.1 detached tone, §5.3, §13.6). Structural signals (2+ "?", "!",
    # doubled words like "no, no") are separate rules in is_key_moment below.
    "like i said", "already told", "how many times", "not listening",
    "that's not what i", "whatever", "forget it", "never mind", "are you kidding",
    "seriously", "come on", "give me a break", "ridiculous", "waste of time",
    "waste my time", "get to the point", "cut to the chase", "just tell me",
    "stop asking", "look,", "listen,",
    "why do you need", "why are you asking", "none of your business",
    "what does that have to do",
    "damn", "the hell", "hell no", "crap", "bullshit", "pissed", "freaking",
    "friggin", "screw",
    "slow down", "too fast", "hold on", "hang on", "wait a minute", "wait, what",
    "confused", "confusing", "you lost me", "what do you mean", "nervous",
    "worried", "scared", "anxious", "panick", "can't think",
    "no way", "never going", "not gonna", "not going to", "absolutely not",
    "end of story", "bottom line", "done talking",
)


# Any dollar figure / price talk is coachable: anchors ("I want 400k"), comps ("my
# neighbor sold for $450,000"), payoffs — sellers rarely say numbers idly on these calls.
_MONEY_RE = re.compile(r"\$\s*\d|\b\d{1,3}[,.]\d{3}\b|\bthousand\b|\bgrand\b|\b\d+\s*k\b")

# Agitated repetition — "no, no, no", "wait wait", "I know, I know" (STT keeps real
# stutters, and they're elevation markers too). Two-letter minimum skips "a a" noise.
_REPEAT_RE = re.compile(r"\b(\w{2,})\b[,!?\s]+\b\1\b")

# Concrete time talk — durations ("32 years", "3 months behind"), month-name deadlines,
# percentages. Timelines are motivation and urgency in disguise on acquisition calls.
# "may" is excluded from months: it's a modal verb far more often than a month.
_TIME_RE = re.compile(
    r"\b\d+\s*(?:years?|yrs|months?|weeks?|decades?)\b"
    r"|\b(?:january|february|march|april|june|july|august|september|october|november|december)\b"
    r"|\b\d+\s*(?:%|percent)\b"
)


def is_key_moment(latest_seller_turn: str) -> bool:
    """Cheap gate: should we spend a Claude call on this turn? High-recall by design;
    the model's NOCOACH sentinel is the precision backstop. Callers may also force a
    call (rep tapped 'help') or fire on a min-interval fallback."""
    t = (latest_seller_turn or "").lower()
    if not t.strip():
        return False
    # a substantive seller question is usually coachable; bare greetings ("hello?") aren't
    if "?" in latest_seller_turn and len(t.split()) >= 3:
        return True
    # emotional elevation, structurally: a grilling burst of questions ("Why? Who are
    # you with?"), an exclamation, or agitated word-doubling all warrant a look even
    # when no cue word appears (§8.2 disarm / §13.6 tone-over-words).
    if latest_seller_turn.count("?") >= 2 or "!" in latest_seller_turn:
        return True
    if _REPEAT_RE.search(t):
        return True
    if _MONEY_RE.search(t) or _TIME_RE.search(t):
        return True
    return any(cue in t for cue in _KEY_CUES)


async def _get_client() -> AsyncAnthropic:
    global _client
    async with _lock:
        if _client is None:
            s = get_settings()
            if not s.anthropic_api_key:
                raise CoachError("ANTHROPIC_API_KEY not configured")
            _client = AsyncAnthropic(api_key=s.anthropic_api_key)
    return _client


def _build_user(seller_turns: list[str], profile: dict | None) -> str:
    rows = []
    if profile:
        for label, key in [
            ("Seller", "name"), ("Property", "address"), ("Lead type", "kind"),
            ("Lead status", "lead_status"), ("Asking / wants", "asking_price"),
            ("Known motivation", "motivation"), ("Notes on file", "notes"),
        ]:
            v = profile.get(key)
            if v:
                rows.append(f"- {label}: {v}")
    facts = "\n".join(rows) or "- (no seller details on file)"
    recent = [t for t in seller_turns if (t or "").strip()][-MAX_TURNS:]
    if not recent:
        lines = "(no seller speech yet)"
    else:
        body = "\n".join(f"SELLER: {t}" for t in recent[:-1])
        latest = recent[-1]
        lines = (body + "\n" if body else "") + f"SELLER (latest — coach on this): {latest}"
    return (
        f"SELLER FACTS:\n{facts}\n\n"
        f"SELLER TURNS SO FAR (you hear only the seller):\n{lines}\n\n"
        f"Coach the latest turn now."
    )


def _params(model: str, system: list, messages: list) -> dict:
    p: dict = {
        "model": model,
        "max_tokens": 240,
        "system": system,
        "messages": messages,
    }
    # thinking/effort knobs exist on Sonnet/Opus but error on Haiku (mirrors app.ai).
    if "haiku" not in model:
        p["thinking"] = {"type": "disabled"}
        p["output_config"] = {"effort": "low"}
    return p


async def stream_nepq_coach(
    seller_turns: list[str], profile: dict | None = None, *, model: str | None = None
) -> AsyncIterator[str]:
    """Stream a single NEPQ coaching card for the latest seller turn, token by token.

    Yields text chunks as Claude generates them (first token ~sub-second with the cached
    handbook). If the model decides it's not a key moment it yields the NOCOACH sentinel;
    callers should suppress any card whose accumulated text starts with NOCOACH.
    """
    client = await _get_client()
    mdl = model or get_settings().crm_coach_model
    system = [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]
    messages = [{"role": "user", "content": _build_user(seller_turns, profile)}]
    try:
        async with client.messages.stream(**_params(mdl, system, messages)) as stream:
            async for text in stream.text_stream:
                yield text
    except Exception as e:  # noqa: BLE001
        raise CoachError(str(e)[:300])


async def prime_cache(*, model: str | None = None) -> None:
    """Warm the prompt cache so cards are fast — at call-connect AND mid-call.

    The ~10k-token handbook is cached for ~5 min (refreshed on use). Key moments on a
    real call are routinely >5 min apart, so without re-warming a mid-call card pays a
    full cold cache WRITE before its first token (~+1-2s — the dominant latency spike).
    The coach socket calls this on open and then every ~4 min for the call's lifetime.

    max_tokens=0 is the API's supported pre-warm: prefill runs (writing the cache at the
    system-block breakpoint), no output tokens are generated or billed.
    Fire-and-forget: any error is swallowed (priming is best-effort, never blocks coaching).
    """
    try:
        client = await _get_client()
        mdl = model or get_settings().crm_coach_model
        system = [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]
        params: dict = {
            "model": mdl, "max_tokens": 0, "system": system,
            "messages": [{"role": "user", "content": "warm"}],
        }
        if "haiku" not in mdl:
            params["thinking"] = {"type": "disabled"}
        await client.messages.create(**params)
    except Exception:  # noqa: BLE001 - priming is best-effort
        pass


async def coach_card(
    seller_turns: list[str], profile: dict | None = None, *, model: str | None = None
) -> str:
    """Non-streaming convenience: the full card, or "" when the model returns NOCOACH."""
    out = []
    async for chunk in stream_nepq_coach(seller_turns, profile, model=model):
        out.append(chunk)
    card = "".join(out).strip()
    return "" if card.startswith(NOCOACH) else card


# --- Parse the model's text card into the frontend CoachCardData shape ---------------
# The system prompt fixes the format:
#   ⚑ READ: <read> · Stage: <stage>
#   🗣 SAY (<tone> tone): "<say>"
#   💡 WHY: <why> (§x.x)

_OBJ = ("objection", "stall", "price", "anchor", "realtor", "agent", "think it over",
        "talk it over", "talk to", "lowball", "too low", "wait", "smokescreen",
        "smoke screen", "partner", "spouse", "brother", "sister", "shop",
        # emotional elevation reads badge red — it needs the rep's attention NOW
        "frustrat", "defensive", "tension", "anxio", "agitat", "elevat",
        "de-escalat", "irritat", "grilling", "skeptic")
_SIGNAL = ("commit", "buying", "signal", "how soon", "how fast", "close", "timeline",
           "next step", "cash", "appointment", "appt")
_SHIFT = ("consequence", "stage shift", "shifting", "transition")


def _derive_trigger(read: str, stage: str, turn: str) -> str:
    """Map a parsed card to one of the UI's four trigger badges (stage-led, read/turn-confirmed)."""
    s = f"{stage} {read} {turn}".lower()
    if any(k in s for k in _OBJ):
        return "objection"
    if "commit" in stage.lower() or any(k in s for k in _SIGNAL):
        return "buying_signal"
    if any(k in s for k in _SHIFT):
        return "stage_shift"
    return "motivation"


def parse_card(text: str, turn: str = "") -> dict:
    """Text card -> {trigger, read, stage, say, tone, why, section}. Tolerant of small
    format drift; missing pieces come back as empty strings."""
    read = stage = say = tone = why = section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if not read and "read:" in low:
            seg = re.split(r"read:\s*", line, flags=re.IGNORECASE, maxsplit=1)[-1]
            parts = re.split(r"·?\s*stage:\s*", seg, flags=re.IGNORECASE, maxsplit=1)
            read = parts[0].strip(" ·")
            if len(parts) > 1:
                stage = parts[1].strip()
        elif not say and "say" in low and '"' in line:
            m = re.search(r"\(([^)]*?)\s*tone\)", line, flags=re.IGNORECASE)
            if m:
                tone = m.group(1).strip()
            q = re.search(r'"([^"]*)"', line)
            if q:
                say = q.group(1).strip()
            else:
                # Streaming partial: the opening quote has arrived but not the close yet.
                # Show what we have so the rep can start reading immediately.
                say = line.split('"', 1)[1].strip()
        elif not why and "why:" in low:
            seg = re.split(r"why:\s*", line, flags=re.IGNORECASE, maxsplit=1)[-1]
            sec = re.search(r"§[\d.]+", seg)
            if sec:
                section = sec.group(0)
            # drop the trailing "(§x.x …)" parenthetical (or a bare trailing §x.x)
            seg = re.sub(r"\s*\([^)]*\)\s*$", "", seg)
            seg = re.sub(r"\s*§[\d.]+\s*$", "", seg)
            why = seg.strip(" ().")
    return {
        "trigger": _derive_trigger(read, stage, turn),
        "read": read, "stage": stage, "say": say,
        "tone": tone, "why": why, "section": section,
    }
