"""Numbers written the way they are said, just before text goes to the voice.

The voice model has to guess how "$187,400", "02/12" or "10%" are spoken, and a wrong guess lands on
the line where it matters most: reading the seller's own figures back. Only unambiguous forms are
rewritten (money, percentages, numeric dates, a month followed by a day, ordinals, comma-grouped
numbers, square feet). Bare numbers such as "988", a street number or a phone number are left to
the voice: how those are said depends on what they are.

The reply kept in the call history is not changed, only the copy that is voiced.
"""
from __future__ import annotations

import re

ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
       "twelve": "twelfth"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
_MONTH_RX = "|".join(MONTHS) + "|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_SHORT = {m[:3].lower(): m for m in MONTHS}


def cardinal(n: int) -> str:
    if n < 0:
        return "minus " + cardinal(-n)
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("-" + ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return ONES[n // 100] + " hundred" + (" " + cardinal(n % 100) if n % 100 else "")
    for size, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= size:
            return cardinal(n // size) + " " + name + (" " + cardinal(n % size) if n % size else "")
    return str(n)


def ordinal(n: int) -> str:
    w = cardinal(n)
    head, sep, last = w.rpartition("-")
    if not sep:
        head, sep, last = w.rpartition(" ")
    if last in ORD:
        last = ORD[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return head + sep + last


def year(n: int) -> str:
    if 2000 <= n <= 2009:
        return "two thousand" + (" " + ONES[n % 100] if n % 100 else "")
    if 1100 <= n <= 2099:
        return cardinal(n // 100) + " " + ("hundred" if n % 100 == 0 else ("oh " + ONES[n % 100]) if n % 100 < 10
                                           else cardinal(n % 100))
    return cardinal(n)


def _decimal(digits: str) -> str:
    return " ".join(ONES[int(c)] for c in digits)


def _money(m: re.Match) -> str:
    whole, frac, unit = m.group(1).replace(",", ""), m.group(2), (m.group(3) or "").lower()
    if unit in ("k", "thousand") and not frac:
        return cardinal(int(whole) * 1000) + " dollars"
    if unit in ("k", "thousand"):
        return cardinal(round(float(whole + "." + frac) * 1000)) + " dollars"
    if unit in ("m", "mil", "million", "b", "billion"):
        name = "billion" if unit.startswith("b") else "million"
        return cardinal(int(whole)) + (" point " + _decimal(frac) if frac else "") + " " + name + " dollars"
    n = int(whole)
    c = int(frac.ljust(2, "0")[:2]) if frac else 0
    cents = cardinal(c) + (" cent" if c == 1 else " cents")
    if n == 0 and c:
        return cents
    return cardinal(n) + (" dollar" if n == 1 else " dollars") + (" and " + cents if c else "")


def _date(mo: int, day: int, yr: str | None) -> str | None:
    if not (1 <= mo <= 12 and 1 <= day <= 31):
        return None
    out = MONTHS[mo - 1] + " " + ordinal(day)
    if yr:
        y = int(yr)
        out += ", " + year(y + 2000 if y < 100 else y)
    return out


_DATE_LEAD = {"on", "for", "by", "until", "till", "before", "after", "since", "is", "was", "date", "dated", "from", "to"}


def _slash_date(m: re.Match) -> str:
    lead, mo, day, yr = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
    # "1/2 acre" and "3/4 done" are fractions: without a year, a date needs a date word in front of it
    if not yr and ((lead or "").strip().lower() not in _DATE_LEAD or (mo, day) in ((1, 2), (1, 3), (1, 4), (2, 3), (3, 4))):
        return m.group(0)
    d = _date(mo, day, yr)
    return (lead or "") + d if d else m.group(0)


def _iso_date(m: re.Match) -> str:
    return _date(int(m.group(2)), int(m.group(3)), m.group(1)) or m.group(0)


def _month_day(m: re.Match) -> str:
    name = _SHORT.get(m.group(1)[:3].lower(), m.group(1))
    day = int(m.group(2))
    if not 1 <= day <= 31:
        return m.group(0)
    return name + " " + ordinal(day) + (", " + year(int(m.group(3))) if m.group(3) else "")


_RULES = [
    (re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?:\s?(k|thousand|million|mil|billion|m|b)\b)?", re.I), _money),
    (re.compile(r"(?<![\d.,])(\d{1,3})(?:\.(\d{1,2}))?\s?%"),
     lambda m: cardinal(int(m.group(1))) + (" point " + _decimal(m.group(2)) if m.group(2) else "") + " percent"),
    (re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b"), _iso_date),
    (re.compile(r"(\b[A-Za-z]+ )?(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?![\d/])"), _slash_date),
    (re.compile(r"\b(%s)\.? (\d{1,2})(?:st|nd|rd|th)?(?:, ((?:19|20)\d\d))?(?![\d:,.]\d|\d)" % _MONTH_RX), _month_day),
    (re.compile(r"(?<![\d.,$])\b(\d{1,2})(?:st|nd|rd|th)\b", re.I), lambda m: ordinal(int(m.group(1)))),
    (re.compile(r"(?<![\d.,$])\b(\d{1,3}(?:,\d{3})+)\b(?![.,]?\d)"), lambda m: cardinal(int(m.group(1).replace(",", "")))),
    (re.compile(r"\bsq\.?\s?ft\b\.?|\bsqft\b", re.I), lambda m: "square feet"),
]


def speakable(text: str) -> str:
    """`text` with money, percentages, dates and grouped numbers written as words. Audio tags
    ([warm]) and everything else pass through untouched."""
    if not text or not any(c.isdigit() for c in text) and "sq" not in text.lower():
        return text
    for rx, fn in _RULES:
        text = rx.sub(fn, text)
    return text
