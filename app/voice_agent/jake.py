"""Jake: the "AI Bot Call Script (Jake) v13" call mode (2026-12-23).

Kept apart from Sam's FUS v5.3 path: its own tracked fields in script order, the decision that
picks the ending (dealmath), the fixed lines said before the model speaks, and the lead info.
Jake is the default. Per call: lead "script": "sam" (or VOICE_AGENT_SCRIPT=sam) brings Sam back.
"""
from __future__ import annotations

import datetime as _dt
import os
import re

from . import dealmath
from .checklist import Checklist, _has_major_problem, _num, money


def _is_no(v: str) -> bool:
    return bool(re.match(r"\s*(no|none|nope|nothing|n/?a|not that i know)\b", v or "", re.I))

COMPANY = "Auction Proof"
# ---- The pointer: every step of the script, in order -------------------------------------------------
# Big-problems list: each item is tracked by itself, so a seller who answers three of eleven is asked
# for "the rest" and nothing is lost.
BIG_ITEMS = {
    "bp_roof": "roof or water leaks", "bp_fire": "fire damage", "bp_mold": "mold", "bp_foundation": "foundation problems",
    "bp_floors": "soft or sagging floors", "bp_plumbing": "plumbing or sewer problems", "bp_electrical": "electrical problems",
    "bp_pests": "termites or pests", "bp_cleanout": "a lot to clean out", "bp_code": "code violations",
    "bp_permits": "work done without permits",
}
# The words that show Jake actually SAID an item (he can be cut off mid-list).
BP_WORDS = {
    "bp_roof": r"roof|water leaks?", "bp_fire": r"fire", "bp_mold": r"mold", "bp_foundation": r"foundation",
    "bp_floors": r"sagging|soft\b", "bp_plumbing": r"plumbing|sewer", "bp_electrical": r"electrical",
    "bp_pests": r"termites|pests", "bp_cleanout": r"clean out", "bp_code": r"code violations", "bp_permits": r"permits",
}
# Facts the deal decision rests on. Given before Jake asked: saved, the question is skipped, and he says the fact back
# ONCE inside his next line (user, 2026-12-30). Beds, baths, occupancy are only acknowledged.
SAY_BACK = {"condition_1_10": "the condition number", "total_owed": "the total owed", "months_behind": "months behind",
            "on_title": "who is on title"}
EARLY_FACTS = ("property_details", "occupancy", "condition_1_10", "total_owed", "on_title", "months_behind")
SCALE_MEANS = ("10 = brand new; 9 = a year or two old, well kept; 7 = lived in and taken care of, everything works, a little dated; "
               "5 = needs paint and updating (kitchen, baths, floors); 3 = everything a 5 needs plus major work; 1 = a teardown; "
               "an 8, 6, 4 or 2 sits between its two neighbours")
