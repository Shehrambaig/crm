"""Tone easing: a strong tone never snaps back to normal.

Sam (the model) tags the reply where the mood changes. Each reply is voiced on its own, so
without help the next reply would be back at neutral: three warm words, then business. This
ladder decides the tag that is actually voiced, reply by reply:

    bad news    [concerned]/[empathetic]  ->  same tone once more  ->  [calm]  ->  normal
    good news   [cheerful]/[relieved]     ->  [warm]                           ->  normal

Pushback or a grave topic ([matter-of-fact], [neutral], [serious]) ends the easing at once:
a soft voice on a challenge is worse than a quick change.
"""
from __future__ import annotations

import re

SAD = {"concerned", "empathetic"}
HAPPY = {"cheerful", "relieved"}
PLAIN = {"matter-of-fact", "neutral", "serious"}
BRIDGE = {"sad": "calm", "happy": "warm"}
LEAD_TAG_RX = re.compile(r"^\s*\[([^\]\n]{1,40})\]\s*")


def split_lead_tag(text: str) -> tuple[str | None, str]:
    """('concerned', 'Oh, I'm sorry…') from '[concerned] Oh, I'm sorry…'."""
    m = LEAD_TAG_RX.match(text)
    return (m.group(1).strip().lower(), text[m.end():]) if m else (None, text)


class ToneLadder:
    def __init__(self) -> None:
        self.family: str | None = None
        self.tone: str | None = None
        self.left = 0            # eased replies still to come

    def _reset(self) -> None:
        self.family, self.tone, self.left = None, None, 0

    def next(self, tag: str | None) -> str | None:
        """`tag` is what Sam chose for this reply (None = none). Returns the tag to voice."""
        t = (tag or "").strip().lower() or None
        if t in SAD or t in HAPPY:                 # the mood changes here (or is renewed)
            self.family = "sad" if t in SAD else "happy"
            self.tone, self.left = t, (2 if t in SAD else 1)
            return t
        if not self.left:
            return t
        if t in PLAIN:                             # the seller moved on, sharply
            self._reset()
            return t
        self.left -= 1
        if self.family == "sad" and self.left == 1:
            return self.tone                       # hold the sympathy one more reply
        out = BRIDGE[self.family or "sad"]
        if self.left == 0:
            self._reset()
        return out
