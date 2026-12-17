"""Tone easing: a strong tone never snaps in or back.

What the voice engine does (ElevenLabs, confirmed 2026-12-17): an audio tag is local. It colours
about 4-5 words, then the voice drifts back to its normal delivery. So a tone is SUSTAINED by
repeating the tag on every sentence, and it FADES by tagging only the first sentence of a reply
and letting the rest decay.

Sam (the model) tags the reply where the mood changes. This ladder then plans the tone of that
reply and the next ones as (tag, every_sentence):

    bad news   [concerned]/[empathetic]/[sympathetic]  every sentence
               -> [gentle] every sentence  ->  [calm] first sentence only  ->  normal
    grave      [serious]                               every sentence
               -> [calm] first sentence only                                ->  normal
    good news  [cheerful]/[relieved]                   every sentence
               -> [warm] first sentence only                                ->  normal

Pushback ([matter-of-fact], [neutral]) ends the easing at once: a soft voice on a challenge is
worse than a quick change.
"""
from __future__ import annotations

import re

SAD = {"concerned", "empathetic", "sympathetic"}
GRAVE = {"serious"}
HAPPY = {"cheerful", "relieved"}
PLAIN = {"matter-of-fact", "neutral"}
# after the reply where the mood changed: the eased replies, in order, as (tag, every_sentence)
STEPS = {"sad": [("gentle", True), ("calm", False)], "grave": [("calm", False)], "happy": [("warm", False)]}
LEAD_TAG_RX = re.compile(r"^\s*\[([^\]\n]{1,40})\]\s*")
SENT_RX = re.compile(r"(?<=[.?!…])\s+(?=\S)")
KEEP_INLINE = {"short pause", "pause"}


def split_lead_tag(text: str) -> tuple[str | None, str]:
    """('concerned', 'Oh, I'm sorry…') from '[concerned] Oh, I'm sorry…'."""
    m = LEAD_TAG_RX.match(text)
    return (m.group(1).strip().lower(), text[m.end():]) if m else (None, text)


def tag_sentences(text: str, tag: str) -> str:
    """Put `tag` in front of every sentence of `text` (the engine forgets it after a few words)."""
    parts = SENT_RX.split(text)
    lead = text[: len(text) - len(text.lstrip())]
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        t, rest = split_lead_tag(p)
        out.append(p if t in KEEP_INLINE else f"[{tag}] {rest}")
    return lead + " ".join(out) + (" " if text.endswith((" ", "\n")) else "")


class ToneLadder:
    def __init__(self) -> None:
        self.steps: list[tuple[str, bool]] = []     # eased replies still to come

    def next(self, tag: str | None) -> tuple[str | None, bool]:
        """`tag` is what Sam chose for this reply (None = none).
        Returns (tag to voice, repeat it on every sentence?)."""
        t = (tag or "").strip().lower() or None
        fam = "sad" if t in SAD else "grave" if t in GRAVE else "happy" if t in HAPPY else None
        if fam:                                     # the mood changes here (or is renewed)
            self.steps = list(STEPS[fam])
            return t, True
        if not self.steps:
            return t, False
        if t in PLAIN:                              # the seller moved on, sharply
            self.steps = []
            return t, False
        return self.steps.pop(0)
