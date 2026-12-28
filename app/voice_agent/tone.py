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


# --- Descriptive style (picked by ear on 2026-12-22, see docs/ai-voice-research/voice-audition-elevenlabs/
# round-3/WINNING-RECIPE.md). A tag is a local nudge: strongest on the next few words, then the voice
# drifts back to normal, and a question pulls it bright. So the reply where the mood lands opens with a
# short descriptive phrase and gets a second, "still ..." phrase in front of its question (or of any
# sentence that starts 12+ words after the last tag). The whole reply stays in the mood; the replies after
# the seller answers step back down.
PHRASES = {"sad": ("speaking gently", "still gentle"),          # "gently and sadly" was flagged by ear (tone-flag-set clip 07)
           "grave": ("speaking calmly and seriously", "still calm and steady"),
           "happy": ("sounding glad and upbeat", "still warm and bright")}
PHRASE_STEPS = {"sad": [("speaking gently", None), ("calm", None)],
                "grave": [("calm", None)], "happy": [("warm", None)]}
HOLD_AFTER_WORDS = 12
_TAG_ANY_RX = re.compile(r"\[[^\]\n]{1,40}\]")


def _wc(text: str) -> int:
    return len(_TAG_ANY_RX.sub(" ", text).split())


class ReplyTone:
    """One reply's tone plan: `open` in front of the reply, `hold` in front of its question."""

    def __init__(self, open_: str | None, hold: str | None, strip_inline: bool = False) -> None:
        self.open, self.hold = open_, hold
        self.strip_inline = strip_inline   # Jake: one tone per reply, planned here; a tag he writes mid-reply is never sent
        self.since = 0            # words voiced since the last tag
        self.at_start = True      # the next text begins a sentence

    def voice(self, chunk: str, first: bool) -> str:
        lead = chunk[: len(chunk) - len(chunk.lstrip())]
        out = []
        for i, p in enumerate(x.strip() for x in SENT_RX.split(chunk)):
            if not p:
                continue
            t, rest = split_lead_tag(p)
            if self.strip_inline:
                # Call 46: "[neutral] …a couple quick numbers. [concerned] Do you know what date the sale is set for?"
                # The second tag went to the voice as written, though "concerned" is switched off in JAKE_TONES.
                keep = KEEP_INLINE | (JAKE_INLINE if not (first and i == 0) else set())
                p = _TAG_ANY_RX.sub(lambda m: m.group(0) if m.group(0)[1:-1].strip().lower() in keep else "", p)
                p = re.sub(r"\s{2,}", " ", p).strip()
                t, rest = None, p
                if not p:
                    continue
            starts = self.at_start or i > 0
            if first and i == 0 and self.open:
                p, self.since = f"[{self.open}] {p}", 0
            elif t and t not in KEEP_INLINE:
                self.since = 0                                  # Sam tagged this sentence himself
            elif self.hold and starts and ("?" in p or self.since >= HOLD_AFTER_WORDS):
                p = f"[{t}] [{self.hold}] {rest}" if t else f"[{self.hold}] {p}"
                self.since = 0
            self.since += _wc(p)
            self.at_start = p.rstrip().endswith((".", "?", "!", "…"))
            out.append(p)
        return lead + " ".join(out) + (" " if chunk.endswith((" ", "\n")) else "")


# --- Jake (script v13): nine tones, one per reply, written by the script. Each becomes the descriptive
# phrase the voice engine acts on, with a "still ..." phrase held in front of the reply's question.
# Casual and neutral are the plain voice. Jake is never cheerful, so there is no "happy" family.
# 2026-12-29 (call 46; OpenAI and Gemini, review 8, agree): a tag is heard against the untagged lines around
# it, so tagging routine lines makes THEM stand out. Voiced: a heavy moment (empathetic, serious), pushback
# (direct), and warm, which eases out over the next reply. Calm, curious, casual and neutral are the plain
# voice; so is concerned at the start of a reply (mid-reply it is kept, see JAKE_INLINE).
# After a soft or serious reply the next one is eased (one step), whatever its own tone, unless it is
# [direct]: pushback is answered straight.
JAKE_TONES = {
    "casual": (None, None),
    "neutral": (None, None),
    "warm": ("warm and friendly", None),   # the reply after it opens "[warm]" (JAKE_WARM_EASE): call 46, warm then plain was heard as a drop
    "curious": (None, None),            # call 29: "a little slower" on a short question came out halting
    "direct": ("matter-of-fact", None),
    "calm": (None, None),               # call 46: the whole ending is "Calm", so ten routine lines in a row carried a tag and stood out
    "concerned": (None, None),          # call 29: slow and soft on a plain question ("what date is the sale?") sounded creepy
    "empathetic": ("speaking gently", "still gentle"),   # only for a reply to bad news the seller just shared
    "serious": ("seriously", "still calm"),
}
JAKE_HEAVY = {"empathetic", "serious"}   # no pace or loudness words anywhere: they change how a short line is spoken
JAKE_EASE = ("speaking gently", None)
JAKE_WARM_EASE = ("warm", None)          # picked by ear 2026-12-29 (tone-shift-test: opener-2, ending-2)
# Picked by ear 2026-12-29 (tone-shift-test: sale-date-1): "…They don't need to be exact. [concerned] Do you know what
# date the sale is set for?" The one tone Jake may place mid-reply; every other mid-reply tag is dropped.
JAKE_INLINE = {"concerned"}


class ToneLadder:
    def __init__(self, jake: bool = False) -> None:
        self.steps: list[tuple[str, bool]] = []     # eased replies still to come
        self.jake = jake

    def plan(self, tag: str | None) -> tuple[str | None, str | None]:
        """Descriptive style. `tag` is what Sam chose for this reply. Returns (opening tag, hold tag)."""
        t = (tag or "").strip().lower() or None
        if self.jake:
            if t in JAKE_HEAVY:
                self.steps = [JAKE_EASE]
                return JAKE_TONES[t]
            if self.steps and t != "direct":
                step = self.steps.pop(0)
                own = JAKE_TONES.get(t or "neutral", (None, None))
                return (step[0], own[1])            # ease the opening; keep this tone's own hold, if any
            self.steps = [JAKE_WARM_EASE] if t == "warm" else []
            return JAKE_TONES.get(t or "neutral", (None, None))   # an unknown tag is never voiced
        fam = "sad" if t in SAD else "grave" if t in GRAVE else "happy" if t in HAPPY else None
        if fam:
            self.steps = list(PHRASE_STEPS[fam])
            return PHRASES[fam]
        if not self.steps or t in PLAIN:
            self.steps = []
            return t, None
        return self.steps.pop(0)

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
