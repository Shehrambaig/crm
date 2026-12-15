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

_EMPTY = {"", "none?", "unknown?"}


def money(v: str | None) -> float | None:
    """Rough dollars from '150k', '$150,000', '1.2 million', 'about 90 grand'."""
    if not v:
        return None
    t = v.lower().replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(k|thousand|grand|m|mil|million)?\b", t)
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2) or ""
    if unit in ("k", "thousand", "grand"):
        n *= 1_000
    elif unit in ("m", "mil", "million"):
        n *= 1_000_000
    return n


def _num(v: str | None) -> float | None:
    if not v:
        return None
    m = re.search(r"\d+(?:\.\d+)?", v)
    return float(m.group(0)) if m else None


MAJOR = re.compile(r"foundation|fire|mold|roof|collaps|gutted|sagging|structural|flood|condemn", re.I)
NONE_RX = re.compile(r"^\s*(none|no|nothing|n/?a|paid off|free and clear|nope)\b", re.I)


class Checklist:
    def __init__(self, lead: dict | None = None):
        self.slots: dict[str, str] = {}
        self.lead = lead or {}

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
        return "behind" in ms or (_num(self.slots.get("months_behind")) or 0) > 0

    def _no_mortgage(self) -> bool:
        ms = (self.slots.get("mortgage_status") or "").lower()
        return "no mortgage" in ms or bool(NONE_RX.match(self.slots.get("total_owed") or ""))

    def _lives_there(self) -> bool:
        return bool(re.search(r"\b(owner|me|i do|we do|i live|we live|myself|us)\b",
                              self.slots.get("occupancy") or "", re.I))

    def applies(self, slot: str) -> bool:
        if slot == "last_inside":
            return not self._lives_there()
        if slot in ("months_behind", "past_due"):
            return self._behind()
        if slot == "sale_date":
            return self._behind() or "foreclos" in (self.lead.get("lead_type") or "").lower()
        if slot == "mortgage_status":
            return not NONE_RX.match(self.slots.get("total_owed") or "x")
        return True

    def missing(self) -> list[str]:
        return [k for k in ORDER if self.applies(k) and not self.slots.get(k)]

    # -- contradictions -------------------------------------------------------
    def contradictions(self) -> list[str]:
        s = self.slots
        out = []
        total = money(s.get("total_owed"))
        liens = money(s.get("other_liens"))
        past = money(s.get("past_due"))
        ask = money(s.get("asking_price"))
        cond = _num(s.get("condition_1_10"))
        if total and liens and liens > total and not re.search(r"on top|plus|extra|separate", s.get("other_liens", ""), re.I):
            out.append(f"the lien/second loan ({s['other_liens']}) is bigger than the total owed ({s['total_owed']}): "
                       "is it on top of that total, or part of it?")
        if total and past and past > total:
            out.append(f"past due ({s['past_due']}) is more than the total owed ({s['total_owed']})")
        if cond is not None and cond >= 8 and MAJOR.search(s.get("big_problems") or ""):
            out.append(f"they rated it a {s['condition_1_10']} but mentioned {s['big_problems']}: would they still call it that?")
        if ask and ask >= 5_000_000:
            out.append(f"asking price {s['asking_price']} sounds implausible for this house: confirm it")
        if "current" in (s.get("mortgage_status") or "").lower() and (_num(s.get("months_behind")) or 0) > 0:
            out.append("they said the mortgage is current but also gave months behind")
        return out

    def ready_for_passoff(self) -> bool:
        return not self.missing() and not self.contradictions()

    # -- the per-turn note ------------------------------------------------------
    def note(self) -> str:
        have = [f"{k}={v}" for k, v in self.slots.items()]
        miss = self.missing()
        lines = ["CALL STATE (system note, never read aloud; built from what you saved with record_answers):"]
        if have:
            lines.append("Already answered (don't re-ask; confirm briefly only if needed): " + "; ".join(have))
        if miss:
            lines.append(f"Next unanswered script question: {miss[0]}. Still missing after that: "
                         + (", ".join(miss[1:]) or "nothing"))
        else:
            lines.append("Every script field is answered.")
        bad = self.contradictions()
        if bad:
            lines.append("Clarify gently, ONE at a time, before the pass-off: " + " | ".join(bad))
        if miss or bad:
            lines.append("Not ready for the pass-off decision yet.")
        return "\n".join(lines)
