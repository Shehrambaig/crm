"""The FUS script checklist, kept in plain code (not by a model).

Sam saves answers through the `record_answers` tool in the same reply he speaks. This
module owns the state: script order, which questions apply when, what's still missing,
and contradiction rules. Before every reply Sam gets a short CALL STATE note built from
it, so he can't skip sections or accept numbers that can't both be true.
"""
from __future__ import annotations

import re

# Script order (FUS v5.3). description = what to store.
SLOT_DESCRIPTIONS: dict[str, str] = {
    "email": "Email address as they said it.",
    "alt_phone": "A second phone number, only if the seller gives one (never in the email field).",
    "reached_out_why": "What made them reach out / what's going on with the house, in their words.",
    "property_details": "Beds / baths / square feet as confirmed or given by the seller.",
    "listing": "If listed with an agent: how it's going, when the listing ends (only if listed).",
    "decision_maker": "Who is on title / can sign; POA or executor if any.",
    "occupancy": "Who lives there: owner, tenant (lease / month to month, paying?), or empty.",
    "last_inside": "When they were last inside (n/a if they live there).",
    "condition_1_10": "Condition number 1-10 they picked.",
    "big_problems": "Big problems (leaks, roof, fire, mold, foundation, floors, cleanout, code) or 'none'.",
    "updates": "Updates in the last 5 years, or 'none'.",
    "motivation": "Why they want to sell now, in their words.",
    "importance_now": "How important it is to handle now (now / down the road).",
    "timeline": "When they'd ideally want it done.",
    "total_owed": "Everything owed all together (mortgage, behind, liens, taxes), or 'none' if paid off.",
    "principal": "Main loan principal balance by itself (only if there is a mortgage).",
    "number_source": "Where the loan number comes from: payoff statement, monthly statement, lender call, or memory.",
    "mortgage_status": "'current', 'behind', or 'no mortgage'.",
    "months_behind": "Months behind (only if behind).",
    "past_due": "Past-due amount (only if behind).",
    "sale_date": "Foreclosure sale/auction date, or 'none set' (only if behind or in foreclosure).",
    "other_liens": "Second loan / HELOC / lien / back taxes and amount, and whether it's inside the total, or 'none'.",
    "bankruptcy": "never / active / dismissed / discharged / not sure.",
    "asking_price": "Price they have in mind (and need vs like, if given).",
    "other_offers": "Other offers and amounts, or 'none'.",
}
ORDER = list(SLOT_DESCRIPTIONS)
# Free-conversation mode: the facts that decide whether a deal qualifies. The rest are nice to have.
CORE = ["motivation", "timeline", "decision_maker", "condition_1_10", "big_problems", "total_owed",
        "mortgage_status", "sale_date", "asking_price"]
_NO_DATE = re.compile(r"^\s*(none|no\b|not set|nothing|n/?a|unknown|not sure)", re.I)

_EMPTY = {"", "none?", "unknown?"}
DECLINED_RX = re.compile(r"\b(declined|refused|won'?t say|would not say|wouldn'?t say)\b", re.I)
_UNIT = {"k": 1e3, "thousand": 1e3, "grand": 1e3, "m": 1e6, "mil": 1e6, "million": 1e6}
_NUM_RX = re.compile(r"(\d+(?:\.\d+)?)\s*(k|thousand|grand|mil|million|m)?\b")


def money(v: str | None, *, assume_k: bool = False) -> float | None:
    """Rough dollars from '150k', '$150,000', '1.2 million', 'about 90 grand',
    '150 to 160k' (range -> low end, sharing the unit), '3 months, about 4500' (-> 4500).
    `assume_k`: a bare number under 1000 means thousands (house debts and prices)."""
    if not v:
        return None
    t = v.lower().replace(",", "")
    hits = [(float(n), u or "", m.start()) for m in _NUM_RX.finditer(t) for n, u in [m.groups()]]
    # drop things that are not money: years, and counts followed by a time unit
    cands = []
    for n, u, pos in hits:
        after = t[pos:pos + 24]
        if not u and 1900 <= n <= 2100 and len(hits) > 1:
            continue
        if not u and re.match(r"[\d.]+\s*(months?|mos?\b|years?|yrs?|weeks?|days?|payments?|%|percent)", after):
            continue
        cands.append((n, u, pos))
    if not cands:
        return None
    n, u, pos = cands[0]
    if not u and len(cands) > 1:
        n2, u2, pos2 = cands[1]
        if u2 and re.fullmatch(r"\s*(to|or|-|–)\s*", t[pos + len(str(int(n)) if n == int(n) else str(n)):pos2] or " "):
            u = u2  # "150 to 160k"
    if u:
        return n * _UNIT[u]
    if assume_k and n < 1000:
        return n * 1000
    return n


def _num(v: str | None) -> float | None:
    if not v:
        return None
    m = re.search(r"\d+(?:\.\d+)?", v)
    return float(m.group(0)) if m else None