NOT_MENTIONED = "not mentioned"      # heard the item in the list and did not bring it up: taken as a no, never asked again
# What the background note-taker listens for on a Jake call (the shared fields it needs + Jake's own).
FIELDS = {
    "decision_maker": "'owner' as soon as the seller calls it their house, says it is in their name or that they are on "
                      "title, at any point in the call; or who they are helping and their connection to the owner.",
    "on_title": "Who is on title: 'just me', or the other names. Also when they say whose name(s) the house is in "
                "('it's in my name', 'me and my husband').",
    "property_details": "Beds / baths / square feet as confirmed or given by the seller.",
    "occupancy": "Occupied or vacant; who lives there, or how long it has been vacant.",
    "last_inside": "When they were last inside (only if they do not live there).",
    "condition_1_10": "The ONE condition number (1-10) the seller SAID in this turn (\"a seven maybe\", \"about a seven\" -> \"7\"). Never work it out from a description "
                      "of the house and never take it from the rep's line. Two numbers with no pick: 'ambiguous: 5 or 7'.",
    "condition_why": "Why they picked that number, in their words (only when the rep asked what makes it that number).",
    **{k: f"Big-problems list item '{v}': 'no', or 'yes' plus what they said. If the seller answers the rep's whole list "
          "with one no ('no, none of that', 'nope, nothing'), write 'no' for EVERY item the rep's line named."
       for k, v in BIG_ITEMS.items()},
    "updates": "Updates in the last 5 years, or 'none'.",
    "motivation": "Why they want to sell now, in their words.",
    "importance_now": "How important it is to handle now ('now' / 'down the road').",
    "mortgage_status": "'current' or 'behind'.",
    "sale_date": "Foreclosure sale / auction date, or 'none set', or 'already happened'.",
    "total_owed": "Total payoff, everything owed all together, in digits; or 'unknown' / 'declined'.",
    "payoff_includes": "What their total includes (just the mortgage, or past due, liens, taxes, fees too).",
    "monthly_payment": "Monthly payment, if they gave it.",
    "months_behind": "Months behind, or the last month they paid; 'unknown' if they cannot say.",
    "bankruptcy": "never / active / dismissed / discharged / not sure.",
    "email": "Email address as they said it.",
}
_AUCTION = lambda c: auction_set(c.lead)  # noqa: E731
# (id, label shown to Jake, how the line starts, a pattern that recognises the line once Jake has SAID it,
#  the fields that answer it, when it applies). No fields = a line that only has to be said.
STEPS = [
    ("status_frame", "Status Frame", "So listen, [First Name], this first part is pretty basic.", r"see if we'?re even a fit", [], None),
    ("decision_maker", "2. Owner", "Are you the owner, or are you helping someone out with this?", r"are you the owner", ["decision_maker"], None),
    ("on_title", "2. Title", "Okay… and who's on title? Just you, or anybody else?", r"who'?s on title", ["on_title"], None),
    ("property_details", "3. Confirm The Property", "Alright, [First Name], let's talk about the house itself.",
     r"does that sound right|how many bedrooms and bathrooms", ["property_details"], None),
    ("occupancy", "3. Occupied Or Vacant", "Got it. And is the property occupied or vacant right now?", r"occupied or vacant", ["occupancy"], None),
    ("last_inside", "3. Last time inside (ONLY if they do not live there; if they do, skip it)", "And when's the last time you were actually inside?", r"last time you were actually inside",
     ["last_inside"], lambda c: not c._lives_there()),
    ("condition_1_10", "3. Condition scale (all six numbers, 10 down to 1)", "Okay, makes sense. Now I want to get a feel for the shape it's in.",
     r"which one sounds closest|a 10 is brand new|if you had to pick one|which one fits best", ["condition_1_10"], None),
    ("condition_why", "3. \"What makes it a [N]?\"", "A [N]… okay. What makes it a [N]?", r"what makes it (an?|that)\b", ["condition_why"],
     lambda c: not c._past("condition_why")),
    ("big_problems", "3. Big Problems (the whole list)", "Gotcha. Now I'm going to name a few of the big problems a house can have. Let me go through the whole list, and then tell me if any of them apply to yours…",
     r"big problems a house can have|anything bigger going on|and the rest:?\s+(?!the\b)", list(BIG_ITEMS), None),
    ("updates", "3. Updates", "Okay, good to know. Now I'll name a few things that might have been updated in the last five years. Let me go through them, and then tell me which ones apply.", r"updated in the last five years|and the rest:?\s+the\b", ["updates"], None),
    ("motivation", "4. Why Now", "So [First Name]… what's got you looking at selling it now?", r"what'?s got you looking at selling",
     ["motivation"], lambda c: not _AUCTION(c)),
    ("importance_now", "4. Lock It In", "Okay… and how important is it for you to get this handled now, versus down the road?",
     r"how important is it for you", ["importance_now"], lambda c: not _AUCTION(c)),
    ("numbers_bridge", "5. Bridge", "Okay, [First Name]. I just want to make sure this is something we can actually buy…", r"couple quick numbers", [], None),
    ("mortgage_status", "5. Payments current or behind", "On the mortgage, are the payments current right now, or has it gotten behind?",
     r"payments current right now", ["mortgage_status"], lambda c: not _AUCTION(c)),
    ("sale_date", "5. Sale Date", "Do you know what date the sale is set for?  (no auction yet: \"And has the lender sent anything about a sale date…\")",
     r"what date the sale is set for|sent anything about a sale date|record i'?m seeing shows", ["sale_date"],
     lambda c: _AUCTION(c) or c._behind()),
    ("total_owed", "5. Total Payoff", "Alright. Now, the total payoff… Counting everything:", r"owed all together", ["total_owed"], None),
    ("payoff_includes", "5. \"what's included in that?\" (only if they gave a number)", "Okay, about [$X]… And what's included in that?", r"what'?s included in that", ["payoff_includes"],
     lambda c: money(c.slots.get("total_owed"), assume_k=True) is not None and not c._past("payoff_includes")),
    ("months_behind", "5. Months Behind", "Okay. And about how many months behind is it?", r"how many months behind", ["months_behind"],
     lambda c: _AUCTION(c) or c._behind()),
    ("bankruptcy", "5. Bankruptcy", "Got it. Last one, and no judgment at all… have you ever filed bankruptcy",
     r"filed bankruptcy", ["bankruptcy"], None),
    ("thanks_bridge", "5. Bridge Into The Ending", "Okay. I really appreciate you walking me through all that, [First Name].",
     r"appreciate you walking me through", [], None),
]
ORDER = [s[0] for s in STEPS]
# Lines with nothing to answer, said on the way into the next line. ONLY these are chained (call 47: every step
# without a field was treated as one, so the long opening speech was bolted onto the answer to "what was your
# name?", and "What makes it a [N]?" was handed over as a line with no question in it).
LEAD_IN_STEPS = ("numbers_bridge", "thanks_bridge")
# A follow-up to the answer before it: asked once, in its own section, never brought back later.
PROBE_STEPS = ("condition_why", "payoff_includes")
_UNSURE = re.compile(r"^\s*(unknown|not sure|declined|n/?a|not mentioned|ambiguous\b.*)\s*$", re.I)
_STEP = {s[0]: s for s in STEPS}
_SAID = {s[0]: re.compile(s[3], re.I) for s in STEPS}
# Script lines that lead into the next one and have no question of their own. Call 38: Jake said one as a whole
# reply three times and both sides waited 5 to 9 seconds, because the seller had nothing to answer.
RETRACT_RX = re.compile(r"(may|might|must) have (gotten|got|heard) that wrong|i misheard|heard (you|that) wrong", re.I)
LEAD_IN_RX = re.compile(r"basics straight real quick|couple quick numbers|appreciate you walking me through", re.I)


