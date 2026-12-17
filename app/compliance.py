"""Compliance gate for outbound contact (TCPA-shaped, not legal advice).

Before any call/SMS/VM the CRM checks:
  * Calling window: 8am-9pm in the RECIPIENT's local time, derived from the phone
    area code (preferred) or the property state (fallback).
  * Suppression: the internal DNC/opt-out list (crm.suppression) — fed by the 'DNC'
    disposition and inbound STOP handling. (National DNC scrubbing requires a
    registered SAN/provider and is stubbed behind this same interface.)

Returns a `callable` verdict + human reasons, surfaced on each lead and enforced
on the call/SMS endpoints.
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import asyncpg

from app.config import get_settings

# Opt-out keywords. Unambiguous ones opt out wherever they appear ("please stop",
# "stop texting me", "STOP."); ambiguous everyday words (end, cancel, quit, remove)
# only when they are the WHOLE message — "end of the month" is not an opt-out.
# FCC 2024 revocation rule: any reasonable means revokes consent, so a few common
# phrases count too. A false positive only costs a suppression (legally safe).
STOP_WORDS = {"stop", "stopall", "unsubscribe", "optout", "revoke"}
STOP_WHOLE_WORDS = {"cancel", "end", "quit", "remove", "opt out", "stop all"}
STOP_PHRASES = (
    "opt out", "remove me", "take me off", "do not call", "do not text", "don't call",
    "dont call", "don't text", "dont text", "stop calling", "stop texting", "lose my number",
)
START_WORDS = {"start", "unstop"}  # Twilio's carrier-level re-opt-in keywords
HELP_WORDS = {"help", "info"}


def _sms_tokens(body: str) -> set[str]:
    return {t.strip(".,!?:;()'\"").lower() for t in re.split(r"\s+", body or "") if t}


def _sms_whole(body: str) -> str:
    return re.sub(r"[^a-z' ]", "", (body or "").lower()).strip()


def is_opt_out(body: str) -> bool:
    whole = _sms_whole(body)
    return bool(
        STOP_WORDS & _sms_tokens(body)
        or whole in STOP_WHOLE_WORDS
        or any(p in whole for p in STOP_PHRASES)
    )


def is_opt_in(body: str) -> bool:
    return _sms_whole(body) in START_WORDS


def is_help(body: str) -> bool:
    return _sms_whole(body) in HELP_WORDS

# Full state-name / abbreviation -> IANA timezone (dominant tz for multi-tz states).
STATE_TZ = {
    "alabama": "America/Chicago", "al": "America/Chicago",
    "alaska": "America/Anchorage", "ak": "America/Anchorage",
    "arizona": "America/Phoenix", "az": "America/Phoenix",
    "arkansas": "America/Chicago", "ar": "America/Chicago",
    "california": "America/Los_Angeles", "ca": "America/Los_Angeles",
    "colorado": "America/Denver", "co": "America/Denver",
    "connecticut": "America/New_York", "ct": "America/New_York",
    "delaware": "America/New_York", "de": "America/New_York",
    "florida": "America/New_York", "fl": "America/New_York",
    "georgia": "America/New_York", "ga": "America/New_York",
    "hawaii": "Pacific/Honolulu", "hi": "Pacific/Honolulu",
    "idaho": "America/Denver", "id": "America/Denver",
    "illinois": "America/Chicago", "il": "America/Chicago",
    "indiana": "America/New_York", "in": "America/New_York",
    "iowa": "America/Chicago", "ia": "America/Chicago",
    "kansas": "America/Chicago", "ks": "America/Chicago",
    "kentucky": "America/New_York", "ky": "America/New_York",
    "louisiana": "America/Chicago", "la": "America/Chicago",
    "maine": "America/New_York", "me": "America/New_York",
    "maryland": "America/New_York", "md": "America/New_York",
    "massachusetts": "America/New_York", "ma": "America/New_York",
    "michigan": "America/New_York", "mi": "America/New_York",
    "minnesota": "America/Chicago", "mn": "America/Chicago",
    "mississippi": "America/Chicago", "ms": "America/Chicago",
    "missouri": "America/Chicago", "mo": "America/Chicago",
    "montana": "America/Denver", "mt": "America/Denver",
    "nebraska": "America/Chicago", "ne": "America/Chicago",
    "nevada": "America/Los_Angeles", "nv": "America/Los_Angeles",
    "new hampshire": "America/New_York", "nh": "America/New_York",
    "new jersey": "America/New_York", "nj": "America/New_York",
    "new mexico": "America/Denver", "nm": "America/Denver",
    "new york": "America/New_York", "ny": "America/New_York",
    "north carolina": "America/New_York", "nc": "America/New_York",
    "north dakota": "America/Chicago", "nd": "America/Chicago",
    "ohio": "America/New_York", "oh": "America/New_York",
    "oklahoma": "America/Chicago", "ok": "America/Chicago",
    "oregon": "America/Los_Angeles", "or": "America/Los_Angeles",
    "pennsylvania": "America/New_York", "pa": "America/New_York",
    "rhode island": "America/New_York", "ri": "America/New_York",
    "south carolina": "America/New_York", "sc": "America/New_York",
    "south dakota": "America/Chicago", "sd": "America/Chicago",
    "tennessee": "America/Chicago", "tn": "America/Chicago",
    "texas": "America/Chicago", "tx": "America/Chicago",
    "utah": "America/Denver", "ut": "America/Denver",
    "vermont": "America/New_York", "vt": "America/New_York",
    "virginia": "America/New_York", "va": "America/New_York",
    "washington": "America/Los_Angeles", "wa": "America/Los_Angeles",
    "west virginia": "America/New_York", "wv": "America/New_York",
    "wisconsin": "America/Chicago", "wi": "America/Chicago",
    "wyoming": "America/Denver", "wy": "America/Denver",
    "district of columbia": "America/New_York", "dc": "America/New_York",
}

# Common area codes -> tz for precision (the recipient's number beats property state).
# Grouped by tz; unknown codes fall back to the property state.
_AC_GROUPS = {
    "America/New_York": "201 202 203 207 212 215 216 234 240 267 301 302 304 305 321 330 339 347 351 386 401 404 407 410 412 413 419 434 440 443 470 475 478 484 508 513 516 518 540 551 561 567 570 571 585 607 609 610 614 617 631 646 678 681 689 703 704 716 717 718 724 727 740 754 757 770 772 774 781 786 803 804 813 814 828 843 845 848 856 857 860 862 863 864 878 904 908 914 917 919 929 937 941 947 954 959 980 984",
    "America/Chicago": "205 210 214 217 218 219 224 225 251 254 256 262 270 281 309 312 314 316 318 319 320 331 334 337 361 380 405 409 414 417 430 432 436 469 479 501 502 504 507 512 515 531 539 563 573 580 601 608 612 615 618 620 630 636 641 651 660 662 682 708 712 713 715 730 731 737 763 769 773 779 785 815 816 817 830 832 847 870 901 903 913 918 920 936 940 952 956 972 979",
    "America/Denver": "303 307 385 406 435 505 575 719 720 801 970",
    "America/Phoenix": "480 520 602 623 928",
    "America/Los_Angeles": "206 209 213 253 279 310 323 341 360 408 415 424 425 442 458 503 510 530 541 559 562 619 626 650 657 661 669 707 714 747 760 775 805 818 820 831 858 909 916 925 949 951 971",
    "America/Anchorage": "907",
    "Pacific/Honolulu": "808",
}
AREA_CODE_TZ = {ac: tz for tz, acs in _AC_GROUPS.items() for ac in acs.split()}

_ET, _CT, _MT, _PT = "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"

# Area codes that straddle a time-zone line: the call must be in-window in EVERY
# zone the code covers (the FL panhandle's 850 is half Central, etc.).
MULTI_TZ_AREA_CODES: dict[str, list[str]] = {
    "850": [_ET, _CT], "448": [_ET, _CT],                    # Florida panhandle
    "270": [_CT, _ET], "364": [_CT, _ET],                    # western Kentucky
    "423": [_ET, _CT], "931": [_CT, _ET],                    # Tennessee
    "219": [_CT, _ET], "812": [_ET, _CT], "930": [_ET, _CT], "574": [_ET, _CT],  # Indiana
    "906": [_ET, _CT],                                       # Michigan UP
    "915": [_MT], "432": [_CT, _MT],                         # west Texas
    "308": [_CT, _MT], "605": [_CT, _MT], "701": [_CT, _MT],  # Plains
    "620": [_CT, _MT], "785": [_CT, _MT],                    # Kansas
    "208": [_MT, _PT], "986": [_MT, _PT], "541": [_PT, _MT], "458": [_PT, _MT],  # ID / OR
}

# States whose territory spans two zones (property-state fallback checks all).
MULTI_TZ_STATES: dict[str, list[str]] = {
    "fl": [_ET, _CT], "ky": [_ET, _CT], "tn": [_CT, _ET], "in": [_ET, _CT], "mi": [_ET, _CT],
    "tx": [_CT, _MT], "ks": [_CT, _MT], "ne": [_CT, _MT], "nd": [_CT, _MT], "sd": [_CT, _MT],
    "id": [_MT, _PT], "or": [_PT, _MT], "ak": ["America/Anchorage", "America/Adak"],
}
_STATE_ABBR = {name: abbr for name, abbr in (
    (k, v) for k, v in zip(list(STATE_TZ)[0::2], list(STATE_TZ)[1::2])
)}

# Nothing known about the recipient: only call when the WHOLE contiguous US is
# in-window (effectively 11am–9pm ET) — never guess Eastern and ring Pacific at 5am.
UNKNOWN_TZS = [_ET, _PT]

WINDOW_START, WINDOW_END = 8, 21  # federal TCPA default: 8am–9pm local

# State mini-TCPAs that are stricter than federal (not legal advice — counsel to
# confirm). Value = (start hour, end hour, max call attempts per 24h or None).
#   FL Telephone Solicitation Act (Fla. Stat. 501.059, 2021 amendments): 8am–8pm,
#     ≤3 calls / 24h; a Florida area code is presumed a Florida resident.
#   OK Telephone Solicitation Act (2022) and MD Stop the Spam Calls Act (2023)
#     mirror it.
STATE_RULES: dict[str, tuple[int, int, int | None]] = {
    "fl": (8, 20, 3),
    "ok": (8, 20, 3),
    "md": (8, 20, 3),
}
# Area codes that create the residency presumption for the rule states above.
RULE_AREA_CODES: dict[str, str] = {
    **{ac: "fl" for ac in "239 305 321 324 352 386 407 448 561 645 656 689 727 728 754 772 786 813 850 863 904 941 954".split()},
    **{ac: "ok" for ac in "405 539 572 580 918".split()},
    **{ac: "md" for ac in "227 240 301 410 443 667".split()},
}


def last10(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


def _state_key(state: str | None) -> str | None:
    """'Florida' / 'FL' / ' fl ' -> 'fl' (None when unknown)."""
    k = (state or "").strip().lower()
    if not k:
        return None
    if len(k) == 2:
        return k if k in STATE_TZ else None
    return _STATE_ABBR.get(k)


def tz_for(phone: str | None, state: str | None) -> str:
    """The recipient's primary zone (display only — the gate checks tzs_for())."""
    return tzs_for(phone, state)[0]


