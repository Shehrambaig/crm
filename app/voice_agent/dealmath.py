"""Does this deal qualify for a pass-off? Faiz's rule as a small formula Sam can run.

Faiz's rule (meeting transcript): not a deal if
    owed > market value x market discount - property condition - (profit + selling costs)

Plain words (the version to explain to the team):

    sell price = market value x market factor            (1.0 when no market numbers;
                 market factor = (1 - market condition discount) x (1 - market velocity discount))
    share      = (owed + repair allowance + costs) / sell price
    PASS        share <= PASS_SHARE
    BORDERLINE  share <= STOP_SHARE   (still passed off, flagged as thin)
    STOP        above STOP_SHARE: no room at all, Sam wraps up politely
                (unless creative_ok: a subject-to / short sale is possible -> BORDERLINE, flagged)

    costs = COSTS ($30k profit + selling costs, Faiz), but at most COSTS_CAP of value on cheap
            houses (a flat $30k stopped sold deals: a $52.8k house that made $18.9k)
    market condition discount: pending rate (low = bad) + days on market (long = bad)
    market velocity discount:  sales in the last 30 days vs the 90-day / 6-month pace;
            a slowdown past SLOW_OK starts to cost, full discount at SLOW_BAD (Faiz: 20-30%
            slowdown is normal, 50% is worrying)

    repair allowance = COND_STEP of value for each condition point below COND_FULL (1-10 scale),
                       plus BIG_PROBLEM of value if they mention fire / foundation / roof / mold ...

The shares are on a "today's Zillow value" basis (what Sam has before the call). They were
fitted on 782 signed deals (Podio Dispositions + Seller Leads, 2022-2026) and the leads
disqualified for money; see docs/ai-voice-research/deal-formula.md for the numbers.

Inputs Sam has:
  before the call: Zillow / Realtor / PropStream values, PropStream open mortgage balance
  during the call: total owed (the seller's number wins), condition 1-10, big problems
Nothing here talks to the network: callers pass numbers in.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

# ---- dials (fitted; change these, not the code) ---------------------------------------
PASS_SHARE = 0.90        # owed + repairs + costs up to 90% of the sell price: a normal deal
STOP_SHARE = 1.25        # above this there is no room even for a thin deal
COSTS = 30_000           # Faiz: profit + selling costs, "at least 30k"
COSTS_CAP = 0.15         # ...but never more than 15% of value (cheap houses)
# market condition (Faiz's starting numbers, to confirm; only used when the numbers are known)
PENDING_GOOD, PENDING_BAD, PENDING_MAX = 30, 10, 0.06   # pending rate %: 30+ costs nothing, 10 or less costs 6%
DOM_OK, DOM_BAD, DOM_MAX = 30, 120, 0.04                # days on market: 30 or less free, 120+ costs 4%
# market velocity
SLOW_OK, SLOW_BAD, VEL_MAX = 0.20, 0.60, 0.10           # slowdown up to 20% free, 60%+ costs 10%
MIN_MONTHLY_SALES = 3    # fewer sales a month than this: too few to read a slowdown
MARKET_CAP = 0.20        # the market never takes more than 20% off the value
COND_FULL = 9            # a 9 or 10 needs no repair allowance
COND_STEP = 0.01         # 1% of value per point below 9
COND_DEFAULT = 7         # unknown condition counts as a 7
BIG_PROBLEM = 0.05       # fire, foundation, roof, mold...: another 5% of value
FORECLOSURE_FEES = 8500  # Faiz: 7-10k of fees on top when they are behind (estimate only)
PS_DISAGREE = 0.25       # ignore PropStream when it is >25% away from Zillow/Realtor
OFFER_LOW, OFFER_HIGH = 0.50, 0.78   # suggested offer, share of value minus repairs (for the note only)
OFFER_TYPICAL = 0.65                 # median signed price / value

BANDS = ("pass", "borderline", "stop")


@dataclass(frozen=True)
class Value:
    amount: float | None
    source: str            # "zillow" | "realtor" | "propstream" | "seller" | "none"
    confidence: str        # "high" | "medium" | "low"
    note: str = ""


def market_value(zillow: float | None = None, realtor: float | None = None,
                 propstream: float | None = None) -> Value:
    """Faiz: trust Zillow > Realtor > PropStream, and ignore PropStream when it is far off."""
    z, r, p = (_pos(x) for x in (zillow, realtor, propstream))
    others = [x for x in (z, r) if x]
    if p and others and abs(p / (sum(others) / len(others)) - 1) > PS_DISAGREE:
        p = None
    pick = next(((x, s) for x, s in ((z, "zillow"), (r, "realtor"), (p, "propstream")) if x), None)
    if not pick:
        return Value(None, "none", "low", "no value found")
    have = [x for x in (z, r, p) if x]
    spread = (max(have) / min(have) - 1) if len(have) > 1 else None
    conf = ("high" if spread is not None and spread <= 0.10 else
            "medium" if spread is not None and spread <= 0.25 or pick[1] == "zillow" else "low")
    note = f"{len(have)} source(s)" + (f", {spread:.0%} apart" if spread is not None else "")
    return Value(pick[0], pick[1], conf, note)


@dataclass(frozen=True)
class Owed:
    amount: float | None
    source: str            # "seller" | "estimate" | "propstream" | "none"


def estimate_owed(*, seller_total: float | None = None, principal: float | None = None,
                  months_behind: float | None = None, payment: float | None = None,
                  behind: bool = False, propstream_open: float | None = None,
                  paid_off: bool = False) -> Owed:
    """The seller's own total wins. Otherwise principal + months behind x payment
    (+ foreclosure fees when behind), else PropStream's open mortgage balance."""
    if paid_off:
        return Owed(0.0, "seller")
    if seller_total is not None and seller_total >= 0:
        return Owed(float(seller_total), "seller")
    if _pos(principal):
        arrears = (months_behind or 0) * (payment or 0)
        fees = FORECLOSURE_FEES if (behind or (months_behind or 0) > 0) else 0
        return Owed(float(principal) + arrears + fees, "estimate")
    if propstream_open is not None and propstream_open >= 0:
        return Owed(float(propstream_open), "propstream")
    return Owed(None, "none")


def clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


@dataclass(frozen=True)
class Market:
    factor: float          # multiply the value by this; 1.0 = no discount / no data
    condition_discount: float
    velocity_discount: float
    slowdown: float | None
    reasons: tuple[str, ...] = ()


def market_factor(*, pending: float | None = None, dom: float | None = None,
                  sold_30: float | None = None, sold_90: float | None = None,
                  sold_180: float | None = None) -> Market:
    """Faiz: market condition = pending rate + days on market; market velocity = last 30 days of
    sales against the 90-day and 6-month pace. Missing numbers cost nothing."""
    why = []
    dc = 0.0
    if pending is not None:
        d = clip01((PENDING_GOOD - pending) / (PENDING_GOOD - PENDING_BAD)) * PENDING_MAX
        dc += d
        if d: why.append(f"pending {pending:.0f}% -{d:.1%}")
    if dom is not None:
        d = clip01((dom - DOM_OK) / (DOM_BAD - DOM_OK)) * DOM_MAX
        dc += d
        if d: why.append(f"{dom:.0f} days on market -{d:.1%}")
    dv, slow = 0.0, None
    paces = [x for x in ((sold_90 / 3) if sold_90 else None, (sold_180 / 6) if sold_180 else None) if x]
    if sold_30 is not None and paces:
        expected = sum(paces) / len(paces)
        if expected >= MIN_MONTHLY_SALES:
            slow = 1 - sold_30 / expected
            dv = clip01((slow - SLOW_OK) / (SLOW_BAD - SLOW_OK)) * VEL_MAX
            if dv: why.append(f"sales {slow:.0%} below pace -{dv:.1%}")
    f = max(1 - MARKET_CAP, (1 - dc) * (1 - dv))
    return Market(round(f, 4), round(dc, 4), round(dv, 4), None if slow is None else round(slow, 3), tuple(why))


def costs_for(value: float) -> float:
    return min(COSTS, COSTS_CAP * value)