# Open questions with no field of their own: a bare "yeah" does not answer them.
OPEN_ASK_RX = re.compile(r"what makes it an? [^?]{1,20}\?|what'?s included in that\?|what'?s got you looking at selling[^?]*\?", re.I)


def asks_open(text: str) -> bool:
    """True when Jake's line ENDS on one of the open questions."""
    said = re.sub(r"\[[^\]]*\]", "", text or "").strip()
    m = None
    for m in OPEN_ASK_RX.finditer(said):
        pass
    return bool(m) and not said[m.end():].strip(" .…")


def lead_in_hanging(text: str) -> bool:
    """True when Jake's reply stops on a lead-in: nothing for the seller to answer comes after it."""
    said = re.sub(r"\[[^\]]*\]", "", text or "")
    m = None
    for m in LEAD_IN_RX.finditer(said):
        pass
    return bool(m) and "?" not in said[m.end():]
ENDINGS = ("A", "B", "C", "D", "E")
# Call 47: after "what was your name?" Jake answered and ran on through a 25-second script block; on push-back
# four replies in a row were cut off, each ending on the next script question.
_OFF_PATH = ("If the seller did NOT answer your last line and said something else instead (a question, an objection, push-back, "
             "\"what?\", side talk), this reply is ONLY your answer to that: one or two short sentences from the objection buckets, "
             "with its Redirect line if it has one, and NO script line or script question after it. The system gives you the "
             "script line back on your next turn.")
_DECLINED = re.compile(r"declin|refus|won'?t say|don'?t know|not sure|unknown|no idea", re.I)


def jake_mode(lead: dict | None = None) -> bool:
    """Jake v13 is the default script (user decision 2026-12-23). Sam's FUS v5.3 path runs when a call
    says "script": "sam", when VOICE_AGENT_SCRIPT=sam, or in the free / speech-to-speech test modes,
    which were built on Sam's prompt."""
    lead = lead or {}
    s = str(lead.get("script") or os.environ.get("VOICE_AGENT_SCRIPT", "")).strip().lower()
    if s in ("sam", "fus"):
        return False
    if s == "jake":
        return True
    mode = str(lead.get("mode") or os.environ.get("VOICE_AGENT_MODE", "")).strip().lower()
    return mode in ("", "script")


def auction_set(lead: dict) -> bool:
    t = str(lead.get("seller_type") or "").strip().lower()
    if t in ("auction", "auction set", "auction_set"):
        return True
    if t in ("no_auction", "no auction", "pre-foreclosure", "preforeclosure"):
        return False
    return bool(str(lead.get("sale_date") or "").strip())