def tzs_for(phone: str | None, state: str | None) -> list[str]:
    """Every zone the recipient could be in. A call is in-window only if it is
    in-window in ALL of them. Phone area code and property state both count
    (either can be where the person actually is); unknown → UNKNOWN_TZS."""
    zones: list[str] = []
    d = last10(phone)
    if len(d) == 10:
        ac = d[:3]
        zones += MULTI_TZ_AREA_CODES.get(ac) or ([AREA_CODE_TZ[ac]] if ac in AREA_CODE_TZ else [])
    sk = _state_key(state)
    if sk:
        zones += MULTI_TZ_STATES.get(sk) or [STATE_TZ[sk]]
    if not zones:
        return list(UNKNOWN_TZS)
    return list(dict.fromkeys(zones))  # dedup, keep order


def rule_states(phone: str | None, state: str | None) -> list[str]:
    """Stricter-than-federal states that govern this recipient (area-code
    residency presumption + property state)."""
    out = []
    d = last10(phone)
    if len(d) == 10 and d[:3] in RULE_AREA_CODES:
        out.append(RULE_AREA_CODES[d[:3]])
    sk = _state_key(state)
    if sk in STATE_RULES:
        out.append(sk)
    return list(dict.fromkeys(out))


def rules_for(phone: str | None, state: str | None) -> tuple[int, int, int | None]:
    """Effective (start, end, max-attempts-per-24h) — the strictest that applies."""
    start, end, cap = WINDOW_START, WINDOW_END, None
    for st in rule_states(phone, state):
        s0, e0, c0 = STATE_RULES[st]
        start, end = max(start, s0), min(end, e0)
        if c0 is not None:
            cap = c0 if cap is None else min(cap, c0)
    return start, end, cap