MAJOR = re.compile(r"foundation|fire|mold|roof|collaps|gutted|sagging|structural|flood|condemn", re.I)
_NEW_FIX = re.compile(r"\b(new|replaced|redone|redid|fixed|repaired)\s+(the\s+)?(roof|foundation)\b|"
                      r"\b(roof|foundation)\s+(is|was|got|been)\s+(new|replaced|redone|fixed|repaired)\b", re.I)
_NONE_START = re.compile(r"^\s*(none|no|nothing|n/?a|nope|not really)\b", re.I)


def _is_none(v: str | None) -> bool:
    """'none', 'no', 'paid off', 'free and clear'... but not 'no idea, maybe 80k'."""
    t = (v or "").strip().lower()
    if not t or re.search(r"\d", t) or re.search(r"no idea|not sure|don'?t know|unsure", t):
        return False
    return bool(re.match(r"(none|no|nothing|n/?a|nope|paid off|free and clear|no mortgage|owned outright)\b", t))


def _has_major_problem(v: str | None) -> bool:
    t = v or ""
    if _NONE_START.match(t):
        return False
    return bool(MAJOR.search(_NEW_FIX.sub(" ", t)))


class Checklist:
    def __init__(self, lead: dict | None = None, *, core_only: bool = False):
        self.slots: dict[str, str] = {}
        self.lead = lead or {}
        self.core_only = core_only
        self._seen: dict[str, int] = {}  # contradiction key -> seller turns it has stayed open

    def record(self, answers: dict) -> list[str]:
        changed = []
        for k, v in (answers or {}).items():
            if k in SLOT_DESCRIPTIONS and isinstance(v, str) and v.strip() and v.strip().lower() not in _EMPTY:
                if self.slots.get(k) != v.strip():
                    self.slots[k] = v.strip()
                    changed.append(k)
        return changed

    # -- applicability --------------------------------------------------------
    def _behind(self) -> bool:
        ms = (self.slots.get("mortgage_status") or "").lower()
        if re.search(r"\b(not|never|isn'?t|aren'?t|no)\b[^.;,]*\bbehind\b", ms):
            return False
        return "behind" in ms or (_num(self.slots.get("months_behind")) or 0) > 0

    def _no_mortgage(self) -> bool:
        ms = (self.slots.get("mortgage_status") or "").lower()
        return "no mortgage" in ms or _is_none(self.slots.get("total_owed"))

    def _lives_there(self) -> bool:
        occ = self.slots.get("occupancy") or ""
        # Call 47: "occupied by son; seller and wife moved out" was read as the seller living there (the word "seller"),
        # and "when were you last inside?" was switched off.
        if re.search(r"\b(tenant|renter|rented|renting|vacant|empty|nobody|no one|moved out|moved away|no longer live|not living|"
                     r"(don'?t|doesn'?t|do not|does not) live)\b", occ, re.I):
            return False
        return bool(re.search(r"\b(owner|i do|we do|i live|we live|myself|me and|my (wife|husband|family)|seller)\b|^\s*(me|us)\s*$",
                              occ, re.I))

    def _listed(self) -> bool:
        return str(self.lead.get("listed") or "").strip().lower() in ("yes", "y", "true", "listed")

    def applies(self, slot: str) -> bool:
        if slot == "alt_phone":
            return False  # optional: never counts as missing
        if slot == "last_inside":
            return not self._lives_there()
        if slot == "listing":
            return self._listed()
        if slot in ("principal", "number_source", "mortgage_status"):
            return not self._no_mortgage()
        if slot in ("months_behind", "past_due"):
            return self._behind()
        if slot == "sale_date":
            return self._behind() or "foreclos" in (self.lead.get("lead_type") or "").lower()
        return True

    def missing(self) -> list[str]:
        if self.core_only:
            return [k for k in CORE if self.applies(k) and not self._has(k)]
        return [k for k in ORDER if self.applies(k) and not self.slots.get(k)]

    def _has(self, k: str) -> bool:
        if k == "motivation":  # why they reached out, in their words, is the same fact
            return bool(self.slots.get("motivation") or self.slots.get("reached_out_why"))
        return bool(self.slots.get(k))

    def optional_missing(self) -> list[str]:
        return [k for k in ORDER if k not in CORE and k != "reached_out_why" and self.applies(k) and not self.slots.get(k)]

    def sale_set(self) -> bool:
        v = self.slots.get("sale_date", "")
        return bool(v) and not _NO_DATE.search(v)

    def declined(self) -> list[str]:
        return [k for k, v in self.slots.items() if DECLINED_RX.search(v)]

    # -- contradictions -------------------------------------------------------
    def _checks(self) -> list[tuple[str, str]]:
        s = self.slots
        out: list[tuple[str, str]] = []
        total = money(s.get("total_owed"), assume_k=True)
        liens = money(s.get("other_liens"), assume_k=True)
        past = money(s.get("past_due"))
        ask = money(s.get("asking_price"), assume_k=True)
        cond = _num(s.get("condition_1_10"))
        on_top = bool(re.search(r"on top|plus|extra|separate|not (part|included|inside)", s.get("other_liens", ""), re.I))
        if total and liens and liens > total and not on_top:
            out.append(("lien_gt_total",
                        f"the lien/second loan ({s['other_liens']}) is bigger than the total owed ({s['total_owed']}): "
                        "is it on top of that total, or part of it?"))
        if total and past and past > total:
            out.append(("past_gt_total", f"past due ({s['past_due']}) is more than the total owed ({s['total_owed']})"))
        if cond is not None and cond >= 8 and _has_major_problem(s.get("big_problems")):
            out.append(("cond_vs_problems",
                        f"they rated it a {s['condition_1_10']} but mentioned {s['big_problems']}: would they still call it that?"))
        if ask and ask >= 5_000_000:
            out.append(("ask_implausible", f"asking price {s['asking_price']} sounds implausible for this house: confirm it"))
        ms = (s.get("mortgage_status") or "").lower()
        if re.search(r"\bcurrent\b(?!ly)", ms) and "behind" not in ms and (_num(s.get("months_behind")) or 0) > 0:
            out.append(("current_but_behind", "they said the mortgage is current but also gave months behind"))
        return out

    def contradictions(self) -> list[str]:
        return [msg for _, msg in self._checks()]

    def blockers(self) -> list[str]:
        """Facts that make this NOT a pass-off however the seller sounds."""
        s = self.slots
        out = []
        total = money(s.get("total_owed"), assume_k=True) or 0
        liens = money(s.get("other_liens"), assume_k=True) or 0
        ask = money(s.get("asking_price"), assume_k=True)
        on_top = bool(re.search(r"on top|plus|extra|separate|not (part|included|inside)", s.get("other_liens", ""), re.I))
        owed = total + (liens if on_top else 0)
        if ask and owed and owed >= ask:
            out.append(f"what's owed ({s.get('total_owed')}{' plus ' + s['other_liens'] if on_top else ''}) "
                       f"is at or above their asking price ({s['asking_price']}): no room")
        for k in ("total_owed", "asking_price"):
            if k in self.declined():
                out.append(f"{k} was declined: without it there is nothing to pass off")
        out += [f"still doesn't add up after asking: {msg}" for key, msg in self._checks() if self._seen.get(key, 0) >= 2]
        return out

    def turn_done(self) -> None:
        """Call once per seller turn: counts how long each contradiction has stayed open,
        so one that survives a clarifying question stops being re-asked."""
        open_now = {k for k, _ in self._checks()}
        self._seen = {k: self._seen.get(k, 0) + 1 for k in open_now}

    def ready_for_passoff(self) -> bool:
        return not self.missing() and not self.contradictions() and not self.blockers()

    # -- the per-turn note ------------------------------------------------------
    def note(self) -> str:
        have = [f"{k}={v}" for k, v in self.slots.items()]
        miss = self.missing()
        lines = ["CALL STATE (system note, never read aloud; kept for you by the system from what the seller has said; it can be one turn behind):"]
        if have:
            lines.append("Already answered (don't re-ask; confirm briefly only if needed): " + "; ".join(have))
        if self.core_only:
            lines.append(("Must-haves still missing: " + ", ".join(miss)) if miss else
                         "All must-haves are in: move to the pass-off decision unless something below is open.")
            opt = self.optional_missing()
            if opt:
                lines.append("Nice to have, only if it comes up naturally: " + ", ".join(opt))
            if self.sale_set():
                lines.append(f"A sale date is on record ({self.slots['sale_date']}). If it is about a week away or less and the "
                             "seller wants the specialist, hand off NOW (pass_off, ULTRA) with what you have.")
        elif miss:
            lines.append(f"Next tracked field: {miss[0]} (say any script lines that come before it first). "
                         "Still missing after that: " + (", ".join(miss[1:]) or "nothing"))
        else:
            lines.append("Every tracked field is answered.")
        lines.append("A fact the seller gave in their very last turn may not be listed yet: trust what you heard.")
        fresh = [msg for key, msg in self._checks() if self._seen.get(key, 0) < 2]
        if fresh:
            lines.append("Clarify gently, ONE at a time, before the pass-off: " + " | ".join(fresh))
        block = self.blockers()
        if block:
            lines.append("NOT a pass-off (do not ask about these again; finish the remaining fields, then use the "
                         "check-back-in wrap-up and end_call with not_qualified): " + " | ".join(block))
        elif (miss or fresh) and not (self.core_only and self.sale_set()):
            lines.append("Not ready for the pass-off decision yet: do not call end_call with pass_off.")
        return "\n".join(lines)