@dataclass(frozen=True)
class Verdict:
    band: str                       # pass | borderline | stop | unknown
    owed_share: float | None        # (owed + repairs) / value
    repairs: float
    max_owed_to_pass: float | None  # what they could owe and still pass
    offer_range: tuple[float, float] | None
    confidence: str
    reasons: list[str] = field(default_factory=list)
    market_factor: float = 1.0
    costs: float = 0.0

    def note(self) -> str:
        """One line for the specialist's pass-off note."""
        if self.band == "unknown":
            return "Deal check: not enough numbers (" + "; ".join(self.reasons) + ")"
        s = f"Deal check: {self.band.upper()} - owed + repairs + costs = {self.owed_share:.0%} of sell price"
        if self.offer_range:
            s += f"; offer range ${self.offer_range[0]:,.0f}-${self.offer_range[1]:,.0f}"
        return s + f" ({self.confidence} confidence; " + "; ".join(self.reasons) + ")"


def repair_allowance(value: float, condition: float | None = None, big_problems: bool = False) -> float:
    c = COND_DEFAULT if condition is None else max(1.0, min(10.0, float(condition)))
    share = COND_STEP * max(0.0, COND_FULL - c) + (BIG_PROBLEM if big_problems else 0.0)
    return value * share


def evaluate(value: Value | float | None, owed: Owed | float | None, *,
             condition: float | None = None, big_problems: bool = False,
             creative_ok: bool = False, pending: float | None = None, dom: float | None = None,
             sold_30: float | None = None, sold_90: float | None = None,
             sold_180: float | None = None) -> Verdict:
    v = value if isinstance(value, Value) else Value(_pos(value), "given", "medium")
    o = owed if isinstance(owed, Owed) else Owed(owed if owed is None else float(owed), "given")
    if not v.amount:
        return Verdict("unknown", None, 0.0, None, None, "low", ["no market value"])
    if o.amount is None:
        return Verdict("unknown", None, 0.0, None, None, "low", ["owed unknown"])
    rep = repair_allowance(v.amount, condition, big_problems)
    mk = market_factor(pending=pending, dom=dom, sold_30=sold_30, sold_90=sold_90, sold_180=sold_180)
    sell = v.amount * mk.factor
    cost = costs_for(v.amount)
    share = (o.amount + rep + cost) / sell
    band = "pass" if share <= PASS_SHARE else "borderline" if share <= STOP_SHARE else "stop"
    creative = band == "stop" and creative_ok
    if creative:
        band = "borderline"
    lo = sell * OFFER_LOW - rep
    hi = sell * OFFER_HIGH - rep
    lo = max(lo, o.amount)          # the seller has to be able to pay off what they owe
    offer = (math.ceil(lo / 1000) * 1000, round(hi, -3)) if hi >= lo else None   # never round below owed
    reasons = [f"value {v.source} ${v.amount:,.0f}", f"owed {o.source} ${o.amount:,.0f}"]
    if rep:
        reasons.append(f"repairs ${rep:,.0f}" + (" incl. big problem" if big_problems else ""))
    reasons.append(f"costs ${cost:,.0f}")
    if mk.factor < 1:
        reasons.append(f"market x{mk.factor:.2f} (" + ", ".join(mk.reasons) + ")")
    if creative:
        reasons.append("underwater: only works as subject-to / short sale")
    if condition is None:
        reasons.append(f"condition unknown, counted as {COND_DEFAULT}")
    conf = _conf(v.confidence, o.source, condition is not None)
    return Verdict(band, round(share, 3), round(rep, 2), round(sell * PASS_SHARE - rep - cost, 2), offer, conf,
                   reasons, mk.factor, round(cost, 2))


def _conf(value_conf: str, owed_src: str, cond_known: bool) -> str:
    pts = {"high": 2, "medium": 1, "low": 0}[value_conf] + (2 if owed_src == "seller" else 1 if owed_src in ("estimate", "given") else 0) + (1 if cond_known else 0)
    return "high" if pts >= 4 else "medium" if pts >= 2 else "low"


def _pos(x) -> float | None:
    try:
        return float(x) if x is not None and float(x) > 0 else None
    except (TypeError, ValueError):
        return None