def evaluate(
    phones: list[str],
    state: str | None,
    suppressed: set[str],
    recent_attempts: int | None = None,
    now: datetime | None = None,
) -> dict:
    """Sync verdict given a preloaded suppression set (for batch use on the agenda).
    `recent_attempts` = outbound attempts to this number in the last 24h (pass it
    to enforce the state per-day caps; None skips that check)."""
    norm = [last10(p) for p in phones if p and len(last10(p)) == 10]
    is_supp = any(p in suppressed for p in norm)

    first = phones[0] if phones else None
    zones = tzs_for(first, state)
    start, end, cap = rules_for(first, state)
    now_utc = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo("UTC"))
    locals_ = [now_utc.astimezone(ZoneInfo(z)) for z in zones]
    within = all(start <= t.hour < end for t in locals_)
    local = locals_[0]

    over_cap = cap is not None and recent_attempts is not None and recent_attempts >= cap
    strict = rule_states(first, state)

    reasons = []
    if is_supp:
        reasons.append("On DNC / suppression list")
    if not within:
        def hr(h: int) -> str:
            return f"{h % 12 or 12}{'am' if h < 12 else 'pm'}"
        where = ", ".join(f"{t.strftime('%-I:%M %p')} {t.tzname()}" for t in locals_)
        rule = f" ({'/'.join(x.upper() for x in strict)} rule)" if strict else ""
        reasons.append(f"Outside {hr(start)}–{hr(end)} local{rule} — now {where}")
    if over_cap:
        reasons.append(
            f"Already {recent_attempts} call attempts in 24h ({'/'.join(x.upper() for x in strict)} limit is {cap})"
        )
    return {
        "callable": within and not is_supp and not over_cap,
        "within_window": within,
        "suppressed": is_supp,
        "over_daily_cap": over_cap,
        "local_time": local.strftime("%-I:%M %p"),
        "tz": zones[0],
        "tzs": zones,
        "window": [start, end],
        "daily_cap": cap,
        "reasons": reasons,
    }


