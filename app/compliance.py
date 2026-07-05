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

# Opt-out keywords, matched as standalone tokens ANYWHERE in an inbound message so
# "please stop", "stop texting me", "STOP." all opt out. Permissive by design: a
# false positive only costs a suppression, which is always legally safe.
STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit", "optout", "remove"}
HELP_WORDS = {"help", "info"}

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
    "America/New_York": "201 202 203 207 212 215 216 234 240 267 301 302 304 305 321 330 339 347 351 386 401 404 407 410 412 413 419 434 440 443 470 475 478 484 508 513 516 518 540 551 561 567 570 571 585 607 609 610 614 617 631 646 678 681 689 703 704 716 717 718 724 727 740 754 757 770 772 774 781 786 803 804 813 814 828 843 845 848 856 857 860 862 863 864 878 901 904 908 914 917 919 929 937 941 947 954 959 970 980 984",
    "America/Chicago": "205 210 214 217 218 219 224 225 251 254 256 262 270 281 309 312 314 316 318 319 320 331 334 337 361 380 405 409 414 417 430 432 436 469 479 501 502 504 507 512 515 531 539 563 573 580 601 608 612 615 618 620 630 636 641 651 660 662 678 682 708 712 713 715 730 731 737 763 769 773 779 785 815 816 817 830 832 847 870 901 903 913 918 920 936 940 952 956 972 979",
    "America/Denver": "303 307 385 406 435 505 575 719 720 801 970",
    "America/Phoenix": "480 520 602 623 928",
    "America/Los_Angeles": "206 209 213 253 279 310 323 341 360 408 415 424 425 442 458 503 510 530 541 559 562 619 626 650 657 661 669 707 714 747 760 775 805 818 820 831 858 909 916 925 949 951 971",
    "America/Anchorage": "907",
    "Pacific/Honolulu": "808",
}
AREA_CODE_TZ = {ac: tz for tz, acs in _AC_GROUPS.items() for ac in acs.split()}

WINDOW_START, WINDOW_END = 8, 21  # 8am–9pm local


def last10(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


def tz_for(phone: str | None, state: str | None) -> str:
    d = last10(phone)
    if len(d) == 10:
        tz = AREA_CODE_TZ.get(d[:3])
        if tz:
            return tz
    if state:
        tz = STATE_TZ.get(state.strip().lower())
        if tz:
            return tz
    return "America/New_York"


def evaluate(phones: list[str], state: str | None, suppressed: set[str]) -> dict:
    """Sync verdict given a preloaded suppression set (for batch use on the agenda)."""
    norm = [last10(p) for p in phones if p and len(last10(p)) == 10]
    is_supp = any(p in suppressed for p in norm)

    tz = tz_for(phones[0] if phones else None, state)
    local = datetime.now(ZoneInfo(tz))
    within = WINDOW_START <= local.hour < WINDOW_END

    reasons = []
    if is_supp:
        reasons.append("On DNC / suppression list")
    if not within:
        reasons.append(f"Outside 8am–9pm local ({local.strftime('%-I:%M %p')} {local.tzname()})")
    return {
        "callable": within and not is_supp,
        "within_window": within,
        "suppressed": is_supp,
        "local_time": local.strftime("%-I:%M %p"),
        "tz": tz,
        "reasons": reasons,
    }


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