def opener_kind(lead: dict) -> str:
    k = str(lead.get("opener") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if k in ("call_now", "callnow"):
        return "call_now"
    if k in ("inbound", "calls_in", "seller_calls_in") or str(lead.get("call_direction") or "").lower() == "inbound":
        return "inbound"
    return "appointment"


def fixed_lines(lead: dict) -> dict:
    """What is said before the model speaks. The opener is only the script's first beat
    ("Hey, Linda?…"): the seller answers, then the model continues the opener from the script."""
    name = (lead.get("seller_first_name") or "").strip()
    if opener_kind(lead) == "inbound":
        opener = "Hello, this is Jake."
    else:
        opener = f"Hey, {name}?" if name else "Hello?"
    return {"opener": opener, "hello": "Hello?",
            "screening": f"Hi, this is Jake. Is {name} around?" if name else "Hi, this is Jake."}


QUICK_STEPS = ("condition_1_10", "total_owed")


def quick_test(lead: dict | None) -> bool:
    """A test call that asks only the two numbers the deal check needs, then passes off."""
    return str((lead or {}).get("quick") or "").strip().lower() in ("1", "true", "yes", "on")


def transfer_intro(lead: dict) -> str:
    """Ending A, said to both once the specialist is on."""
    hbs = (lead.get("hbs_name") or "").strip() or "Hey"
    name = (lead.get("seller_first_name") or "").strip()
    where = (lead.get("address") or lead.get("street") or "").strip()
    a = f"{hbs}, I've got {name or 'the homeowner'} on with me" + (f" about {where}" if where else "") + "…"
    return a + (f" {name}, you're in good hands." if name else " You're in good hands.") + " I'll let you two talk."


def lead_block(lead: dict, today: _dt.date | None = None) -> str:
    today = today or _dt.date.today()
    g = lambda k: str(lead.get(k) or "").strip() or "(blank)"  # noqa: E731
    lines = [
        "# Lead info for THIS call (never read aloud as a list)",
        f"Today's date: {today.strftime('%A, %B %-d, %Y')}",
        f"How the call started: {opener_kind(lead)} (use that opener; you have ALREADY said its first words, see the conversation)",
        f"Seller type: {'auction set' if auction_set(lead) else 'no auction yet'}",
        f"First name: {g('seller_first_name')} · Street: {g('street')} · Beds: {g('beds')} · Baths: {g('baths')} · Square feet: {g('sqft')}",
        f"Sale date on our record: {g('sale_date')}",
        f"Home Buying Specialist [HBS]: {g('hbs_name')} · his number: {g('hbs_number')}",
        f"Times to offer in ending B: [option A] = {g('slot_a')} · [option B] = {g('slot_b')}",
        "If beds/baths/square feet are blank, use the script's \"(If nothing shows on our end:)\" line.",
    ]
    if quick_test(lead):
        lines.append("SHORT TEST CALL (an internal test of the pass-off with a teammate, not a real seller): after your opener, "
                     "ask ONLY these two questions, one at a time, each as one short sentence, and do NOT explain the scale or read out "
                     "what the numbers mean: first \"On a scale of 1 to 10, what condition is the house in?\", then "
                     "\"And roughly how much do you owe on it in total?\". Take whatever number they give. Skip every other script step, "
                     "including the bridges and the lead-ins. Then follow the DECISION in the call state.")
    return "\n".join(lines)


class JakeChecklist(Checklist):
    """Jake's place in the script, held in code.

    Two things are tracked for every step: has Jake SAID its line (seen in his own spoken words, so
    there is no lag), and has the seller ANSWERED it (the note-taker's fields, which can be one turn
    behind). A step is done when it is answered, or when it has been asked twice ("never push twice
    on the same question"), or, for a line with no answer to collect, once it has been said.
    Nothing ends the call as a pass-off or a dead deal while a step is open.
    """

    def __init__(self, lead: dict | None = None, **_):
        super().__init__(lead)
        self.transfer_ready = False       # set by the session when a live transfer can be tried
        self.transfer_failed = False
        self.transfer_live = False            # the specialist is being called right now
        self.asked: dict[str, int] = {}   # step -> how many of Jake's replies contained its line
        self.last_step: str | None = None
        self.pointer_on = True            # off once the call goes on in Spanish (the lines are no longer recognisable)
        self.turn_no = 0                  # seller turns so far
        self._saved_at: dict[str, int] = {}   # field -> the seller turn its value was last saved on
        self.ambiguous: dict[str, str] = {}   # field -> the two values the seller gave without picking one
        self.bp_said: set[str] = set()        # big-problems items Jake has actually spoken
        self.early: dict[str, int] = {}       # SAY_BACK fact given before its question -> on-path replies it has been offered in

    # -- what Jake said -------------------------------------------------------------------
    def mark_said(self, text: str) -> list[str]:
        """Call with each reply Jake has spoken. Returns the steps it contained."""
        hit = [k for k in ORDER if _SAID[k].search(text or "")]
        for k in hit:
            self.asked[k] = self.asked.get(k, 0) + 1
        if hit:
            self.last_step = hit[-1]
        if hit:
            for k in list(self.early):
                self.early[k] += 1
        if "big_problems" in hit:
            part = re.split(r"updated in the last five years", text or "", flags=re.I)[0]
            self.bp_said |= {k for k, rx in BP_WORDS.items() if re.search(rx, part, re.I)}
        if self.asked.get("big_problems") and any(ORDER.index(k) > ORDER.index("big_problems") for k in hit):
            self._close_list()                            # he has moved on: the list's moment has gone
        return hit

    def _close_list(self) -> list[str]:
        """The list is read ONCE. An item Jake said that the seller did not bring up is a no. (Simulations of
        2026-12-30: every unnamed item was read back as "And the rest: …", up to three passes over one list.)"""
        gone = [k for k in BIG_ITEMS if k in self.bp_said and not self.slots.get(k)]
        for k in gone:
            self.slots[k] = NOT_MENTIONED
            self._saved_at[k] = self.turn_no
        if gone:
            self._sum_list()
        return gone

    def _sum_list(self) -> None:
        yes = [f"{BIG_ITEMS[k]}: {self.slots[k]}" for k in BIG_ITEMS
               if k in self.slots and not _is_no(self.slots[k]) and not _UNSURE.match(self.slots[k])]
        self.slots["big_problems"] = "; ".join(yes) if yes else ("none" if not self.open_items() else "none so far")

    def fields_asked_in(self, text: str) -> set[str]:
        """The fields that the questions in this line of Jake's ask for."""
        return {f for k in ORDER if _SAID[k].search(text or "") for f in _STEP[k][4]}

    def record(self, answers: dict) -> list[str]:
        changed = []
        for k, v in (answers or {}).items():
            if k in FIELDS and isinstance(v, str) and v.strip() and v.strip().lower() not in ("", "none?", "unknown?"):
                v = self._vet(k, v.strip())
                if v is None:
                    continue
                old = self.slots.get(k)
                if old and not _UNSURE.match(old) and _UNSURE.match(v):
                    continue                              # "never" is not replaced by "declined" (call 10 of the simulations)
                if self.slots.get(k) != v.strip():
                    self.slots[k] = v.strip()
                    changed.append(k)
                    self._saved_at[k] = self.turn_no
                    step = next((s for s in ORDER if k in _STEP[s][4]), None)
                    if k in SAY_BACK and step and not self.asked.get(step) and not _UNSURE.match(v.strip()):
                        self.early[k] = 0                 # given before he asked: said back once, never asked
        if "on_title" in changed and not self.slots.get("decision_maker") and re.search(
                r"\b(me|my|mine|i|myself)\b", self.slots["on_title"], re.I):
            self.slots["decision_maker"] = "owner (on title)"     # "it's in my name": never asked "are you the owner?" after that
            changed.append("decision_maker")
        if self.asked.get("big_problems") and any(k in BIG_ITEMS for k in (answers or {})):
            changed += self._close_list()                 # the seller answered the list: what they left out is a no
        if any(k in BIG_ITEMS for k in changed):          # one summary line for the deal check and the outcome
            self._sum_list()
        return changed

    def _vet(self, k: str, v: str) -> str | None:
        """What the note-taker may save. Call 47: it saved condition 5 from "needs some paint" (the seller had said
        seven), and "wants to sell now" from "tomorrow at ten"."""
        step = next((s for s in ORDER if k in _STEP[s][4]), None)
        if re.fullmatch(r"n/?a|not applicable", v, re.I) and step and not self.asked.get(step):
            return None                                   # nothing is "not applicable" before it has been asked
        if self.asked.get("thanks_bridge") and k != "email" and not (step and self.asked.get(step)):
            return None                                   # the questions are over: nothing new for one that was never asked
        if re.fullmatch(r"declined", v, re.I) and not (self.last_step and k in _STEP[self.last_step][4]):
            return None                                   # only the question Jake just asked can be declined
        if k == "condition_1_10":
            nums = list(dict.fromkeys(re.findall(r"(?<![\d.])(10|[1-9])(?![\d.])", v)))
            if len(nums) == 1:                             # "ambiguous: 7 or unsure" is a seven (simulation 12)
                self.ambiguous.pop(k, None)
                return nums[0] if re.match(r"\s*ambiguous", v, re.I) else v
            if len(nums) >= 2:
                self.ambiguous[k] = " or ".join(nums[:2])
                return None
            return v if _UNSURE.match(v) else None        # a description is not a number
        return v

    def _past(self, step: str) -> bool:
        """Jake has already said a later script line: this step's moment has gone."""
        i = ORDER.index(step)
        return any(self.asked.get(k) for k in ORDER[i + 1:])

    def track_fields(self) -> dict:
        """The fields the note-taker listens for right now."""
        if not self.asked.get("thanks_bridge"):
            return FIELDS
        # the ending: the email, plus a late answer to a question that was asked and is still empty (the notes run a turn behind)
        late = {f for k in ORDER if self.asked.get(k) for f in _STEP[k][4] if not self.slots.get(f)}
        return {k: d for k, d in FIELDS.items() if k == "email" or k in late}

    def turn_done(self) -> None:
        super().turn_done()
        self.turn_no += 1

    def retract(self, turns: int = 4) -> list[str]:
        """Jake has just said he got something wrong. What the note-taker saved in the last few turns for a
        question Jake never asked came from the misheard words: forget it, so the question is asked properly.
        Call 39: "occupied" was heard as "auctioned", a sale date was saved, and the sale-date question was skipped."""
        asked_fields = {f for k, n in self.asked.items() if n for f in _STEP[k][4]}
        gone = [k for k, t in self._saved_at.items() if self.turn_no - t < turns and k not in asked_fields and k in self.slots]
        for k in gone:
            del self.slots[k]
            del self._saved_at[k]
        return gone

    # -- applicability / progress ---------------------------------------------------------
    def applies(self, slot: str) -> bool:
        st = _STEP.get(slot)
        if not st:
            return False
        if quick_test(self.lead) and slot not in QUICK_STEPS:
            return False                         # the short test call asks only what the deal check needs
        if slot == "status_frame" and not self.asked.get(slot) and sum(bool(self.slots.get(f)) for f in EARLY_FACTS) >= 2:
            return False                         # the seller is already giving the facts: no "this first part is pretty basic" speech
        return True if st[5] is None else bool(st[5](self))

    def open_items(self) -> list[str]:
        """Big-problems items the seller has not answered yet."""
        return [k for k in BIG_ITEMS if not self.slots.get(k)]

    def _answered(self, step: str) -> bool:
        fields = _STEP[step][4]
        return bool(fields) and all(self.slots.get(f) for f in fields)

    def done(self, step: str) -> bool:
        n = self.asked.get(step, 0)
        if not _STEP[step][4]:                            # a line that only has to be said
            return n >= 1 or not self.pointer_on
        if step in PROBE_STEPS:                           # a follow-up question: one ask, answered or not
            return self._answered(step) or n >= 1 or not self.pointer_on
        return self._answered(step) or n >= 2

    def missing(self) -> list[str]:
        if self.asked.get("thanks_bridge"):
            # Call 47: "What makes it a five?" came after "I really appreciate you walking me through all that".
            # Once the closing bridge has been said the questions are over, whatever is still open.
            return []
        return [k for k in ORDER if self.applies(k) and not self.done(k)]

    def unanswered(self) -> list[str]:
        """Steps that closed without an answer (asked twice, or a follow-up that got none)."""
        return [k for k in ORDER if _STEP[k][4] and self.asked.get(k) and self.applies(k) and self.done(k) and not self._answered(k)]

    def blockers(self) -> list[str]:
        v = self.verdict()
        return [v.note()] if v and v.band == "stop" else []

    def verdict(self):
        """dealmath on what the seller said + the value on the lead. None until the numbers are in."""
        if [k for k in self.missing() if k != "thanks_bridge"]:
            return None        # the closing bridge is said ON THE WAY into the ending: the decision must be there for that reply
        s, L = self.slots, self.lead
        value = dealmath.market_value(money(str(L.get("zillow_value") or ""), assume_k=True),
                                      money(str(L.get("realtor_value") or ""), assume_k=True),
                                      money(str(L.get("propstream_value") or ""), assume_k=True))
        raw = s.get("total_owed", "")
        total = None if _DECLINED.search(raw) else money(raw, assume_k=True)
        if total is None and re.search(r"\b(none|nothing|paid off|no mortgage|free and clear)\b", raw, re.I):
            total = 0.0
        owed = dealmath.estimate_owed(seller_total=total,
                                      propstream_open=money(str(L.get("propstream_owed") or ""), assume_k=True))
        # market condition and velocity from the lead (Podio "(Auto)" fields / the lookup service); blank = no discount
        market = {k: _num(str(L.get(f) or "")) for k, f in (("pending", "market_pending"), ("dom", "market_dom"),
                  ("sold_30", "sold_30"), ("sold_90", "sold_90"), ("sold_180", "sold_180"))}
        return dealmath.evaluate(value, owed, condition=_num(s.get("condition_1_10")),
                                 big_problems=_has_major_problem(s.get("big_problems")) or any(
                                     k in s and not _is_no(s[k]) and not _UNSURE.match(s[k])     # "unknown" / "not mentioned" is not a yes
                                     for k in ("bp_roof", "bp_fire", "bp_mold", "bp_foundation")),
                                 **{k: v for k, v in market.items() if v is not None})

    def ending(self) -> str | None:
        """A/B = pass-off, C = dead deal. None while fields are missing. Stop only when it is clear
        (user decision 2026-12-23): no house value or no payoff number means pass-off."""
        forced = str(self.lead.get("force_ending") or "").strip().upper()
        if forced in ENDINGS:
            return forced
        v = self.verdict()
        if v is None:
            return None
        if v.band == "stop":
            return "C"
        return "A" if (self.transfer_ready and not self.transfer_failed) else "B"

    def _pointer(self) -> list[str]:
        miss = self.missing()
        total = [k for k in ORDER if self.applies(k)]
        lines = [f"POINTER: {len(total) - len(miss)} of {len(total)} script steps are done."]
        if not miss:
            return lines + ["Every script step is done."]
        name = str(self.lead.get("seller_first_name") or "").strip()
        # the name is filled in here: a "[First Name]" in the note was said out loud once (simulation 03, 2026-12-30)
        fill = lambda t: (t.replace("[First Name]", name) if name else t.replace(", [First Name]", "").replace(" [First Name]", ""))  # noqa: E731
        cue = lambda k: f"{_STEP[k][1]} → it starts: \"{fill(_STEP[k][2])}\""  # noqa: E731
        last = self.last_step
        # Anything left open is either asked right away or circled back to before the ending (user, 2026-12-23).
        # The closing bridge ("I really appreciate you walking me through all that") is never offered while a
        # question is still open: the open ones come first, one at a time, in the script's words.
        left = [k for k in miss if k not in ("thanks_bridge", last)]
        nxt = next((k for k in miss if last and ORDER.index(k) > ORDER.index(last)), None) if last else miss[0]
        circling = nxt in (None, "thanks_bridge") and bool(left)
        if circling:
            nxt = left[0]
        nxt_txt = cue(nxt) if nxt else "the ending the DECISION names"
        if nxt in LEAD_IN_STEPS:
            # a line that only has to be said: it is never a reply by itself
            after = next((k for k in miss if ORDER.index(k) > ORDER.index(nxt) and k not in ("thanks_bridge",)), None)
            go_on = cue(after) if after and nxt != "thanks_bridge" else "the ending the DECISION names"
            nxt_txt += (". That line has no question in it, so do not stop after it: in the SAME reply go straight on to: " + go_on)
        ahead = [k for k in miss if nxt and nxt not in LEAD_IN_STEPS and ORDER.index(k) > ORDER.index(nxt)
                 and k not in LEAD_IN_STEPS][:2]
        if last and last in miss:
            # the seller's answer to it may not be in the notes yet: Jake heard it, the notes did not
            lines.append(f"The last script step you said: {_STEP[last][1]}. If the seller just answered it, your next line is: "
                         + nxt_txt + ". " + _OFF_PATH)
        else:
            lines.append("Your next line is: " + nxt_txt + ". " + _OFF_PATH)
        if ahead:
            # Simulations of 2026-12-30: the notes land after the reply has started, and a fact given in passing
            # ("it's in my name") may never be noted, so the next line was asked although the seller had answered it.
            lines.append("BEFORE you ask that line: if the seller has ALREADY given its answer at any point in this call (even "
                         "if it is not in the notes above), do not ask it and do not say any part of that line. Say one short clause with "
                         "their fact, then ONE line: the first of these they have not answered: " + " | ".join(cue(k) for k in ahead))
        back = [k for k, n in self.early.items() if n < 2 and self.slots.get(k)]
        if back:
            lines.append("GIVEN BEFORE YOU ASKED (saved; their questions are skipped, never ask them): "
                         + "; ".join(f"{SAY_BACK[k]} = {self.slots[k]}" for k in back)
                         + ". Say each one back ONCE, as a few words in front of your next script line, the way a person checks they "
                         "heard right (\"You said about ninety-six thousand owed all together…\", \"And it's you and your sister on "
                         "title…\"). No question mark on it and no \"is that right?\": the seller corrects you if it is wrong. If you "
                         "have already said one back, do not say it again.")
            if "condition_1_10" in back:
                lines.append("The condition number was given before the seller heard our scale. Do NOT read the scale. Say the number back "
                             "with what it means on our scale in one short clause (" + SCALE_MEANS + "), then ask what makes it that "
                             "number: \"A five… so it needs paint and updating. What makes it a five?\"")
        if self.ambiguous.get("condition_1_10") and not self.slots.get("condition_1_10") and not self._past("condition_1_10"):
            lines.append("The seller gave two condition numbers (" + self.ambiguous["condition_1_10"] + ") and did not pick one. Before "
                         "anything else, your whole reply is: \"Which one fits best?\" Do not ask why in that reply.")
        twice = [k for k in ORDER if _STEP[k][4] and k not in PROBE_STEPS and self.asked.get(k, 0) >= 2 and not self._answered(k)]
        if twice:
            lines.append("Asked twice with no answer, FINISHED, never ask again unless the seller brings it up: "
                         + ", ".join(_STEP[k][1] for k in twice))
        if circling:
            lines.append("CIRCLE BACK before the ending: these are still open. Ask them now, one per reply, in the script's words, "
                         "then say the closing bridge. Skip any the seller has already answered at any point in the call; if none "
                         "is left to ask, say the closing bridge now: " + " | ".join(cue(k) for k in left))
        else:
            later = [k for k in left if k != nxt and last and ORDER.index(k) < ORDER.index(last)]
            if later:
                lines.append("Still open from earlier (ask one now if it fits here; otherwise the system brings it back before the "
                             "ending, nothing is dropped): " + ", ".join(_STEP[k][1] for k in later))
        items = [k for k in self.open_items() if k not in self.bp_said]
        if self.asked.get("big_problems") and items and len(items) < len(BIG_ITEMS) and self.asked["big_problems"] < 2:
            lines.append("You were cut off before you had said these big-problems items: " + ", ".join(BIG_ITEMS[k] for k in items)
                         + ". Say the script's line once: \"And the rest: " + ", ".join(BIG_ITEMS[k] for k in items)
                         + "?\" Never read back an item you already said: one the seller did not bring up is a no.")
        return lines

    def note(self) -> str:
        have = [f"{k}={v}" for k, v in self.slots.items() if k in FIELDS and k not in BIG_ITEMS or k == "big_problems"]
        miss = self.missing()
        lines = ["CALL STATE (system note, never read aloud; kept for you by the system; the seller's answers in it can be one turn behind):"]
        if have:
            lines.append("Already answered (do not ask again): " + "; ".join(have))
        lines += self._pointer() if self.pointer_on else (
            ["Script parts still needed, in order: " + " → ".join(_STEP[k][1] for k in miss)] if miss else [])
        fresh = [msg for key, msg in self._checks() if self._seen.get(key, 0) < 2]
        if fresh and "total_owed" in self.slots:
            lines.append("The numbers may not add up (" + " | ".join(fresh) + "): use the script's \"When The Numbers Don't Add Up\" line, once.")
        e = self.ending()
        if e in ("A", "B"):
            v = self.verdict()
            flag = " (borderline: flagged for the specialist)" if v is not None and v.band == "borderline" else ""
            if e == "A" and self.transfer_live:
                who = str(self.lead.get("hbs_name") or "").strip() or "He"
                lines.append("DECISION: pass-off; the specialist is being called RIGHT NOW and the seller is holding. Do NOT write the transfer "
                             "action again and do NOT use ending B. If the seller says or asks something, ANSWER what they actually asked, in ONE "
                             "short calm sentence, then stop. Examples: asked who is coming on: "
                             f"\"{who} is our Home Buying Specialist, he goes over the numbers with you. He's just coming on now.\"; "
                             "asked how long: \"Just a few more seconds.\"; said okay or thanks: \"He's just coming on now.\"")
            elif e == "A" and quick_test(self.lead):
                who = str(self.lead.get("hbs_name") or "").strip()
                who = f"{who}, our Home Buying Specialist," if who else "our Home Buying Specialist"
                lines.append("DECISION: pass-off" + flag + ". SHORT TEST CALL: skip the 15 to 20 minutes question and the email. Say exactly "
                             f"\"Perfect. Stay right here with me, I'm getting {who} on the line for you now.\" and write the transfer action in the same reply. "
                             "Do NOT say the \"[HBS], I've got…\" line yourself: the system says it when he joins.")
            elif e == "A":
                lines.append("DECISION: pass-off" + flag + ". Use ending A. After the seller says yes, get the email and say it back, "
                             "say \"Perfect. Stay right here with me, I'm getting him on the line for you now.\" and write the transfer action. "
                             "Do NOT say the \"[HBS], I've got…\" line yourself: the system says it when he joins.")
            else:
                why = "the specialist did not pick up" if self.transfer_failed else "no closer is free right now"
                lines.append(f"DECISION: pass-off{flag}; {why}. Use ending B (scheduled), then end_call with pass_off.")
        elif e == "C":
            lines.append("DECISION: dead deal. Use ending C, then end_call with not_qualified.")
        elif e in ("D", "E"):
            lines.append(f"DECISION (test call): use ending {e}.")
        else:
            lines.append("No DECISION yet: finish the script steps above first. Do not use ending A, B or C yet.")
        lines.append("A fact the seller gave in their very last turn may not be listed yet: trust what you heard.")
        return "\n".join(lines)