# Lead-leg directions (the legs that actually ring a person) — agent browser legs
# also carry to_phone but are not separate attempts.
ATTEMPT_DIRECTIONS = ("outbound-conf", "outbound-pd")


async def recent_attempts(conn: asyncpg.Connection, phone: str) -> int:
    """Outbound attempts to `phone` in the trailing 24h (state per-day caps)."""
    d = last10(phone)
    if len(d) != 10:
        return 0
    return int(await conn.fetchval(
        """
        SELECT count(*) FROM crm.call_logs
         WHERE to_phone = ANY($1::text[])
           AND direction = ANY($2::text[])
           AND created_at > now() - interval '24 hours'
        """,
        ["+1" + d, "1" + d, d], list(ATTEMPT_DIRECTIONS),
    ) or 0)


async def gate(conn: asyncpg.Connection, phone: str, state: str | None) -> dict:
    """The full per-dial verdict: DNC + calling window (all zones, state rules) +
    state per-day attempt caps. Callers must treat an exception as BLOCKED."""
    supp = {last10(phone)} if await is_suppressed(conn, [phone]) else set()
    attempts = await recent_attempts(conn, phone) if rules_for(phone, state)[2] is not None else None
    return evaluate([phone], state, supp, recent_attempts=attempts)


def _digit_forms(phone: str | None) -> set[str]:
    """All digit-string spellings of one number: US 10-digit and 1-prefixed forms
    are equivalent; everything else (international) must match EXACTLY. Last-10
    matching would make +92 313 6220977 unlock +1 313 6220977 — a real stranger
    (this actually happened 2026-07-03; a Detroit number got a 14s test call)."""
    d = re.sub(r"\D", "", phone or "")
    if not d:
        return set()
    forms = {d}
    if len(d) == 10:
        forms.add("1" + d)
    elif len(d) == 11 and d.startswith("1"):
        forms.add(d[1:])
    return forms


def test_allowlist() -> set[str] | None:
    """The TEST-MODE number allowlist (full digit forms), or None if not set.
    When set, every outbound dial/SMS to a number NOT listed is hard-blocked
    (CRM_DIAL_TEST_NUMBERS) — shared by every dial/SMS path."""
    raw = get_settings().crm_dial_test_numbers
    if not raw or not raw.strip():
        return None
    allow: set[str] = set()
    for n in raw.split(","):
        allow |= _digit_forms(n)
    return allow


def test_blocked(phone: str) -> bool:
    allow = test_allowlist()
    if allow is None:
        return False
    forms = _digit_forms(phone)
    return not (forms and forms & allow)


async def suppressed_set(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT phone FROM crm.suppression")
    return {r["phone"] for r in rows}


async def is_suppressed(conn: asyncpg.Connection, phones: list[str]) -> bool:
    norm = [last10(p) for p in phones if p and len(last10(p)) == 10]
    if not norm:
        return False
    n = await conn.fetchval(
        "SELECT count(*) FROM crm.suppression WHERE phone = ANY($1::text[])", norm
    )
    return bool(n)


async def add_suppression(conn: asyncpg.Connection, phone: str, reason: str, added_by: str | None) -> None:
    p = last10(phone)
    if len(p) != 10:
        return
    await conn.execute(
        "INSERT INTO crm.suppression(phone, reason, added_by) VALUES($1,$2,$3) "
        "ON CONFLICT (phone) DO UPDATE SET reason=EXCLUDED.reason",
        p, reason, added_by,
    )


async def remove_inbound_stop(conn: asyncpg.Connection, phone: str) -> bool:
    """START/UNSTOP re-opt-in: lift ONLY a suppression that an inbound STOP text
    created — an agent-marked DNC (a spoken "don't call me") must survive a text."""
    p = last10(phone)
    if len(p) != 10:
        return False
    res = await conn.execute(
        "DELETE FROM crm.suppression WHERE phone=$1 AND reason LIKE 'Inbound STOP%'", p
    )
    return res.endswith(" 1")
