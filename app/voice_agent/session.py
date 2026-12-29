"""One phone call with Sam: turn-taking, barge-in, fillers, monologue cut-in.

Where this beats the hosted ElevenAgents Sam (each item is a problem we saw on calls):

1. Turn end = Scribe v3 `turn_probability` + our silence timer + transcript cues, with
   a hard cap. Confident end-of-turn commits after 250 ms of silence (hosted: a fixed
   wait); a trailing "and…/so…/um" holds the turn open for 1.5 s; a bare "yeah."
   is not treated as a finished turn unless Sam just asked a yes/no question.
2. Speculative replies: Claude starts drafting at the first likely turn end, but no
   audio is sent until the turn is really over, so Sam never starts, gets cut off and
   restarts (the "Hey Linda, hey Linda" problem).
3. Backchannels ("mm-hmm", "yeah", "okay") while Sam talks never stop him; two real
   words do, within ~300 ms, and the history keeps only what the seller actually heard
   (Twilio marks).
4. Monologue cut-in: after RANT_CHECK_SECS of talking, one small-model check (never
   during grief/foreclosure), Sam cuts in at the next micro-pause, which the hosted
   platform can't do at all. Hard ceiling at 60 s.
5. Every procedure lives in the cached prompt: no mid-call procedure loads.
6. One neutral "Mm…" plays only if Sam's first audio is more than 2.5 s late (the
   hosted Sam's setting).
7. Opener, "Hello?" and fillers are pre-rendered while the phone rings, so the first
   words after "hello?" start instantly.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field

from collections import deque

from . import ears, g711, judge, live
from .checklist import Checklist
from . import jake as jk, transfer as xfer
from .llm import ACTION_SCRAP_RX, BG_TRACKER, Brain, TurnResult, expressive_mode, free_mode, judge_monologue, track_answers
from .tone import ReplyTone, ToneLadder, split_lead_tag, tag_sentences
from .spoken import speakable
from .ringback import RingDetector
from .playout import SilenceCap, typing_clip
from .playout import AudioConverter, Playout
from .stt import ScribeStream
from .tts import TTSPool, pick_voice
from .tts_bland import BlandPool, use_bland

log = logging.getLogger("voice_agent.session")

# --- tuning (from the research; tune against recorded calls) -------------------------
# Measured on 3 recorded calls (2026-12-15, 112 turn ends, 131 mid-turn pauses): Scribe's
# turn_probability stays near 0 for ~0.6 s after the seller stops, and its last partial
# lands ~0.7 s after the last word. So the draft must not wait for the probability.
SPEC_START_SILENCE = float(os.environ.get("VOICE_AGENT_SPEC_SILENCE", "0.20"))  # start a speculative draft after this much silence (same moment Smart Turn starts)...
SPEC_START_P = float(os.environ.get("VOICE_AGENT_SPEC_MIN_P", "0"))  # ...whatever the probability (raise to draft less)
PARTIAL_LAG = 0.60             # a changed partial proves speech this long ago, not "now"
# Call 23: the transcriber kept REVISING words already spoken ("…if not, I lose it." -> "…if not" -> back
# again) while the line was silent. Each revision counted as speech 0.6 s ago, so the "more coming" hold
# kept restarting and the turn ended 2.6 s after the seller stopped. When the voice detector has heard
# nothing for PARTIAL_LAG + this long, a changed transcript is a revision, not speech. 0 = old behaviour.
REVISION_QUIET = float(os.environ.get("VOICE_AGENT_REVISION_QUIET", "0.5"))
# Turn eagerness, like the hosted agent's setting (it runs on "normal"):
#   eager = jump in sooner, patient = give the seller more room.
EAGERNESS = os.environ.get("VOICE_AGENT_TURN_EAGERNESS", "normal").strip().lower()
_E = {"eager": 0.7, "normal": 1.0, "patient": 1.6}.get(EAGERNESS, 1.0)
# Thresholds tuned on those calls: median 0.98 s from the seller stopping to the decision
# (was 1.30 s), 5 premature cut-ins in 131 mid-turn pauses (was 2). The hosted agent's own
# turn model decides in 0.54 s with none; Scribe's signal cannot match that.
COMMIT_HIGH = (0.80, 0.20 * _E)  # p >= .80 -> end turn after 200 ms of silence (normal)
COMMIT_MID = (0.40, 0.80 * _E)   # p >= .40 -> 800 ms
COMMIT_LOW = 1.20 * _E           # otherwise 1.2 s
CONTINUATION_HOLD = 2.20 * _E    # trailing "and/so/like/I" or a comma: a sentence that is not finished
HARD_CAP = 2.50 * _E             # never wait longer than this once speech stops
BARGE_IGNORE_START = 0.30      # ignore the first 300 ms of each Sam reply (echo/clicks)
BARGE_LONG_WORD_MS = 600       # 1 non-backchannel word counts if speech ran this long
FILLER_AFTER = float(os.environ.get("VOICE_AGENT_FILLER_AFTER", "2.3"))  # a short spoken holding phrase over the keyboard sound when a reply is this slow; 0 = off (user, 2026-12-18: fill the wait while Claude is slow)
TAG_RX = re.compile(r"\[[^\]\n]{1,40}\]\s*")   # square-bracket audio tags
HELLO_AFTER = 3.0              # "Hello?" into silence after pickup
RING_GAP_MAX = 4.6             # the ringing tone is 2 s on / 4 s off: quieter than this long means it stopped
NO_ANSWER_GIVEUP = float(os.environ.get("VOICE_AGENT_NO_ANSWER_SECS", "40"))  # hang up if nobody ever speaks
# (a forwarded line counts as answered while it is still ringing: 20 s was too short)
# Echo note (calls 1-3, browser softphone on speakers): Sam's voice came back ~440 ms late at about the
# caller's own loudness, so a loudness gate cannot tell echo from a real interruption (replayed offline:
# it ignored a real one and passed the echo). Envelope correlation at the echo delay does separate them.
SPELLING_RX = re.compile(r"(?:\b[A-Za-z]-){2,}[A-Za-z]\b[.,]?\s*$")  # "S-H-E-H-R-A-M.B-A-I-G.": still spelling
CUTIN_HOLD = 10.0              # ceiling: a rant cut-in keeps the floor until its line is spoken, at most this long
FILLER_ONLY = {"uh", "um", "er", "erm", "hmm", "mm", "ah", "eh"}
RANT_CHECK_SECS = float(os.environ.get("VOICE_AGENT_RANT_CHECK_SECS", "30"))  # plain off-topic talk may be cut in on from here
RANT_FIRST_SECS = float(os.environ.get("VOICE_AGENT_RANT_FIRST_SECS", "18"))  # first look: Oscar wants 15-20 s on the 1-10 question and on condition talk
TYPING_AFTER = float(os.environ.get("VOICE_AGENT_TYPING_AFTER", "1.7"))  # soft keyboard sound when a reply is this slow (0 = off)
# A sound far below the seller's own speaking level, written down as a bare "yeah"/"okay", is not their answer
# (call 43: a -50 dB sound against speech at -20 was taken as "Yeah." and Jake moved on to the next question).
FAINT_DB = float(os.environ.get("VOICE_AGENT_FAINT_DB", "18"))       # this far under their usual level; 0 = off
# Words said over Jake's line are the transcriber's weakest (call 43: "Hey, how d-" came back as "Three, five."
# and replaced the 7 the seller had given). They may fill a blank, never replace an answer already given.
OVERLAP_GUARD = os.environ.get("VOICE_AGENT_OVERLAP_GUARD", "1") != "0"
# "Yeah." after "What makes it a seven?" explains nothing, whoever said it: keep listening, then ask once more.
OPEN_ACK = {"yeah", "yep", "yes", "yup", "ya", "okay", "ok", "mhm", "mm", "mmhmm", "mm-hmm", "uh-huh", "uhhuh",
            "right", "sure", "hm", "hmm", "uh", "um", "huh", "alright"}
ECHO_RETRACT = os.environ.get("VOICE_AGENT_ECHO_RETRACT", "1") != "0"
OPEN_WAIT = float(os.environ.get("VOICE_AGENT_OPEN_WAIT", "3.5"))    # seconds of quiet before he asks again; 0 = off
SHORT_STREAK = 4               # this many bare yeah/no answers in a row -> Sam calls it out (Oscar, call 9)
# The opener ends in a yes/no question, and the first reply of a call is the slow one on Claude's
# side (2.8 s on call 17, on an open connection). So that reply is written while the opener
# plays, for a plain "Yeah.", and used if the seller's answer is a plain yes. 0 = off.
MIN_FIRST_SEND = int(os.environ.get("VOICE_AGENT_MIN_FIRST_SEND", "60"))   # characters; ElevenLabs: a shorter first piece is voiced alone, then a long pause
SILENCE_CAP_MS = int(os.environ.get("VOICE_AGENT_SILENCE_CAP_MS", "260"))   # longest silence left inside a reply; 0 = off
# Oscar, 2026-12-28: the damage list and the updates list ran together; the seller has to hear each item.
# The 260 ms cap above was shortening the pause after every item. Inside a list the pauses are left longer.
LIST_PAUSE_MS = int(os.environ.get("VOICE_AGENT_LIST_PAUSE_MS", "600"))
PICKUP_VOICE_MS = 130          # at pickup, words with less voice than this behind them are line noise
# A phone number said in groups ("eight six three… three four nine…"): its pauses are kept like a list's.
PHONE_SAID_RX = re.compile(r"\b(?:(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)[ ,…]+){6,}", re.I)
LIST_RX = re.compile(r"big problems a house can have|go through the whole list|run through a quick list|and the rest\b|updated in the last five years|a 10 is brand new", re.I)
# "descriptive" (default): phrase tags + a hold tag before the question. "classic": one palette tag per reply.
TONE_STYLE = os.environ.get("VOICE_AGENT_TONE_STYLE", "descriptive")
TAG_EVERY_SENTENCE = os.environ.get("VOICE_AGENT_TAG_EVERY_SENTENCE", "0") == "1"   # ElevenLabs 2026-12-18: a tag per sentence can add breaths
VOICEMAIL_MAX_TURNS = int(os.environ.get("VOICEMAIL_MAX_TURNS", "3"))   # after this many seller turns, "voicemail" is never believed
ONE_QUESTION_CUT = os.environ.get("VOICE_AGENT_ONE_QUESTION_CUT", "0") == "1"   # off: Sam re-asked every question that was cut (call 19)
# A noise the transcriber writes as a word ("Shh." three times on call 19). Never a turn or an interruption.
NOISE_RX = re.compile(r"^(?:s+h+|shh+|ssh+|psst|tsk|ts+|pff+|hm+|ph+)$")
# Bridging a slow reply by saying the seller's short answer back ("Two months ago, okay…").
ECHO_BRIDGE = os.environ.get("VOICE_AGENT_ECHO_BRIDGE", "1") != "0"
ECHO_LEAD_RX = re.compile(r"^(?:(?:(?:yeah|yes|yep|no|nope|okay|ok)[,.]\s*)|(?:(?:uh+|um+|er+|ah+|oh|well|so|like|it's|its|it is|that's|that is|that would be|about|around|i think|i'd say|i would say|probably|maybe)[, ]+))+", re.I)   # "No, nothing" loses its "No,"; "No bankruptcy" keeps it
ECHO_BAD_RX = re.compile(r"\b(?:i|i'm|i've|i'd|i'll|my|me|mine|we|we're|our|us|you|your|you're|he|she|his|her|they|their|died|dead|death|passed|cancer|sick|hospital|divorce|foreclos\w*|auction|lost|funeral)\b", re.I)


def echo_bridge_text(seller: str) -> str:
    """The seller's short factual answer, ready to say back, or "" when saying it back would be
    wrong: a yes/no, a question, anything personal or painful, anything long."""
    t = (seller or "").strip()
    if not t or "?" in t:
        return ""
    core = ECHO_LEAD_RX.sub("", t).strip(" .,!…-")
    core = re.sub(r"[, ]+(?:man|sir|ma'?am|dude|bro|i think|i guess|or so)$", "", core, flags=re.I).strip(" .,")
    ws = _words(core)
    if not (1 <= len(ws) <= 6) or ECHO_BAD_RX.search(core):
        return ""
    if all(w in BARE_ANSWER or w in FILLER_ONLY for w in ws) or is_plain_yes(core):
        return ""
    if len(ws) == 1 and not re.search(r"\d", core) and len(core) < 5:
        return ""
    return core[0].upper() + core[1:] + ", okay…"


def strip_leading_echo(reply: str, echoed: str) -> str:
    """Sam has just said the seller's answer back as a bridge: drop the same echo from the
    start of the model's reply ("A seven, nice. What makes it…" -> "What makes it…")."""
    m = re.match(r"\s*(\[[^\]]*\]\s*)?([^.?!…]{1,80}[.!…])\s+", reply)
    if not m:
        return reply
    a = {w for w in _words(m.group(2)) if len(w) > 2}
    b = {w for w in _words(echoed) if len(w) > 2 and w != "okay"}
    if b and len(a & b) >= max(1, (len(b) + 1) // 2) and "?" not in m.group(2):
        return (m.group(1) or "") + reply[m.end():]
    return reply


PRE_DRAFT = os.environ.get("VOICE_AGENT_PRE_DRAFT", "1") != "0"
PRE_DRAFT_TEXT = "Yeah."
AFFIRM_RX = re.compile(
    r"^(?:(?:uh|um|oh|ah|mm|hm|well) )*"
    r"(?:yeah|yes|yep|yup|ya|correct|right|sure|mhm|mm hmm|mmhmm|uh huh|"
    r"that'?s (?:right|correct|me)|that is (?:right|correct)|i did|i do|speaking)"
    r"(?: (?:yeah|yes|yep|correct|right|sir|ma'?am|i did|that'?s (?:right|correct)|it is|i am))*$")


def is_plain_yes(text: str) -> bool:
    t = re.sub(r"[^a-z' ]+", " ", (text or "").lower())
    return bool(AFFIRM_RX.match(" ".join(t.split())))


BARE_ANSWER = {"yeah", "yes", "yep", "yup", "no", "nope", "nah", "mhm", "mm", "mmhmm", "uh", "huh", "okay", "ok", "sure", "right", "fine", "correct", "sir", "maam", "i", "guess", "so", "hm", "hmm", "mm-hmm", "mm-hm", "mhmm", "uh-huh", "yessir"}
ACK_RX = re.compile(r"^\W*(got it|gotcha|okay|ok|alright|all right|right|perfect|great|cool|understood|sure|thanks|thank you|makes sense|i hear you|no problem|no worries|mm-?hm+|hmm+|yeah|good to hear)\b", re.I)
RANT_RECHECK_SECS = 10.0       # if the check said "let them talk", look again this often
MONO_WAIT_PAUSE = 6.0          # once a cut-in is decided, wait this long for a micro-pause
MICRO_PAUSE = 0.18
FLOOR_PAUSE_RESET = 2.0        # a pause this long ends the "continuous floor"
MAX_CALL_SECS = float(os.environ.get("VOICE_AGENT_MAX_CALL_SECS", "1800"))  # 30 min, as on the hosted agent
SILENCE_NUDGE = 10.0           # hosted Sam's turn timeout: silent this long -> "you still with me?"
STALL_END = HARD_CAP + 0.5     # transcript unchanged this long = turn over, even if the line is noisy
COMMIT_ECHO_WAIT = 1.5         # Scribe echoes our commit as committed_transcript within this
RECOVER_TEXT = "Sorry, you cut out on me for a second… say that again?"
# --- local listening models (ears.py); every rule below is skipped when they are unavailable ---
VAD_ON, VAD_OFF = 0.50, 0.35   # Silero speech probability: enter / leave "speaking"
# Transcriber gate. On calls 3-5 every phantom word ("Nothing.", "No.", "Hello?", "Hi.", "Ugh.") was
# transcribed from caller audio in which Silero saw NO speech (max p 0.00-0.44) while Sam was talking.
# "sam" = while Sam speaks, the transcriber gets digital silence unless Silero hears a voice (with
# 400 ms of pre-roll, so no onset is clipped). "always" gates all the time; "off" disables.
STT_GATE = os.environ.get("VOICE_AGENT_STT_GATE", "sam").strip().lower()
SAM_TAIL = 0.50                # Sam's last word is still arriving at the far end this long after we sent it
# Call 46: "You got it." (about the email just spelled back) ended half a second BEFORE Jake's next question was
# audible, and was then taken as the answer to it. Words whose last sound came no later than this far into
# Jake's line cannot be a reaction to it: 0 turns the rule off.
# (OpenAI, review 8: an answer can legitimately start 0.35 s into a question, so the margin stays small.)
EARLY_WORDS_ON = os.environ.get("VOICE_AGENT_EARLY_WORDS", "1") != "0"
EARLY_WORDS = 0.15
EARLY_WORDS_MIN_LINE = 1.5     # only for a line at least this long (a one-word "Okay." is not a question to answer)
# Call 46: the closing line was spoken over 2.6 s of the seller's real answer and the call was cut mid-sentence.
# This much seller voice under the closing line (or a seller still speaking) holds the hang-up: 0 turns it off.
GOODBYE_VOICE = float(os.environ.get("VOICE_AGENT_GOODBYE_VOICE", "0.6"))
# A quick "yeah" said over the last words of a yes/no question ("…does that sound right?" "Yeah.") was thrown away
# with the mm-hmms said over Sam, and both sides then waited for the 10 s check-in (OpenAI and Gemini, review 8).
# It is kept when a voice was really heard, and only in the closing stretch of that question: 0 turns it off.
EARLY_YES_ON = os.environ.get("VOICE_AGENT_EARLY_YES", "1") != "0"
EARLY_YES_WORDS = {"yeah", "yes", "yep", "yup", "yessir", "no", "nope", "nah", "correct", "right", "sure"}
GOODBYE_WAIT_MAX = 8.0         # never stay on the line longer than this waiting for them to finish
GOODBYE_QUIET = 1.0            # they have finished once quiet for this long
GOODBYE_WORDS = set("bye goodbye byebye you too take care thanks thank have a good great nice one day night evening "
                    "weekend talk soon later see ya alright okay ok sounds will do perfect awesome appreciate it so "
                    "much god bless yall as well".split())
GATE_HANG = 0.60               # keep passing audio this long after the voice stops
GATE_PREROLL_FRAMES = 20       # 400 ms
# Interruption = pause, then decide (LiveKit's method). 0.4 s of voice while Sam talks pauses him at
# once; real words make it a barge-in, a backchannel or nothing resumes him where he stopped.
PAUSE_ON = os.environ.get("VOICE_AGENT_PAUSE_RESUME", "1") != "0"
PAUSE_AFTER = float(os.environ.get("VOICE_AGENT_PAUSE_AFTER", "0.40"))
RESUME_AFTER = 0.70            # voice stopped this long ago and no words arrived: carry on
# Giving way like a person (call 40: "it stops abruptly, people don't do that"). 0.4 s of the seller's voice no
# longer stops Sam: he keeps talking at a lower level while it may only be "mm-hmm". He holds the line only if
# the voice is still going at HOLD_AFTER with no words to judge yet, and then trails off instead of going
# silent mid-word. A back-channel or a courtesy ("you're welcome") never stops him at all.
DUCK_ON = os.environ.get("VOICE_AGENT_DUCK", "1") != "0"
HOLD_AFTER = float(os.environ.get("VOICE_AGENT_HOLD_AFTER", "0.6"))   # was 1.0: on call 47 Jake talked over the seller for up to 2 s
INTERRUPT_RECOVER = 1.6        # a sound cut Jake's line and nothing followed for this long: "I'm here" and the line again
DUCK_BACK_AFTER = 0.35         # the voice stopped this long ago: back to full level
PAUSE_MAX = 4.0                # never hold a line longer than this without words
# End of turn: Smart Turn listens to HOW the seller stopped. On calls 1/3/4/5 it called 91% of 108
# real turn ends "finished" and 67% of 36 mid-sentence pauses "not finished".
# Early finalise. Scribe's running text trails the voice: replaying call 6 on the server, the final words
# were available a median 0.91 s after the voice stopped, and the text on hand at 0.25 s ended on a
# different last word in half the pauses ("That is a curious" / "accurate."). Committing 0.25 s after the
# voice stops returned the final words at a median 0.42 s. So: flush once per pause, and never end a
# turn while that answer is still on its way.
# OFF by default since call 7: the seller paused after "there's a foreclosure", the flush froze the
# running guess ("this is a full project") and Sam asked about "the project". Replaying the same audio
# without the flush gave the right words. A late last word is handled by restarting the reply instead
# (reply_restarted), which only costs time on the turns where the words really change.
FLUSH_ON = os.environ.get("VOICE_AGENT_EARLY_FINALISE", "0") == "1"
FLUSH_AT = 0.25                # voice quiet this long -> ask Scribe for the final words so far
FLUSH_ST_WAIT = 0.42           # give the sound judge this long to answer before flushing without it
FLUSH_OPEN_AT = 0.90           # a pause that looks mid-sentence ("there is termites", "uh", "…so") is flushed this late:
                               # finalising a fragment freezes it before the rest of the sentence can correct it
LEAD_IN_FOLLOWUP = 1.2        # Jake stopped on a lead-in with no question: after this much quiet he goes on by himself
ACK_FOLLOWUP = 3.0             # Sam only said "Mm-hm" and the seller stayed quiet this long -> he picks it back up
JUDGE_INTERRUPT_MIN = float(os.environ.get("VOICE_AGENT_JUDGE_INTERRUPT_MIN", "0.5"))
FLUSH_WAIT = 0.60              # wait at most this long for them before deciding without
ST_RUN_AT = 0.20               # run it once the voice has been quiet this long
ST_DONE = float(os.environ.get("VOICE_AGENT_ST_DONE", "0.85"))   # this sure they finished ->
ST_FAST = float(os.environ.get("VOICE_AGENT_ST_FAST", "0.60")) * _E  # ...answer after this much silence
ST_OPEN = 0.15                 # this sure they did NOT finish (3+ words said) ->
ST_HOLD = 1.60 * _E            # ...give them at least this long
CHARS_PER_SEC = 15.0           # speech rate used to estimate what the seller heard before a barge-in

CONT_WORDS = {"and", "so", "but", "because", "um", "uh", "like", "or", "which", "that", "cause", "then",
              "i", "the", "a", "an", "my", "for", "of", "also", "plus"}
# Call 20: "So, there's that." was held 2.2 s as unfinished because it ends on "that". These words also END
# sentences; with a full stop after three or more words, the sentence is over.
SOFT_CONT = {"that", "then", "so", "like", "which", "also"}
# A lone one of these before Sam has made a sound ("So-", "Ooh.") is a start or a reaction, not a new turn:
# on call 20 each threw away a reply that was nearly ready. If the seller does go on, the next word settles it.
# (not "which", "that", "then", "they"…: said alone those are a question or an answer)
STARTERS = {"and", "so", "but", "because", "cause", "um", "uh", "like", "or", "well", "i", "the", "a", "an",
            "my", "for", "of", "also", "plus", "see", "look"}
BACKCHANNEL = {
    "yeah", "yep", "yes", "yup", "ya", "mm", "mhm", "mmhmm", "mm-hmm", "uh-huh", "uhhuh", "okay", "ok",
    "right", "sure", "gotcha", "got", "it", "i", "see", "true", "alright", "cool", "hmm", "huh",
    "oh", "ah", "ooh", "aw", "aww", "whoa", "wow", "nice", "exactly", "totally", "correct", "uh", "um",
}
VOICEMAIL_RX = re.compile(
    r"(leave (a|your) (message|name)|after the (tone|beep)|not available|can'?t (take|come to) "
    r"(your|the) (call|phone)|voice ?mail|mailbox|record your message|is not available|"
    r"please stay on the line|the (person|number) you (are calling|have dialed)|"
    r"you('ve| have) reached|forwarded to an? (automat|voice)|voice messag(e|ing) system|"
    r"can'?t (get|come) to the phone|at the (tone|beep)|unable to (take|answer)|press \d|"
    r"(is|are) (unavailable|away from)|leave (me |us )?a (brief |short |detailed )?message)", re.I)
SCREENING_RX = re.compile(
    r"(who('?s| is) calling|state your name|say your name|reason for (your )?call|"
    r"screening|google assistant|this call is being screened|what are you calling about)", re.I)
_AUX = {"is", "are", "was", "were", "do", "does", "did", "can", "could", "would", "will", "have",
        "has", "should", "any", "anything", "anybody", "anyone"}
_LEAD_IN = {"and", "so", "okay", "ok", "oh", "gotcha", "alright", "real", "quick", "hey", "just", "um"}


def _asked_yes_no(sam_text: str) -> bool:
    """Did Sam's last sentence ask a yes/no question? Then a bare "yeah" IS the answer."""
    t = (sam_text or "").strip()
    if not t.endswith("?"):
        return False
    last = re.split(r"(?<=[.!?…])\s+", t)[-1]
    if re.search(r"\b(right|correct|is that right|sound right|that work|fair enough|okay)\W*\?$", last, re.I):
        return True
    w = [x for x in _words(last)]
    while w and w[0] in _LEAD_IN:
        w.pop(0)
    return bool(w) and w[0] in _AUX

# Holding phrases, at most one per reply, spoken over the keyboard sound. They commit Sam to nothing.
FILLERS = ["Okaaay…", "Alright, let me note that…", "Mm, one sec…"]   # after a statement
HOLD_NOTE_TEXT = "Let me just get this down…"                            # second bridge, if the reply is still not here
HOLD_NOTE_AFTER = float(os.environ.get("VOICE_AGENT_HOLD_NOTE_AFTER", "4.3"))
# The waits above were counted from the moment the turn was DECIDED, and started again with every restarted
# reply. On call 23 that left 5.3 s of dead air with no typing: three short waits, none long enough. Count
# them from the seller's last sound instead (it does not move when a reply is restarted). Deciding the turn
# takes about 0.7 s, so the spoken steps and the limit move out by that much; typing does not. 0 = off.
WAIT_FROM_SOUND = os.environ.get("VOICE_AGENT_WAIT_FROM_SOUND", "1").strip().lower() not in ("0", "false", "no")
WAIT_SOUND_SHIFT = 0.7
REPLY_GIVE_UP = float(os.environ.get("VOICE_AGENT_REPLY_GIVE_UP", "7.0"))    # no first word by now: recover, never a longer wait
# Outside review 2026-12-19: once Sam's words had gone to the voice, the limit above was switched off for good,
# so a stalled voice connection meant silence for up to 25 s. The voice normally starts 0.2-0.5 s after it gets
# text: it now has this long, and after that the limit applies again (typing continues meanwhile).
FIRST_SOUND_HOLD = float(os.environ.get("VOICE_AGENT_FIRST_SOUND_HOLD", "0.8"))   # s; max wait for the seller's voice to stop before Sam's first sound
VOICE_START_GRACE = float(os.environ.get("VOICE_AGENT_VOICE_START_GRACE", "2.0"))
FILLERS_Q = ["Yeah, so…", "Sure, so…"]                                # after the seller asked something


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9'\-]+", t.lower())


FINISHED_TAILS = {"there's that", "theres that", "that's that", "thats that", "or so", "think so", "hope so",
                  "guess so", "suppose so", "said so", "told so", "believe so", "back then", "by then", "until then",
                  "since then", "like that", "about that", "for that", "do that", "did that", "know that", "and all that"}


# Call 47: "Um, I'd say about" and "Uh, I mean" each ended the seller's turn, and Jake said "Take your time" over
# someone who was working out a number. These stop on a word that is waiting for the rest.
ANSWER_ONLY_WAIT = os.environ.get("VOICE_AGENT_ANSWER_ONLY_WAIT", "1") != "0"
MID_THOUGHT_LAST = {"about", "around", "roughly", "approximately", "probably", "maybe"}
MID_THOUGHT_TAILS = {"i'd say", "id say", "i would say", "let's say", "lets say", "i mean", "let me think", "let me see",
                     "it's like a", "its like a", "i think it's", "i think its", "it would be", "i want to say", "going to say"}
# ...unless the word before it finishes the phrase ("what are you talking about", "that's what I'm worried about")
ABOUT_ENDS = {"talking", "talk", "worried", "worry", "think", "thinking", "thought", "know", "knew", "care", "forget", "forgot",
              "heard", "hear", "asking", "ask", "what", "how", "it", "that", "this", "them", "him", "her", "sorry", "sure",
              "calling", "call", "on", "is", "was", "all", "just"}


def _mid_thought(ws: list[str], text: str) -> bool:
    t = text.rstrip()
    if not ws or t.endswith(("?", "!")):
        return False
    ws = [w.strip("-.…,") for w in ws]
    if " ".join(ws[-2:]) in MID_THOUGHT_TAILS or " ".join(ws[-3:]) in MID_THOUGHT_TAILS or " ".join(ws[-4:]) in MID_THOUGHT_TAILS:
        return True
    return ws[-1] in MID_THOUGHT_LAST and len(ws) >= 2 and ws[-2] not in ABOUT_ENDS


def _keep_false_starts(sent: str, final: str) -> str:
    """Call 47: the seller said "about a fi- about a seven"; the transcriber's final wording was "about a five,
    about a seven", two numbers where he had corrected himself to one, and Jake asked him to pick. A word the first
    wording had cut off with a dash stays cut off."""
    cuts = [w.rstrip(",.") for w in sent.split() if re.fullmatch(r"[A-Za-z']{2,6}-[,.]?", w)]
    if not cuts or "-" in final:
        return final
    had = {_norm(w) for w in sent.split()}
    out = final.split()
    for cut in cuts:
        stem = cut[:-1].lower()
        for i, w in enumerate(out):
            core = w.strip(",.").lower()
            if core.startswith(stem) and len(core) > len(stem) and _norm(w) not in had:
                out[i] = cut
                break
    return " ".join(out)


def _open_ended(text: str) -> bool:
    """The words stop on something that normally continues ("…and", "…because", "…the"). A full stop
    after one of the known finished endings ("So, there's that.", "a month or so.") is an ending;
    "I lost my job, so." and "The problem is that." are not."""
    ws = _words(text)
    if _mid_thought(ws, text):
        return True
    if not ws or ws[-1] not in CONT_WORDS:
        return False
    t = text.rstrip()
    if ws[-1] in SOFT_CONT and len(ws) >= 2 and t.endswith((".", "?", "!")) and not t.endswith(".."):
        return " ".join(ws[-2:]) not in FINISHED_TAILS and " ".join(ws[-3:]) not in FINISHED_TAILS
    return True


_HALF_ACK = {"got", "it", "i", "see"}      # listening only as "got it" / "i see"; alone they start a sentence ("I-", "It-")


def _is_backchannel(t: str) -> bool:
    w = _words(t)
    if not (0 < len(w) <= 3 and all(x in BACKCHANNEL for x in w)):
        return False
    rest = re.sub(r"\b(got it|i see)\b", " ", " ".join(w)).split()
    return not any(x in _HALF_ACK for x in rest)


# Said over Sam's line, these are a listener being polite or agreeing, not taking the floor. Call 40:
# "You're welcome." cancelled the line he had just started and he began it again from the top.
COURTESY = {"youre welcome", "you are welcome", "welcome", "no problem", "no worries", "of course", "thank you",
            "thanks", "thank you so much", "thanks a lot", "thanks so much", "appreciate it", "i appreciate it",
            "i appreciate that", "go ahead", "go on", "im listening", "im here", "you bet", "sure thing"}
AGREEING = {"sounds good", "makes sense", "that makes sense", "fair enough", "understood", "i understand",
            "i hear you", "i know", "for sure", "absolutely", "definitely", "perfect", "great", "all good"}


def _ack_key(t: str) -> str:
    w = [x.replace("'", "") for x in _words(t)]
    while w and w[0] in BACKCHANNEL and len(w) > 1:      # "uh, you're welcome", "yeah, no problem"
        w = w[1:]
    while w and w[-1] in BACKCHANNEL and len(w) > 1:     # "no problem, yeah"
        w = w[:-1]
    return " ".join(w)


def _is_courtesy(t: str) -> bool:
    return _ack_key(t) in COURTESY


def _is_listening(t: str) -> bool:
    """A back-channel, a courtesy or plain agreement: the seller is following, not interrupting."""
    return _is_backchannel(t) or _ack_key(t) in COURTESY or _ack_key(t) in AGREEING


SENT_SPLIT_RX = re.compile(r"[^.?!…]+(?:[.?!…]+[\"”']?\s*|$)")


def _cut_split(full: str, heard: str) -> dict | None:
    """A line cut off by the seller: what they heard and what is still unsaid, split at a sentence start.
    The sentence the cut fell in counts as heard only if most of it (60%) was out; otherwise it is said
    again whole. None when nothing whole was heard (he just says the line) or nothing is left."""
    clean = TAG_RX.sub("", full or "").strip()
    pos = min(len(clean), len(TAG_RX.sub("", heard or "").strip()))
    start = 0
    for m in SENT_SPLIT_RX.finditer(clean):
        if m.start() <= pos < m.end():
            start = m.end() if pos - m.start() >= 0.6 * len(m.group(0).rstrip()) else m.start()
            break
        start = m.end()
    done, rest = clean[:start].strip(), clean[start:].strip()
    if not done or len(_words(rest)) < 3:
        return None
    return {"heard": done, "rest": rest}


def _num_var(vars_: dict, key: str, default: float) -> float:
    """A 0..1 voice setting from the call's vars (saved /agents settings or the test-call body), else the default."""
    try:
        v = float(vars_.get(key))
    except (TypeError, ValueError):
        return default
    return v if 0.0 <= v <= 1.0 else default


BRIEF_RENDER_SECS = 8.0     # how long the voice may take to render the specialist's summary before it is skipped
BRIEF_WAIT_TEXT = "Okay, he's on. Give me just a few seconds to fill him in, so you don't have to repeat yourself."
# The seller is never left in silence while the specialist rings or is being briefed: a short line every few seconds.
HOLD_FIRST_SECS = 90.0      # the seller just hears music; Jake only comes back with a line after a minute and a half (user decision 2026-12-25)
HOLD_EVERY_SECS = 90.0      # and then at most this often; the music stops while he speaks
HOLD_RING_LINES = ["{hbs} is just picking up, {name}. One moment.", "Still ringing him, {name}. Thanks for holding."]
HOLD_BRIEF_LINES = ["Still here, {name}. Just filling him in, a few more seconds.", "Almost done, {name}. Thanks for your patience."]
STILL_THERE_TEXT = "Thanks for holding, {name}. Are you still there?"
STILL_THERE_WAIT = 5.0      # how long the seller has to say something before the hand-over goes on anyway
HERE_HE_IS_TEXT = "Perfect. Here's {hbs}."


@dataclass
class Lead:
    to: str
    vars: dict = field(default_factory=dict)


class CallSession:
    def __init__(self, lead: Lead, *, session_id: str | None = None, judge_model: str | None = None):
        self.id = session_id or uuid.uuid4().hex[:16]
        self.lead = lead
        self.brain = Brain(lead.vars)
        self.free = free_mode(lead.vars)
        self.expressive = expressive_mode(lead.vars)   # tone tags + eased step-down, per call
        self.jake = jk.jake_mode(lead.vars)             # the "AI Bot Call Script (Jake) v13" path
        self.checklist = jk.JakeChecklist(lead.vars) if self.jake else Checklist(lead.vars, core_only=self.free)
        # Jake's script: cut in on a long story only after about 90 s (Sam: 30 s, and 18 s on condition talk)
        self.rant_check_secs = float(os.environ.get("VOICE_AGENT_JAKE_RANT_SECS", "90")) if self.jake else RANT_CHECK_SECS
        self.rant_first_secs = self.rant_check_secs if self.jake else RANT_FIRST_SECS
        self.transfer_to = str(lead.vars.get("transfer_to") or "").strip() if self.jake else ""
        self.transfer_from = str(lead.vars.get("transfer_from") or os.environ.get("VOICE_AGENT_FROM") or "").strip()
        self._transfer_task: asyncio.Task | None = None
        self.moved = False             # the seller's call has been handed to the specialist: it must outlive this session
        if self.jake:
            self.checklist.transfer_ready = bool(self.transfer_to and self.transfer_from)
        self.judge_model = judge_model or os.environ.get("VOICE_AGENT_RANT_MODEL", "claude-haiku-5-5")
        self._judge_task: asyncio.Task | None = None
        self.rant_gist = ""
        self.rant_reason = ""
        self._openers: list[str] = []   # how Sam's last replies began
        self._short_streak = 0
        self._short_cooldown = 0
        self.tts = (BlandPool() if use_bland(lead.vars) else
                    TTSPool(voice=pick_voice(lead.vars.get("voice")),
                            stability=_num_var(lead.vars, "tone_stability", float(os.environ.get("VOICE_AGENT_TONE_STABILITY", "0.42"))),
                            similarity=_num_var(lead.vars, "similarity", 0.75)) if self.expressive
                    else TTSPool(voice=pick_voice(lead.vars.get("voice")),
                                 stability=_num_var(lead.vars, "stability", float(os.environ.get("VOICE_AGENT_STABILITY", "0.45"))),
                                 similarity=_num_var(lead.vars, "similarity", 0.75)))   # Sam's voice: ElevenLabs (default) or Bland
        self.conv_fmt = self.tts.format
        self.playout: Playout | None = None
        self.stt: ScribeStream | None = None
        self.call_sid: str | None = None
        self.ended = asyncio.Event()
        self.outcome: dict = {}
        self.events: list[dict] = []  # transcript + timings, persisted at the end
        self.t_start = time.monotonic()
        self.started_wall = time.time()
        # pre-rendered audio (mu-law)
        self.pre: dict[str, bytes] = {}
        self._prep_task: asyncio.Task | None = None
        # turn state
        self.phase = "ringing"  # ringing -> waiting_hello -> talk -> ending
        self.seg_committed: list[str] = []
        self.partial = ""
        self.p_turn: float | None = None
        self.last_speech = 0.0      # monotonic time of the last speech evidence
        self.speech_onset = 0.0     # start of the current continuous speech burst
        self.floor_start = 0.0      # start of the seller's continuous floor
        self.noise_floor = -60.0
        self.vad_speech = False
        self.connected_at = 0.0
        self.hellos = 0
        self.ring = RingDetector()   # the carrier may "answer" and keep ringing inside the call audio
        self.ring_last = 0.0         # when the ringing tone was last heard (0 = never)
        # reply state
        self.reply_task: asyncio.Task | None = None
        self.reply_turn = 0
        self.reply_text = ""
        self.reply_marks: list[tuple[str, int]] = []  # (label, chars of reply_text covered)
        self.reply_started = 0.0
        self.last_sam_text = ""
        self.spec: dict | None = None   # speculative draft {key, task, queue, result}
        self.pre_draft: dict | None = None   # the first reply, written while the opener plays
        self._track_tasks: set = set()       # background answer tracking, one per seller turn
        self.cutins = 0
        self.badline_uses = 0
        self.barge_hold_until = 0.0
        self._was_busy = False
        self._cutin_hold = False
        self._last_seller_words: list[str] = []
        # local listening models
        vad_cls, self.smart_turn = ears.load()
        self.svad = vad_cls() if vad_cls else None
        self._vad_hist: deque = deque(maxlen=5)       # last 5 windows (160 ms) of speech probability
        self._vad_run = 0                              # consecutive windows at/above VAD_ON
        self.vad_last = 0.0                            # last time the VAD (not the transcript) heard a voice
        self._tail = bytearray()                       # last 8 s of caller audio for Smart Turn
        self._gate_until = 0.0
        self._gate_open = True
        self._preroll: deque = deque(maxlen=GATE_PREROLL_FRAMES)
        self.gated_frames = 0
        self._paused_at = 0.0
        self._ducked_at = 0.0                          # talking on at a lower level since then
        self._cut_line: dict | None = None             # a line the seller cut off: what they heard / what is unsaid
        self._reply_has_audio = False
        self._after_sam_at = 0.0                       # when words heard under Sam were carried into a new turn
        self._pause_onset = 0.0
        self._under_sam_voice = 0.0                    # longest voice run heard during Sam's current line
        self._next_note = ""                           # a SYSTEM note for the reply to the seller's next turn
        self._closing_pending = False                  # this reply ends the call, but its first sound has not played yet
        self._early_answer = False                     # a yes/no said while Sam was finishing a yes/no question: theirs
        self._ask_again_note = ""                      # what to tell the model when the short "ask again" wait runs out
        self._lvl_win: deque = deque(maxlen=5)         # loudness of the last 5 frames (100 ms) of the seller's line
        self._turn_level = -120.0                      # loudest level HELD for 100 ms since the last turn ended
        self._seller_levels: deque = deque(maxlen=8)   # that level for their recent real (2+ word) turns
        self._turn_overlap = False                     # this turn's words began over Jake's line
        self._turn_unstable = False                    # the transcriber changed its mind completely mid-turn
        self._turn_voice_ms = 0                        # how long the voice detector heard a voice since the last turn ended
        self._turn_asked = ""                          # Jake's line this turn answers (with the part he was cut off from)
        self._open_wait_at = 0.0                       # a bare "yeah" met an open question: waiting for the real answer
        self._open_waits = 0
        self._shadow_tasks: set = set()
        self._judged_key = ""
        self._interrupt_p: dict = {}                   # OpenAI judge: P(real interruption) per words heard under Sam
        self._unanswered_at = 0.0                      # a seller turn whose reply was cancelled before any sound
        self._interrupted_at = 0.0                     # a sound cut Sam's line after he had started; nothing has followed yet
        self._ack_only = False                         # Sam's last line was only a listening noise
        self._lead_in = False                          # Jake's last line was a lead-in with no question after it
        self._flush_key = 0.0                          # vad_last of the pause already flushed
        self._flush_wait_until = 0.0                   # a flush is out: its final words are due by then
        self._st_key = 0.0                             # vad_last the Smart Turn result belongs to
        self._st_p: float | None = None
        self._st_task: asyncio.Task | None = None
        self._mono_armed_at = 0.0
        self._mono_next_check = 0.0
        self._tick_task: asyncio.Task | None = None
        self._expect_commits = 0     # commit echoes still to come (they repeat the turn that just ended)
        self._expect_until = 0.0
        self.text_changed_at = 0.0   # last time the transcript changed
        self.idle_since = 0.0        # when Sam last finished a reply
        self.nudges = 0
        self.recoveries = 0
        self._stt_retries = 0
        self.opener_text = ""

    # ------------------------------------------------------------------ logging
    def _rec_at(self) -> float | None:
        """Recording position for a line about to be queued (for the /agents playback). Never raises."""
        try:
            return self.playout.rec_pos() if self.playout else None
        except Exception:  # noqa: BLE001
            return None

    def _ev(self, kind: str, **kw) -> None:
        entry = {"t": round(time.monotonic() - self.t_start, 3), "kind": kind, **kw}
        self.events.append(entry)
        live.event(self.id, {**entry, "phase": getattr(self, "phase", "")})

    def _shadow(self, about: str, questions: dict, seller_text: str) -> None:
        """Second opinion from the OpenAI Decisions API, logged only: it never changes what Sam does."""
        if not judge.enabled() or not seller_text.strip() or self.ended.is_set():
            return
        sam, t_asked = self.last_sam_text, round(time.monotonic() - self.t_start, 3)

        async def run():
            res = await judge.ask(sam, seller_text, questions)
            if about == "interrupt" and res.get("interrupt") is not None:
                self._interrupt_p[_norm(seller_text)] = res["interrupt"]
            self._ev("judge", about=about, asked_at=t_asked, text=seller_text[-100:], **res)

        try:
            t = asyncio.create_task(run())
        except RuntimeError:   # no running loop (unit tests calling sync paths)
            return
        self._shadow_tasks.add(t)
        t.add_done_callback(self._shadow_tasks.discard)

    # ------------------------------------------------------------- before pickup
    def prepare(self) -> None:
        """Runs while the phone rings: warm the prompt cache and render fixed lines."""
        self._prep_task = asyncio.create_task(self._prepare())

    async def _prepare(self) -> None:
        name = (self.lead.vars.get("seller_first_name") or "").strip()
        street = (self.lead.vars.get("street") or "").strip()
        opener = (f"Hey {name}, it's just Sam with Auction-Proof. " if name else "Hey, it's just Sam with Auction-Proof. ")
        opener += (f"I noticed you reached out about possibly selling the place on {street}, right..?"
                   if street else "I noticed you reached out about possibly selling your place, right..?")
        fixed = jk.fixed_lines(self.lead.vars) if self.jake else {}
        opener = fixed.get("opener", opener)
        self.opener_text = opener
        if self.expressive:  # the tag shapes the pre-rendered audio; history keeps the plain words
            opener = ("[warm and friendly] " if self.jake else "[warm] ") + opener
        lines = {"opener": opener, "hello": "Hello?", "recover": RECOVER_TEXT, "screening": "Hi, it's Sam with Auction-Proof, calling "
                 f"{'for ' + name + ' ' if name else ''}about the house{' on ' + street if street else ''}."}
        if self.jake:
            lines["screening"] = fixed["screening"]
            if self.transfer_to:      # ending A: Jake's introduction, played to both when the specialist joins
                lines["transfer_intro"] = ("[calm] " if self.expressive else "") + jk.transfer_intro(self.lead.vars)
        for i, f in enumerate(FILLERS):
            lines[f"filler{i}"] = f
        lines["holdnote"] = HOLD_NOTE_TEXT
        for i, f in enumerate(FILLERS_Q):
            lines[f"fillerq{i}"] = f
        if name and not self.jake:      # Jake's interrupt line already starts with the name
            lines["name"] = f"{name}…"
        self.tts.warm()

        async def one(k, text):
            try:
                raw = await self.tts.render(text)
                self.pre[k] = AudioConverter(self.conv_fmt).convert(raw)
            except Exception as e:  # noqa: BLE001
                log.warning("pre-render %s failed: %s", k, e)

        async def warm_judge():   # open the connection while the phone rings (the first request is the slow one)
            if judge.enabled():
                await judge.ask("", "Hello?", {"finished": judge.Q_FINISHED})

        self._warm_task = asyncio.create_task(self.brain.keep_warm())
        await asyncio.gather(self.brain.prewarm(), warm_judge(), *(one(k, t) for k, t in lines.items()))

    # ------------------------------------------------------------- media socket
    async def on_start(self, stream_sid: str, call_sid: str, send_json) -> None:
        self.call_sid = self.call_sid or call_sid  # the SID we dialled wins over the socket's claim
        self.playout = Playout(send_json)
        self.playout.on_stall = lambda ms, speaking: self._ev("clock_late", ms=ms, speaking=speaking)
        self.playout.on_gap = lambda ms: self._ev("voice_gap", ms=ms)
        self.playout.tap = lambda side, frame, voice=None: live.tap(self.id, side, frame, voice)
        self.playout.start(stream_sid)
        self.stt = self._new_stt()
        await self.stt.connect()
        self.phase = "waiting_hello"
        self.connected_at = time.monotonic()
        self._ev("connected", call_sid=call_sid)
        self._tick_task = asyncio.create_task(self._tick())

    def _new_stt(self, previous_text: str = "") -> ScribeStream:
        v = self.lead.vars
        return ScribeStream(self._on_partial, self._on_commit, on_closed=self._stt_closed, on_no_commit=self._on_no_commit, language=getattr(self, "stt_lang", "en"),
                            previous_text=previous_text,
                            extra_keyterms=[v.get("seller_first_name"), v.get("street"), v.get("hbs_name")])

    async def _switch_language(self, lang: str) -> None:
        """Jake went on in Spanish (the seller asked): the transcriber has to listen in Spanish too."""
        if getattr(self, "stt_lang", "en") == lang or self.ended.is_set():
            return
        self.stt_lang = lang
        self._ev("language", lang=lang)
        try:
            st = self._new_stt(previous_text=self.last_sam_text)
            await st.connect()
            old, self.stt = self.stt, st
            self._expect_commits = 0
            if old:
                await old.close()
        except Exception as e:  # noqa: BLE001
            self.stt_lang = "en"
            self._ev("language_failed", error=str(e)[:160])

    def _stt_closed(self) -> None:
        if not self.ended.is_set():
            asyncio.create_task(self._stt_reconnect())

    async def _stt_reconnect(self) -> None:
        """Scribe dropped mid-call: without this Sam is deaf until the call times out."""
        while not self.ended.is_set():
            self._stt_retries += 1
            if self._stt_retries > 3:
                await self._shutdown("stt_lost")
                return
            self._ev("stt_reconnect", attempt=self._stt_retries)
            try:
                st = self._new_stt(previous_text=self.last_sam_text)
                await st.connect()
                self.stt = st
                self._expect_commits = 0
                return
            except Exception as e:  # noqa: BLE001
                log.warning("scribe reconnect failed: %s", e)
                await asyncio.sleep(0.5)

    async def on_media(self, payload: str, ts: int | None) -> None:
        if not self.playout or not self.stt:
            return
        data = self.playout.add_inbound(payload, ts)
        if self.phase == "waiting_hello" and self.ring.feed(data):
            if not self.ring_last:
                self._ev("ringing")   # answered by the network, but the person's phone is still ringing
            self.ring_last = time.monotonic()
        self._vad(data)
        await self.stt.send_audio(self._gate(data))

    def on_mark(self, label: str) -> None:
        if self.playout:
            self.playout.handle_mark(label)

    async def on_stop(self) -> None:
        await self._shutdown("stream_stopped")

    # ------------------------------------------------------------------- VAD
    def _sam_speaking(self) -> bool:
        """Sam's voice is on the line, or was within the last half second (it reaches the far end late)."""
        p = self.playout
        return bool(p and (p.speaking or time.monotonic() < p.last_voice_frame_at + SAM_TAIL))

    def _gate(self, frame: bytes) -> bytes:
        """What the transcriber gets for this frame: the audio, or digital silence."""
        if not self.svad or STT_GATE == "off" or (STT_GATE != "always" and not self._sam_speaking()):
            self._gate_open = True
            self._preroll.clear()
            return frame
        now = time.monotonic()
        if self.vad_speech or sum(1 for p in self._vad_hist if p >= VAD_ON) >= 3:
            self._gate_until = now + GATE_HANG
        if now < self._gate_until:
            if self._gate_open:
                return frame
            self._gate_open = True
            out = b"".join(self._preroll) + frame   # the voice's onset, held back while we waited to be sure
            self._preroll.clear()
            return out
        self._gate_open = False
        self._preroll.append(frame)
        self.gated_frames += 1
        return bytes([g711.MULAW_SILENCE]) * len(frame)

    def _seller_usual_db(self) -> float | None:
        """How loud this seller normally speaks, once two real turns have been heard."""
        lv = sorted(self._seller_levels)
        return lv[len(lv) // 2] if len(lv) >= 3 else None

    def _vad(self, frame: bytes) -> None:
        now = time.monotonic()
        self._lvl_win.append(g711.rms_dbfs(frame))
        if len(self._lvl_win) == 5:
            held = min(self._lvl_win)                  # a click is loud for one frame; a voice holds its level
            if held > self._turn_level:
                self._turn_level = held
        self._tail += frame
        if len(self._tail) > 64000:
            del self._tail[: len(self._tail) - 64000]
        if self.svad:
            for p in self.svad.feed(frame):
                self._vad_hist.append(p)
                self._vad_run = self._vad_run + 1 if p >= VAD_ON else 0
                # entering needs two windows in a row (64 ms): one loud click is not a voice
                speech = p >= VAD_OFF if self.vad_speech else self._vad_run >= 2
                if speech:
                    if not self.vad_speech:
                        self.speech_onset = now - 0.032
                        if not self.floor_start or now - self.last_speech > FLOOR_PAUSE_RESET:
                            self.floor_start = now
                    self.last_speech = self.vad_last = now
                    self._turn_voice_ms += 32
                    if self._sam_speaking():
                        self._under_sam_voice = max(self._under_sam_voice, now - self.speech_onset)
                self.vad_speech = speech
            return
        db = g711.rms_dbfs(frame)
        if db < self.noise_floor + 3:
            self.noise_floor = 0.9 * self.noise_floor + 0.1 * db  # track the floor down fast
        else:
            self.noise_floor = min(-30.0, self.noise_floor + 0.02)  # and up slowly
        speech = db > max(self.noise_floor + 10, -50)
        if speech:
            if not self.vad_speech:
                self.speech_onset = now
                if not self.floor_start or now - self.last_speech > FLOOR_PAUSE_RESET:
                    self.floor_start = now
            self.last_speech = now
        self.vad_speech = speech

    # ------------------------------------------------------------------ STT cb
    def _echo_pending(self) -> bool:
        if self._expect_commits and time.monotonic() >= self._expect_until:
            self._expect_commits = 0
        return self._expect_commits > 0

    def _revision_only(self, now: float) -> bool:
        """The transcript changed but the voice detector has heard nobody for a while: a rewrite of
        words already spoken, not new speech."""
        return bool(REVISION_QUIET > 0 and self.svad and self.vad_last
                    and now - self.vad_last > PARTIAL_LAG + REVISION_QUIET)

    def _on_partial(self, text: str, p: float | None) -> None:
        if self._echo_pending():
            return  # still the turn we just ended
        now = time.monotonic()
        if text and text != self.partial:
            # Transcripts trail the audio: a new word means speech PARTIAL_LAG ago. Counting it
            # as speech "now" restarted the silence timer after the seller had already stopped.
            if not self.partial:
                self._turn_max_words = 0          # a new stretch of speech (errs toward waiting, never cutting in)
                if not self.seg_committed:
                    self._speech_before = self.last_speech
            elif not set(_words(text)) & set(_words(self.partial)) and len(_words(self.partial)) >= 2:
                self._turn_unstable = True        # "Hey, how did-" rewritten as "Three, five.": neither can be trusted
            n_words = len(_words(text))
            grew = n_words > getattr(self, "_turn_max_words", 0)
            self._turn_max_words = max(getattr(self, "_turn_max_words", 0), n_words)
            if grew or not self._revision_only(now):
                self.last_speech = max(self.last_speech, now - PARTIAL_LAG)
            self.text_changed_at = now
            live.partial(self.id, text)
        self.partial = text
        self.p_turn = p

    def _on_commit(self, text: str) -> None:
        if self._echo_pending():
            self._expect_commits -= 1  # Scribe's echo of our end-of-turn commit
            self._fix_last_turn(text)
            return
        if self._flush_wait_until:
            self._ev("flushed", ms=round((time.monotonic() - self._flush_wait_until + FLUSH_WAIT) * 1000), text=text.strip())
            self._flush_wait_until = 0.0
        if text.strip():
            self.seg_committed.append(text.strip())
            self._turn_max_words = 0              # the next partial starts a new stretch of speech
            self.text_changed_at = time.monotonic()
        self.partial = ""

    def _on_no_commit(self, reason: str) -> None:
        """The transcriber refused or found nothing to finalise, so the echo we were waiting for is not coming.
        Without this, new words were ignored for up to 1.5 s (Gemini, review 7)."""
        if self._expect_commits > 0:
            self._expect_commits -= 1
            self._ev("no_commit", why=reason)
            if reason == "insufficient_audio_activity":
                self._fix_last_turn("")           # no speech in that audio at all: same as an empty final

    def _restore_quiet(self, voiced: int | None) -> None:
        """A sound that was dropped, with no voice behind it, must not count as the seller speaking: the
        "are you still there?" timer goes on from where it was (repeated background noise could otherwise
        postpone it for ever). `voiced` = ms of voice the detector heard in it; None without a detector."""
        before = getattr(self, "_speech_before", 0.0)
        if voiced == 0 and before and before < self.last_speech:
            self.last_speech = before

    async def _commit_turn(self) -> None:
        """Commit at the end of a turn. Scribe answers with committed_transcript ~150 ms
        later, repeating text we already took: expect it and drop it."""
        if not self.stt:
            return
        had_partial, sent_partial, sent_turn = bool(self.partial.strip()), self.partial.strip(), self._turn_text()
        if self.svad and FLUSH_ON and self._flush_key == self.vad_last and not had_partial:
            return  # this pause was already finalised and nobody has spoken since: committing silence invites phantom words
        if await self.stt.commit() is False:
            return  # too little new audio to commit (Scribe would close the session): no echo is coming
        if had_partial:
            self._expect_commits += 1
            self._expect_until = time.monotonic() + COMMIT_ECHO_WAIT
            self._sent_partial, self._sent_turn = sent_partial, sent_turn

    def _fix_last_turn(self, final: str) -> None:
        """The turn can end before Scribe's last partial arrives. Its commit echo carries the
        final wording: if that differs, correct the stored seller turn so later replies and
        the transcript have what was really said (the reply already in flight keeps its text)."""
        final, sent = final.strip(), getattr(self, "_sent_partial", "")
        if not final and sent:
            # Call 43, replayed: "Yeah." was only ever a first guess; asked for its final words the transcriber
            # answered with none. A bare word it has taken back is not a turn, if nothing has been said to it yet.
            sw0 = _words(sent)
            bare = len(sw0) <= 3 and all(w.strip("-.…,'") in BARE_ANSWER or w in BACKCHANNEL for w in sw0)
            can = bool(self.reply_task and not self.reply_task.done() and not self._reply_has_audio
                       and self.phase == "talk" and not self._cutin_hold)
            self._ev("echo_empty", was=sent, retracted=bool(bare and can and ECHO_RETRACT))
            self._sent_partial = ""
            if bare and can and ECHO_RETRACT:
                self.reply_task.cancel()
                self._drop_spec()
                old = getattr(self, "_turn_track", None)
                if old and not old.done():
                    old.cancel()
                if self.brain.messages and self.brain.messages[-1].get("role") == "user" \
                        and self.brain.messages[-1].get("content") == self._sent_turn:
                    self.brain.messages.pop()
                self._restore_quiet(0 if self.svad and self.vad_last <= getattr(self, "_speech_before", 0.0) else None)
            return
        if final and sent:
            final = _keep_false_starts(sent, final)
        if not final or not sent or _norm(final) == _norm(sent):
            return
        # Call 10: the turn ended on "Hmm. Mm, $153,000." and the commit echo came back as "Hmm. Hmm":
        # the "correction" erased the answer and Sam asked again. A final that loses every number,
        # or every real word, is worse than what we had: keep what we had.
        skip0 = FILLER_ONLY | BACKCHANNEL
        if ((re.search(r"\d", sent) and not re.search(r"\d", final))
                or ([w for w in _words(sent) if w not in skip0] and not [w for w in _words(final) if w not in skip0])):
            self._ev("correction_ignored", was=sent, now=final)
            self._sent_partial = ""
            return
        # The seller kept talking and Scribe folded the new words into this commit ("…and also" ->
        # "…and also I've got a newborn."). Those words are a NEW turn nobody has answered: without
        # this they only patched the history and Sam sat silent until the seller repeated them.
        fw, sw = final.split(), sent.split()
        # (the last word must match too: "$12,000." -> "twelve thousand dollars." is a re-spelling, not new speech)
        if len(fw) >= len(sw) + 2 and len(sw) >= 2 and [_norm(w) for w in fw[1:len(sw)]] == [_norm(w) for w in sw[1:]]:
            extra = " ".join(fw[len(sw):])
            decided = getattr(self, "_turn_decided_at", 0.0)
            can_restart = bool(self.reply_task and not self.reply_task.done() and not self._reply_has_audio
                               and self.phase == "talk" and not self._cutin_hold)
            if self.svad and decided and self.vad_last <= decided + 0.1 and can_restart:
                # Call 23: "I lose it." was said BEFORE the turn ended and only written down late. Nobody has
                # made a sound since: it is the end of the same sentence, not the seller speaking again.
                # (It was taken as an interruption, the reply was cancelled and a second turn was waited for.)
                self._ev("late_words_merged", text=extra)
            else:
                final = " ".join(fw[:len(sw)])
                self.seg_committed.append(extra)
                now = time.monotonic()
                self.text_changed_at = now
                self.last_speech = max(self.last_speech, now - PARTIAL_LAG)
                self._ev("carried_over", text=extra)
        self._ev("turn_text_corrected", was=sent, now=final)
        fixed = (self._sent_turn[: len(self._sent_turn) - len(sent)] + final).strip()
        for m in reversed(self.brain.messages):
            if m.get("role") == "user" and m.get("content") == self._sent_turn:
                m["content"] = fixed
                break
        self._sent_partial = ""
        # Call 6: "That is a curious" ended the turn; the last word arrived 0.26 s later as "accurate."
        # Sam was already answering the cut-off version (and said his own note about it aloud). If the
        # words really changed and none of his reply has been heard, answer the corrected turn instead.
        skip = FILLER_ONLY | BACKCHANNEL
        fw_, sw_ = _words(final), _words(sent)
        grew = len(fw_) > len(sw_) and fw_[:len(sw_)] == sw_   # "Yeah, that's" -> "Yeah, that's right." (got a bare "Mm-hm.")
        if ((grew or [w for w in fw_ if w not in skip] != [w for w in sw_ if w not in skip])
                and self.reply_task and not self.reply_task.done() and not self._reply_has_audio
                and self.phase == "talk" and not self._cutin_hold):
            self._ev("reply_restarted", text=fixed)
            self._last_seller_text = fixed        # the bridge, the notes and the repeat filter use the corrected turn
            self._last_seller_words = _words(fixed)
            self._echo_clip = None
            if BG_TRACKER:
                old = getattr(self, "_turn_track", None)
                if old and not old.done():
                    old.cancel()                  # it read the cut-off words: it must not land after the fix
                t = self._turn_track = asyncio.create_task(self._track(self.last_sam_text, fixed, self._turn_overlap, self._turn_asked))
                self._track_tasks.add(t)
                t.add_done_callback(self._track_tasks.discard)
            self._drop_spec()
            self.reply_task.cancel()
            self.reply_task = asyncio.create_task(self._reply(None, ""))

    @staticmethod
    def _voice_text(chunk: str) -> str:
        """What goes to the voice. With the steady voice (expressive off) no audio tag may reach it:
        the voice model would act it out, or read it aloud."""
        return chunk if expressive_mode() else TAG_RX.sub("", chunk)

    def _voice_out(self, chunk: str, first: bool) -> str:
        """The text for the voice. With tone on, the ladder plans the reply on its first chunk: Sam's
        own tag, or an eased one on the way back to normal. A tag only colours a few words, so a
        sustained tone is repeated on every sentence of the reply."""
        chunk = speakable(ACTION_SCRAP_RX.sub("", chunk))     # "$187,400" -> the words; the history keeps the digits
        on = getattr(self, "expressive", None)
        if not (expressive_mode() if on is None else on):
            return TAG_RX.sub("", chunk)
        if TONE_STYLE == "descriptive":
            if first:
                chosen, chunk = split_lead_tag(chunk)
                if not hasattr(self, "_tone"):
                    self._tone = ToneLadder(jake=getattr(self, "jake", False))
                self._rt = ReplyTone(*self._tone.plan(chosen), strip_inline=bool(getattr(self, "jake", False)))
                if self._rt.open != chosen:
                    self._ev("tone_eased", chosen=chosen, voiced=self._rt.open, hold=self._rt.hold)
            rt = getattr(self, "_rt", None)
            return rt.voice(chunk, first) if rt else chunk
        if first:
            chosen, chunk = split_lead_tag(chunk)
            if not hasattr(self, "_tone"):
                self._tone = ToneLadder()
            self._reply_tone = self._tone.next(chosen)
            if self._reply_tone[0] != chosen:
                self._ev("tone_eased", chosen=chosen, voiced=self._reply_tone[0])
        tag, every = getattr(self, "_reply_tone", (None, False))
        if not tag:
            return chunk
        if every and TAG_EVERY_SENTENCE:
            return tag_sentences(chunk, tag)
        return f"[{tag}] {chunk}" if first else chunk

    def _note(self) -> str:
        n = self.checklist.note()
        if self.badline_uses:
            n += f"\nBad-line moves used: {self.badline_uses} of 3." + (" Do not use it again." if self.badline_uses >= 3 else "")
        recent = [] if self.jake else [o for o in self._openers[-4:] if o]   # Jake's openers are the script's
        if recent:
            n += ("\nYour recent replies opened with: " + ", ".join(f'"{o}"' for o in dict.fromkeys(recent))
                  + ". Do NOT open this reply with any of those. Best: no acknowledgement word at all, start with the content.")
        cut = getattr(self, "_cut_line", None)
        if cut:
            tail = " ".join(cut["heard"].split()[-14:])
            n += ("\nCUT OFF: the seller spoke over your last line. They heard it up to: \"…" + tail + "\". Not yet said: \""
                  + cut["rest"] + "\". If what they said needs an answer (a question, an objection, new information, "
                  "or the answer to what you were asking), deal with that as the rules say. If it does not (\"mm-hmm\", "
                  "\"okay\", \"you're welcome\", or words that make no sense as a reply), your whole reply is the part not "
                  "yet said, word for word, starting at its first word, with nothing in front. Either way, never say again "
                  "the part they already heard. For this one reply this comes before the POINTER.")
        return n

    def _turn_text(self) -> str:
        return " ".join([*self.seg_committed, self.partial]).strip()

    def _reset_turn(self) -> None:
        self.seg_committed = []
        self.partial = ""
        self.p_turn = None
        self._turn_max_words = 0
        self._mono_armed_at = 0.0
        self._mono_next_check = 0.0
        self._turn_level = -120.0
        self._turn_unstable = False
        self._turn_voice_ms = 0

    # ----------------------------------------------------------------- the tick
    async def _tick(self) -> None:
        try:
            while not self.ended.is_set():
                await asyncio.sleep(0.03)
                await self._step()
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("tick crashed")
            await self._shutdown("error")

    async def _step(self) -> None:
        now = time.monotonic()
        if now - self.t_start > MAX_CALL_SECS:
            await self._shutdown("max_duration")
            return
        text = self._turn_text()
        silence = now - self.last_speech if self.last_speech else 999.0
        sam_busy = (self.reply_task and not self.reply_task.done()) or (self.playout and self.playout.speaking)

        if self.phase == "waiting_hello":
            await self._step_waiting_hello(now, text, silence, bool(sam_busy))
            return
        if self.phase != "talk":
            return
        await self._early_finalise(now)
        # OpenAI judge: one question per version of the seller's words, once they have sat still for
        # 0.15 s. While Sam talks it scores "real interruption?" (used for lone words); otherwise
        # "finished?" (logged for comparison only).
        key = _norm(text)
        if (text and key != self._judged_key and judge.enabled()
                and self.text_changed_at and now - self.text_changed_at >= 0.15):
            self._judged_key = key
            if sam_busy:
                self._shadow("interrupt", {"interrupt": judge.Q_INTERRUPT}, text)
            else:
                self._shadow("turn", {"finished": judge.Q_FINISHED}, text)

        if sam_busy:
            if not self._was_busy:
                self._under_sam_voice = 0.0
            self._was_busy = True
            self._check_pause(now, text)
            await self._check_barge_in(now, text)
            return
        if self._paused_at or self._ducked_at:  # the line ended while held or quiet (nothing left to resume)
            self._paused_at = self._ducked_at = 0.0
            if self.playout:
                self.playout.resume()
        if self._was_busy and self._unanswered_at:
            self._was_busy = False  # he never made a sound: these words are the seller still talking
        if self._was_busy:  # Sam has just finished speaking
            self._was_busy = False
            if self._cutin_hold:
                # What the seller said under the cut-in line was the rant carrying on: drop it,
                # so their answer to Sam's question starts clean.
                self._cutin_hold = False
                self.barge_hold_until = 0
                await self._commit_turn()
                self._reset_turn()
                return
            ws0 = _words(text)
            early, self._early_answer = self._early_answer, False
            if early:
                ws0 = []                             # their answer to his question: none of the under-his-voice filters apply
            if ws0 and len(ws0) <= 2 and all(len(w) == 1 for w in ws0):
                # a stray letter heard under Sam's own voice ("S"): noise, not a turn.
                self._ev("echo_dropped", text=text)
                await self._commit_turn()
                self._reset_turn()
                return
            if ws0 and len(ws0) <= 3 and self._last_seller_words[-len(ws0):] == ws0:
                # the seller's previous answer coming round again ("Nothing." after "Yeah. Nothing."):
                # the transcriber repeating itself, not a reply to the question Sam just asked
                self._ev("repeat_dropped", text=text)
                await self._commit_turn()
                self._reset_turn()
                return
            jp = self._interrupt_p.get(_norm(text))
            heard = bool(self.svad and self._under_sam_voice >= 0.15)
            if (len(ws0) == 1 and not re.search(r"[\d-]", text.strip(" -.…"))
                    and (not heard or (jp is not None and jp < JUDGE_INTERRUPT_MIN))):
                # ONE word picked up while Sam was still talking. On calls 3-5 these were his own voice
                # echoing back ("Hi.", "Nothing.", "No.") and he answered them, once saving a declined
                # price the seller never gave. With the voice detector running, a lone word is kept only
                # if a voice was really heard under Sam (a quick "No." over his last word); without it,
                # a lone word under Sam is never a turn. A real answer given after he stops is unaffected.
                # Call 7: a stray "Ugh." WAS a real sound, so it was kept and Sam answered it ("Sounds like
                # that's a headache"). The OpenAI judge had scored it 0.07 as an interruption: when its
                # verdict is in, a lone word is kept only if it is a real one.
                self._ev("under_sam_dropped", text=text, why="judge" if heard else "no_voice", p=jp)
                await self._commit_turn()
                self._reset_turn()
                return
            if text:
                # Words heard while Sam was talking ("uh", "I had-") are usually the start of
                # an answer. Give the full pause from NOW; ending the turn the instant Sam
                # stopped made him answer half a sentence and talk over the rest.
                self.last_speech = max(self.last_speech, now)
                self.text_changed_at = now  # or the "no new words for a while" rule ends the turn at once
                self._after_sam_at = now
                silence = 0.0
        if not text:
            if self._unanswered_at and now - self._unanswered_at >= 1.5 and not self._voice_now(now):
                # the seller's sound that stopped Sam's reply came to nothing: answer the turn still waiting
                self._unanswered_at = 0.0
                self._ev("reply_resumed")
                self._wait_anchor = time.monotonic() - WAIT_SOUND_SHIFT   # a fresh wait, not the old turn's
                self.reply_task = asyncio.create_task(self._reply(None, ""))
                return
            if (self._interrupted_at and now - self._interrupted_at >= INTERRUPT_RECOVER and now - self.vad_last >= INTERRUPT_RECOVER
                    and not self._voice_now(now) and not (self.reply_task and not self.reply_task.done())
                    and not (self.playout and self.playout.speaking) and not self._closing_pending):
                # Call 47: "Hello." cut Jake's question, was dropped as a stray word, and both sides waited 7 s.
                rest = ((getattr(self, "_cut_line", None) or {}).get("rest") or "").strip()
                self._interrupted_at = self._open_wait_at = 0.0
                self.idle_since = 0.0
                self._ev("interrupt_recovered", rest=rest[:120])
                self.brain.add_user("[SYSTEM: the seller made a short sound that stopped your line and has said nothing since. "
                                    "They are waiting for you. Say \"I'm here.\" and then "
                                    + (f"the rest of your line in the same words: \"{rest}\"" if rest else
                                       "your last question again in the same words")
                                    + ". Nothing else: no apology, no new question. For this one reply this comes before the POINTER.]")
                self._wait_anchor = 0.0
                self.reply_task = asyncio.create_task(self._reply(None, ""))
                return
            if self._transfer_task and not self._transfer_task.done():
                return                 # the specialist's phone is ringing: no "are you still there?" over it (call 39)
            if (self._lead_in and self.idle_since and now - self.idle_since >= LEAD_IN_FOLLOWUP
                    and silence >= LEAD_IN_FOLLOWUP and not self._voice_now(now)):
                # Call 38: "So let me just get the basics straight real quick." and then 9 s of both sides waiting.
                self._lead_in = False
                self.idle_since = 0.0
                self._ev("lead_in_followup")
                self.brain.add_user("[SYSTEM: your last line was a lead-in with no question, so the seller has nothing to "
                                    "answer and is waiting for you. Go straight on now with your next script line, as if "
                                    "you never paused. Do not repeat the lead-in, do not apologise, do not mention the pause.]")
                self._wait_anchor = 0.0              # Jake starts this one himself: no seller turn to count from
                self.reply_task = asyncio.create_task(self._reply(None, ""))
                return
            if (self._open_wait_at and now - self._open_wait_at >= OPEN_WAIT and silence >= OPEN_WAIT
                    and not self._voice_now(now) and not (self.reply_task and not self.reply_task.done())):
                self._open_wait_at = 0.0
                self.idle_since = 0.0
                self._ev("open_question_again")
                again, self._ask_again_note = self._ask_again_note, ""
                self.brain.add_user(again or
                                    "[SYSTEM: after your open question the seller only made a listening sound (\"yeah\", \"okay\") "
                                    "and has said nothing since. That is not an answer and you do not have one yet. Ask the "
                                    "same question again in a few fresh words, and nothing else. For this one reply this "
                                    "comes before the POINTER.]")
                self._wait_anchor = 0.0
                self.reply_task = asyncio.create_task(self._reply(None, ""))
                return
            if (self._ack_only and self.idle_since and now - self.idle_since >= ACK_FOLLOWUP
                    and silence >= ACK_FOLLOWUP and not self._voice_now(now)):
                # Call 7: Sam answered "…on the property, so" with "Mm-hm." and both sides waited 7 s.
                self._ack_only = False
                self.idle_since = 0.0
                self._ev("ack_followup")
                self.brain.add_user("[SYSTEM: you only made a listening noise and the seller has stayed quiet for "
                                    "3 seconds: they are waiting for you. Pick it back up now. In a few words reflect "
                                    "what they last said, then ask the next script question.]")
                self._wait_anchor = 0.0              # Sam starts this one himself: no seller turn to count from
                self.reply_task = asyncio.create_task(self._reply(None, ""))
                return
            if (self.idle_since and now - self.idle_since >= SILENCE_NUDGE and silence >= SILENCE_NUDGE
                    and not self._echo_pending()):
                await self._nudge()
            return

        # Seller holds the floor: monologue watch.
        floor = now - self.floor_start if self.floor_start else 0.0
        if silence < MICRO_PAUSE and floor >= self.rant_first_secs:
            await self._watch_monologue(now, floor, text)
            return
        if self._mono_armed_at and silence >= MICRO_PAUSE:
            await self._end_turn(text, cutin=True, floor=floor)
            return

        # Speculative draft (thrown away the moment the seller keeps talking).
        p = self.p_turn
        if p is None:  # no turn signal on this partial: fall back to punctuation
            p = 0.7 if text.rstrip().endswith((".", "?", "!")) else 0.4
        if self.spec and self.spec["key"] != _norm(text):
            self._drop_spec()
        last = (_words(text) or [""])[-1]
        # Still spelling an email: letters given, no "@" / "at" yet, and Sam had asked for the email.
        # (Applied to every spelled word it added ~2 s to each name correction on call 4.)
        spelling = ("email" in self.last_sam_text.lower() and "@" not in text
                    and not re.search(r"\bat\b", text, re.I) and bool(SPELLING_RX.search(text)))
        trailing = _open_ended(text) or text.rstrip().endswith((",", "-", "…")) or spelling
        pre_fits = bool(self.pre_draft) and is_plain_yes(text)   # the first reply is already written
        if silence >= SPEC_START_SILENCE and p >= SPEC_START_P and not trailing and not self.spec and not pre_fits:
            self._start_spec(text)
        # End-of-turn decision.
        need = COMMIT_HIGH[1] if p >= COMMIT_HIGH[0] else COMMIT_MID[1] if p >= COMMIT_MID[0] else COMMIT_LOW
        if trailing:
            need = max(need, CONTINUATION_HOLD)
        if _is_backchannel(text) and not _asked_yes_no(self.last_sam_text):
            need = max(need, COMMIT_LOW)  # a bare "yeah." after a statement: they may go on
        stalled = bool(self.text_changed_at) and now - self.text_changed_at >= STALL_END
        ws = _words(text)
        filler_only = bool(ws) and all(w.strip("-.…,") in FILLER_ONLY for w in ws)
        # The "finished" score belongs to the last pause the voice detector heard. Words with no voice behind
        # them (call 43's "Yeah.") got the score left over from "Seven." and ended the turn on the spot.
        st = self._smart_turn(now) if (not self.svad or self._turn_voice_ms > 0) else None
        if st is not None and not trailing and not filler_only:
            if st >= ST_DONE:
                need = min(need, ST_FAST)   # the voice says "finished": don't sit through the full wait
            elif st <= ST_OPEN and len(ws) >= 3:
                need = max(need, ST_HOLD)   # the voice says "more coming"
        if self._after_sam_at and now - self._after_sam_at < 1.0:
            # Call 6: "Gross." (the first word of an answer, misheard under Sam's last words) ended the
            # turn 0.2 s after he stopped. Words caught under Sam are a start, not a finished answer.
            need = max(need, COMMIT_MID[1])
        if filler_only:
            need, stalled = HARD_CAP, False  # a bare "uh…" is someone about to speak, not an answer
        if self._flush_wait_until and now < self._flush_wait_until:
            return  # the final words for this pause are on their way: decide on those
        if silence >= min(need, HARD_CAP) or stalled:
            await self._end_turn(text)

    async def _early_finalise(self, now: float) -> None:
        """Once per pause, 0.25 s after the voice stops, ask the transcriber for the final words so far."""
        if not (self.svad and FLUSH_ON and self.stt and self.vad_last) or self._flush_key == self.vad_last:
            return
        quiet = now - self.vad_last
        if self._voice_now(now) or quiet < FLUSH_AT or self._echo_pending():
            return
        text = self._turn_text()
        ws = _words(text)
        st = self._smart_turn(now)
        if st is None and self.smart_turn and quiet < FLUSH_ST_WAIT:
            return  # the sound judge answers in ~0.15 s: let it have a say
        open_ = bool(ws) and (_open_ended(text) or text.rstrip().endswith((",", "-", "…"))
                              or all(w.strip("-.…,") in FILLER_ONLY for w in ws))
        if (open_ or (st is not None and st <= ST_OPEN)) and quiet < FLUSH_OPEN_AT:
            return
        self._flush_key = self.vad_last
        if not self.partial.strip() and self.vad_last - self.speech_onset < 0.4:
            return  # a short sound with no words: finalising it only invites a phantom word
        if await self.stt.commit() is not False:   # False: too little new audio, Scribe would drop the session
            self._flush_wait_until = now + FLUSH_WAIT

    def _smart_turn(self, now: float) -> float | None:
        """P(the seller has finished), judged from the sound of the last 8 s. Runs once per pause,
        off the event loop; returns None until the answer for THIS pause is in."""
        if not self.smart_turn or not self.vad_last:
            return None
        if self._st_key == self.vad_last:
            return self._st_p
        if now - self.vad_last >= ST_RUN_AT and not (self._st_task and not self._st_task.done()):
            key, audio, t0 = self.vad_last, bytes(self._tail), now

            async def run():
                try:
                    p = await asyncio.to_thread(self.smart_turn.complete_prob, audio)
                except Exception as e:  # noqa: BLE001
                    log.warning("smart turn failed: %s", e)
                    return
                self._st_key, self._st_p = key, p
                self._ev("smart_turn", p=round(p, 2), ms=round((time.monotonic() - t0) * 1000))

            self._st_task = asyncio.create_task(run())
        return None

    def _voice_now(self, now: float) -> bool:
        """The detector hears a voice right now (and its answer is fresh, not left over from a stalled stream)."""
        return self.vad_speech and now - self.vad_last < 0.15

    def _check_pause(self, now: float, text: str) -> None:
        """Seller's voice while Sam talks: hold his line at once, then find out what it was."""
        if not self.svad or not PAUSE_ON or not self.playout:
            return
        protected = now - self.reply_started < BARGE_IGNORE_START or now < self.barge_hold_until
        quiet = now - self.vad_last
        if not self._paused_at and self._ducked_at:
            # Talking on at a lower level. Back to full once the sound is over; hold the line only if
            # the voice keeps going and there are still no words that say what it is.
            back = None
            if protected:
                back = "protected"
            elif not self._voice_now(now) and quiet >= DUCK_BACK_AFTER:
                back = "listening" if _is_listening(text) else "no_words"
            elif now - self._ducked_at >= PAUSE_MAX:
                back = "timeout"
            if back:
                self.playout.unduck()
                self._ev("talked_through", why=back, ms=round((now - self._ducked_at) * 1000), text=text)
                self._ducked_at = 0.0
            elif (not _is_listening(text) and self._voice_now(now) and now - self.speech_onset >= HOLD_AFTER
                  and self.playout.speaking):
                self.playout.pause()
                self._paused_at = now
                self._ev("paused", voice_ms=round((now - self.speech_onset) * 1000), after_duck=True)
            return
        if not self._paused_at:
            if (not protected and self._voice_now(now) and now - self.speech_onset >= PAUSE_AFTER
                    and self.speech_onset != self._pause_onset and self.playout.speaking):
                self._pause_onset = self.speech_onset   # one hold per burst of voice: no pause/resume flicker
                if DUCK_ON:
                    self.playout.duck()
                    self._ducked_at = now
                    self._ev("ducked", voice_ms=round((now - self.speech_onset) * 1000))
                else:
                    self.playout.pause()
                    self._paused_at = now
                    self._ev("paused", voice_ms=round((now - self.speech_onset) * 1000))
            return
        why = None
        if protected:
            why = "protected"
        elif _is_listening(text) and quiet >= 0.3:
            why = "backchannel"           # "mm-hmm", "yeah", "you're welcome": they are listening, not interrupting
        elif not self._voice_now(now) and quiet >= RESUME_AFTER:
            why = "no_words"              # a cough, a noise, a word too short to matter
        elif now - self._paused_at >= PAUSE_MAX:
            why = "timeout"
        if why:
            self.playout.resume()
            self._ev("resumed", why=why, held_ms=round((now - self._paused_at) * 1000), text=text)
            self._paused_at = self._ducked_at = 0.0

    async def _nudge(self) -> None:
        """The seller has said nothing since Sam's last line."""
        self.nudges += 1
        self.idle_since = 0.0
        if self.nudges > 3:
            self.outcome = {"outcome": "other", "reason": "seller went silent"}
            await self._shutdown("no_response")
            return
        self._ev("silence_nudge", n=self.nudges)
        self.brain.add_user(f"[SYSTEM: silence for {int(SILENCE_NUDGE)} seconds ({self.nudges} of 3)]")
        self._wait_anchor = 0.0                      # Sam starts this one himself: no seller turn to count from
        self.reply_task = asyncio.create_task(self._reply(None, ""))

    async def _step_waiting_hello(self, now: float, text: str, silence: float, busy: bool) -> None:
        stalled = bool(self.text_changed_at) and now - self.text_changed_at >= 1.2
        if text and (silence >= 0.45 or stalled):
            heard_ms = self._turn_voice_ms
            await self._commit_turn()
            self._reset_turn()
            if self.svad and heard_ms < PICKUP_VOICE_MS and not VOICEMAIL_RX.search(text) and not SCREENING_RX.search(text):
                # Call 47: the line produced "Mike." 0.3 s after connecting, with no voice on it, and the opener was
                # said to nobody. Words at pickup count only when the voice detector heard someone.
                self._ev("pickup_noise", text=text, voice_ms=heard_ms)
                return
            self._ev("pickup_speech", text=text)
            if VOICEMAIL_RX.search(text):
                self.outcome = {"outcome": "voicemail", "reason": text[:120]}
                await self._shutdown("voicemail")
                return
            self.phase = "talk"
            if SCREENING_RX.search(text):
                await self._play_fixed("screening")
                self.brain.add_user(f"[SYSTEM: a call-screening assistant answered: \"{text}\". You gave your name and reason. Wait for the real person.]")
                self.brain.add_assistant(self._fixed_text("screening"))
                self.phase = "waiting_hello"
                return
            # Real person: the opener starts instantly from the pre-rendered clip.
            self.brain.add_user(f"[SYSTEM: the person answered and said: \"{text}\"]")
            await self._play_fixed("opener")
            self.brain.add_assistant(self.opener_text)
            self.last_sam_text = self.opener_text
            if PRE_DRAFT:
                self._start_spec(PRE_DRAFT_TEXT, pre=True)
            return
        # Still ringing inside the call audio: nobody is there to hear "Hello?". Count the quiet from
        # the point the ringing is known to have stopped (one full gap after the last tone).
        base = self.connected_at if not self.ring_last else max(self.connected_at, self.ring_last + RING_GAP_MAX - HELLO_AFTER)
        idle = now - base
        if not text and not busy and silence >= 1.0:  # (a pickup click must not disable this)
            if idle >= HELLO_AFTER * (self.hellos + 1) and self.hellos < 2:
                self.hellos += 1
                await self._play_fixed("hello")
            elif idle >= NO_ANSWER_GIVEUP:
                self.outcome = {"outcome": "no_answer", "reason": "nobody spoke"}
                await self._shutdown("no_speech")

    def _fixed_text(self, key: str) -> str:
        return {"opener": getattr(self, "opener_text", ""), "hello": "Hello?"}.get(
            key, "Hi, this is Jake." if getattr(self, "jake", False) else "Hi, it's Sam with Auction-Proof.")

    async def _play_fixed(self, key: str) -> None:
        if not self.pre.get(key) and self._prep_task and not self._prep_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._prep_task), 2.0)
            except asyncio.TimeoutError:
                pass
        audio = self.pre.get(key)
        if audio and self.playout:
            self.reply_turn += 1
            rec_at = self._rec_at()
            self.playout.enqueue(audio, mark=f"fx{self.reply_turn}")
            self._ev("sam", text=self._fixed_text(key), fixed=key, rec_at=rec_at)
            return
        # not rendered in time: speak it live
        await self._speak_text(self._fixed_text(key))

    # --------------------------------------------------------------- monologue
    async def _watch_monologue(self, now: float, floor: float, text: str) -> None:
        """The seller has talked nonstop for RANT_CHECK_SECS: ask ONE small model whether
        to cut in (off-topic and not sensitive). If not, look again every 20 s."""
        if self._mono_armed_at:
            if now - self._mono_armed_at >= MONO_WAIT_PAUSE:
                await self._end_turn(text, cutin=True, floor=floor)  # no pause came: talk over
            return
        if now >= self._mono_next_check and not (self._judge_task and not self._judge_task.done()):
            self._mono_next_check = now + RANT_RECHECK_SECS
            self._judge_task = asyncio.create_task(self._judge(text, floor))
        # Keep Scribe healthy on long speech: commit at a breath once the segment is long.
        if self.stt and len(self.partial) > 400 and not self.vad_speech:
            await self.stt.commit()

    async def _judge(self, text: str, floor: float) -> None:
        self._shadow("rant", {"offtopic": judge.Q_OFFTOPIC, "sensitive": judge.Q_SENSITIVE}, text)
        v = await judge_monologue(self.brain.client, self.judge_model, self.last_sam_text, text,
                                  elapsed=floor, general_after=self.rant_check_secs)
        self._ev("rant_check", floor=round(floor, 1), verdict=v)
        reason = (v or {}).get("reason") or "offtopic"
        early_ok = reason in ("scale", "condition")   # the two cases Oscar wants cut short at 15-20 s
        if (v and v.get("interrupt") and not v.get("sensitive") and (early_ok or floor >= self.rant_check_secs)
                and self.phase == "talk" and self._turn_text()):
            self.rant_gist = v.get("gist") or ""
            self.rant_reason = reason
            self._mono_armed_at = time.monotonic()

    # -------------------------------------------------------------- barge-in
    async def _check_barge_in(self, now: float, text: str) -> None:
        if not text or not self.playout:
            return
        if now - self.reply_started < BARGE_IGNORE_START or now < self.barge_hold_until:
            return
        if _is_listening(text):
            return
        words = _words(text)
        sam_words = " ".join(_words(self.reply_text))
        if len(words) >= 3 and " ".join(words) in sam_words:
            return  # our own voice echoing back
        real = [w for w in words if w not in BACKCHANNEL and len(w) > 1 and not NOISE_RX.match(w)]  # a lone letter or a hiss is noise
        long_burst = ((self._voice_now(now) if self.svad else self.vad_speech)
                      and (now - self.speech_onset) * 1000 >= BARGE_LONG_WORD_MS)
        if self._paused_at or self._ducked_at:
            long_burst = True   # already giving way on 0.4 s of real voice: one real word settles it
        pre_audio = bool(self.reply_task and not self.reply_task.done() and not self._reply_has_audio
                         and not self._cutin_hold)
        starter = len(words) == 1 and words[0].strip("-'") in STARTERS and not text.rstrip().endswith("?")
        if len(real) >= 2 or (len(real) >= 1 and (long_burst or (pre_audio and not starter))):
            await self._barge_in(text)

    async def _barge_in(self, text: str) -> None:
        # Call 7: "That's why." / "Foundation." came just as Sam was about to answer. His reply was
        # cancelled, the words were then thrown away as noise under his voice (he had not made a sound),
        # and nobody had the turn for 11 s. Before any audio, new words are the seller still talking:
        # keep them, and the turn already sent stays in the history for the next reply to answer.
        pre_audio = bool(self.reply_task and not self.reply_task.done() and not self._reply_has_audio
                         and not self._cutin_hold)
        self._ev("barge_in", text=text, sam_partial=self.reply_text, held=bool(self._paused_at), pre_audio=pre_audio)
        if pre_audio:
            self._was_busy = False
            self._unanswered_at = time.monotonic()
        else:
            self._interrupted_at = time.monotonic()
        self._paused_at = self._ducked_at = 0.0
        if self._closing_pending:                    # the goodbye was never heard: the call is not ending
            self._closing_pending = False
            self._ending_outcome = None
            self._ev("goodbye_cancelled", text=text)
        self.barge_hold_until = time.monotonic() + 0.4  # the cancelled reply is "busy" for a tick: no double fire
        self._drop_spec()
        if self.reply_task and not self.reply_task.done():
            self.reply_task.cancel()
        full, prev = self.reply_text, getattr(self, "_cut_line", None)
        heard = await self._cut_playout()
        if heard is not None:
            self.brain.add_assistant(heard + ("…" if heard else ""))
            self.last_sam_text = heard
            cut = _cut_split(full, heard)
            if prev and _continues(prev, full):          # cut off again while finishing a cut-off line
                cut = {"heard": (prev["heard"] + " " + (cut["heard"] if cut else "")).strip(),
                       "rest": cut["rest"] if cut else TAG_RX.sub("", full).strip()}
            self._cut_line = cut
            if cut:
                self._ev("cut_line", heard=cut["heard"][-120:], rest=cut["rest"][:160])
        self.reply_text = ""

    async def _cut_playout(self) -> str | None:
        """Clear queued audio; return the part of the current reply the seller heard."""
        if not self.playout:
            return None
        await self.playout.fade_out()       # trail off, never a cut mid-word
        await self.playout.clear()
        if not self.reply_text:
            return None
        heard_bytes = 0
        for label, nbytes in self.reply_marks:
            if label in self.playout.heard:
                heard_bytes = max(heard_bytes, nbytes)
        # The model writes faster than the voice speaks, so text length at "audio arrived"
        # overstates what was heard. Estimate from the seconds of audio actually played.
        heard_chars = min(len(self.reply_text), int(heard_bytes / 8000 * CHARS_PER_SEC))
        h = re.sub(r"\[[^\]]*$", "", self.reply_text[:heard_chars])  # never leave half an audio tag
        return h.rsplit(" ", 1)[0] if heard_chars < len(self.reply_text) and " " in h else h

    # ------------------------------------------------------------- speculation
    def _start_spec(self, text: str, pre: bool = False) -> None:
        q: asyncio.Queue = asyncio.Queue()
        res = TurnResult()
        note = self._note()

        async def run():
            try:
                async for d in self.brain.stream_reply(text, note, res):
                    q.put_nowait(d)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("draft failed: %s", e)
                res.stop_reason = "error"
            finally:
                q.put_nowait(None)

        d = {"key": _norm(text), "task": asyncio.create_task(run()), "q": q, "res": res, "note": note}
        if pre:
            self.pre_draft = d
            self._ev("pre_draft_start", text=text)
            return
        self.spec = d
        self._ev("spec_start", text=text)

    def _drop_spec(self) -> None:
        if self.spec:
            self.spec["task"].cancel()
            self.spec = None

    def _drop_pre_draft(self) -> None:
        if self.pre_draft:
            self.pre_draft["task"].cancel()
            self.pre_draft = None

    # --------------------------------------------------------------- the reply
    def _said_before_the_line(self, prev_decided: float, now: float) -> bool:
        """Every sound the seller made in this turn was over before Sam's last line could be heard, so the words
        are the tail of their previous answer, not a reply to the question that line asked."""
        p = self.playout
        if not (EARLY_WORDS_ON and self.svad and self.vad_last and p):
            return False
        started = self.reply_started
        if not started or started <= prev_decided:          # not the line that answered the previous turn
            return False
        if p.speaking or self._voice_now(now):
            return False
        return (self.vad_last <= started + EARLY_WORDS and p.last_voice_frame_at - started >= EARLY_WORDS_MIN_LINE
                and "?" in (self.last_sam_text or ""))

    async def _end_turn(self, text: str, *, cutin: bool = False, floor: float = 0.0) -> None:
        prev_decided = getattr(self, "_turn_decided_at", 0.0)
        early = not cutin and bool(text.strip()) and self._said_before_the_line(prev_decided, time.monotonic())
        self._turn_decided_at = time.monotonic()
        # Review 2026-12-19: counting the slow-reply steps straight from the last sound made them already
        # due when a turn was held 2+ s or Sam followed up after a pause ("Okaaay…" before on-time replies,
        # even a false time-out). Anchor: the last sound, but never earlier than this decision minus the
        # normal decision time. A restarted reply reuses it; it is cleared when Sam is heard.
        anchor = max(self.vad_last if self.svad else 0.0, self._turn_decided_at - WAIT_SOUND_SHIFT)
        level, usual, unstable = self._turn_level, self._seller_usual_db(), self._turn_unstable
        voiced = self._turn_voice_ms if self.svad else None
        await self._commit_turn()
        self._reset_turn()
        nw = _words(text)
        if nw and not cutin and all(NOISE_RX.match(w) for w in nw):
            self._ev("noise_dropped", text=text)     # a hiss or a breath written down as a word
            self._drop_spec()
            self._restore_quiet(voiced)
            return
        bare_all = bool(nw) and len(nw) <= 3 and all(w.strip("-.…,'") in BARE_ANSWER or w in BACKCHANNEL for w in nw)
        faint = usual is not None and -119 < level < usual - FAINT_DB
        if FAINT_DB > 0 and not cutin and bare_all and (faint or (voiced == 0 and -119 < level)):
            # someone else in the room, a TV, a breath: far quieter than this seller has spoken all call, or
            # words written down while the voice detector heard nobody at all
            self._ev("faint_dropped", text=text, level=round(level), usual=usual and round(usual), voiced_ms=voiced)
            self._drop_spec()
            self._restore_quiet(voiced)
            return
        if early:
            # Call 46: "You got it." (about the email just spelled back) ended half a second before "Is there anything
            # that would stop you…?" was audible, and was taken as the answer to it. No reply: wait for the real
            # answer, and tell that reply what was said.
            self._ev("said_before_question", text=text, before_s=round(self.reply_started - self.vad_last, 2))
            self._next_note += (f"\n[SYSTEM: just before your last line the seller also said \"{text.strip()}\". It belongs "
                                "to their previous answer. It is not an answer to your last question.]")
            self._sent_partial = ""                  # its final wording is not a correction to any accepted turn
            self._turn_decided_at = prev_decided
            self._open_wait_at = time.monotonic()
            self._ask_again_note = ("[SYSTEM: the seller has not answered your last question: what they said just before it "
                                    "was about the earlier one, and they have been quiet since. Ask the same question again "
                                    "in a few fresh words, and nothing else. For this one reply this comes before the POINTER.]")
            self._drop_spec()
            return
        if level > -119 and len([w for w in nw if w not in BACKCHANNEL and w not in FILLER_ONLY]) >= 2:
            self._seller_levels.append(level)
        if (self.jake and OPEN_WAIT > 0 and not cutin and nw and len(nw) <= 3 and self._open_waits < 1
                and all(w.strip("-.…,'") in OPEN_ACK for w in nw) and jk.asks_open(self.last_sam_text)):
            self._open_waits += 1
            self._open_wait_at = time.monotonic()
            self._ev("ack_not_answer", text=text, asked=self.last_sam_text[-60:])
            self._drop_spec()
            return
        self._open_wait_at, self._ask_again_note = 0.0, ""
        if not jk.asks_open(self.last_sam_text):
            self._open_waits = 0
        cut = getattr(self, "_cut_line", None)
        self._turn_overlap = bool(cut) or bool(self._paused_at or self._ducked_at) or unstable
        self._turn_asked = (self.last_sam_text or "") + " " + (cut["rest"] if cut else "")
        self._wait_anchor = anchor                   # only a turn that gets a reply starts the clock
        self.floor_start = 0.0
        self.nudges = 0
        self._unanswered_at = self._interrupted_at = 0.0
        self._last_seller_text = text
        self._ack_only = False
        self._lead_in = False
        self.checklist.turn_done()
        user = text
        note_extra, self._next_note = self._next_note, ""
        bare = _words(text)
        if not cutin and bare and len(bare) <= 3 and all(w.strip("-.…,'") in BARE_ANSWER for w in bare):
            self._short_streak += 1
        elif not cutin:
            self._short_streak = 0
        self._short_cooldown = max(0, self._short_cooldown - 1)
        if self._short_streak >= SHORT_STREAK and not self._short_cooldown and not cutin and not self.jake:
            self._short_cooldown = 10
            self._ev("short_answers", streak=self._short_streak)
            note_extra = (f"\n[SYSTEM: the seller's last {self._short_streak} answers were bare one-word replies (yeah / no / mm-hm). "
                          "If your recent questions were open ones, call it out kindly in this reply, never accusing, e.g. "
                          "\"I might be way off here… but I get the feeling this might not be the best moment, or something about "
                          "this isn't sitting right. What's on your mind?\" Then stop and listen. If they were plain yes/no "
                          "questions, ignore this note and make your next question an open one.]")
        if cutin:
            self.cutins += 1
            name = (self.lead.vars.get("seller_first_name") or "").strip()
            why = {"scale": "You asked for the 1-10 number and the seller is describing the house instead of giving one. ",
                   "condition": "The seller is going into house-condition detail at the wrong point of the call. "}.get(
                       self.rant_reason, "")
            how = {"scale": "Under ~15 words: tell them you've got all that noted, then ask for THEIR one number, one to ten. "
                            "Never suggest or offer a number or a range.]",
                   "condition": "Under ~18 words: tell them you've noted it and the specialist will go over the condition with them, "
                                "then ask the next unanswered script question.]"}.get(self.rant_reason)
            note_extra = (f"\n[SYSTEM: the seller has been talking for about {int(floor)} seconds without answering. {why}"
                          f"You are cutting in NOW (cut-in #{self.cutins}). "
                          + (f"\"{name}…\" has ALREADY been said to get their attention; do not say the name again. " if name and "name" in self.pre else "")
                          + (f"The useful part of what they said: {self.rant_gist}. " if self.rant_gist else "")
                          + (how or "Under ~15 words: briefly restate the useful part (or a soft acknowledgement), then ONE "
                             "closed question: the next unanswered script question, phrased yes/no or as two choices. "
                             "On a repeat cut-in you may use the bad-line move instead (never if sensitive).]"))
            if self.jake:   # the script has its own line for this, said whole
                note_extra = (f"\n[SYSTEM: the seller has been talking for about {int(floor)} seconds. You are cutting in NOW. "
                              "Say the script's interrupt line, word for word, starting \"Hey [First Name], if I may interrupt you "
                              "for a second…\", and nothing else.]")
            if name and "name" in self.pre and self.playout:
                self.playout.enqueue(self.pre["name"])  # instant attention-getter while Sonnet writes the line
                self._ev("sam", text=f"{name}…", fixed="name")
            self.barge_hold_until = time.monotonic() + CUTIN_HOLD  # deliver the whole cut-in line: yielding at once sounded like a glitch
            self._cutin_hold = True
            self._drop_spec()
            self.rant_gist = ""
            self.rant_reason = ""
        self._seller_turns = getattr(self, "_seller_turns", 0) + 1
        self._ev("seller", text=text, cutin=cutin)
        self._last_seller_words = _words(text)
        spec = self.spec if self.spec and self.spec["key"] == _norm(text) and not note_extra else None
        if spec and getattr(spec["res"], "stop_reason", None) == "error":
            self._drop_spec()                # the draft's request failed: ask again, don't recover
            spec = None
        pre = self.pre_draft
        self.pre_draft = None        # only ever for the first answer after the opener
        used_pre = False
        if pre and not spec and not note_extra and not cutin and is_plain_yes(text) and pre["res"].stop_reason != "error":
            self._drop_spec()
            spec, used_pre = pre, True
        elif pre:
            pre["task"].cancel()
        if not spec:
            self._drop_spec()
        self.spec = None
        self._ev("draft", used=bool(spec), **({"pre": True} if used_pre else {}))
        self._echo_clip, self._echo_said = None, ""
        # Jake's script: the seller's answer is said back only where the script writes it
        et = echo_bridge_text(text) if (ECHO_BRIDGE and not cutin and not note_extra and not self.jake) else ""
        tone = getattr(self, "_tone", None)
        if et and not (tone and tone.steps):
            async def render_echo(txt=et, turn_no=self.reply_turn):
                try:
                    raw = await self.tts.render(txt)
                    if self.reply_turn == turn_no + 1 or self.reply_turn == turn_no:   # still this turn's reply
                        self._echo_clip = (txt, AudioConverter(self.conv_fmt).convert(raw))
                except Exception as e:  # noqa: BLE001 - the plain holding phrase is used instead
                    log.info("echo bridge render failed: %s", e)
            asyncio.get_running_loop().call_later(0.05, lambda: asyncio.create_task(render_echo()))   # after the reply has taken the warm voice socket
        if BG_TRACKER and not cutin and text.strip():
            t = self._turn_track = asyncio.create_task(self._track(self.last_sam_text, text, self._turn_overlap, self._turn_asked))
            self._track_tasks.add(t)
            t.add_done_callback(self._track_tasks.discard)
        self.brain.add_user(user)
        self.reply_task = asyncio.create_task(self._reply(spec, note_extra))

    async def _reply(self, spec: dict | None, note_extra: str) -> None:
        """One Sam reply. Whatever fails (Claude, the voice socket, an empty or declined
        reply), the seller hears a short recovery line: never dead air."""
        try:
            await self._reply_inner(spec, note_extra, 0)
        except asyncio.CancelledError:
            if not getattr(self, "_reply_timed_out", False) or (
                    self.reply_task is not None and asyncio.current_task() is not self.reply_task):
                raise                              # a real cancel, or a reply that has been replaced
            self._reply_timed_out = False          # our own 7-second limit, not a real cancel
            t = asyncio.current_task()
            if t and hasattr(t, "uncancel"):
                t.uncancel()
            await self._recover()
        except Exception as e:  # noqa: BLE001
            if self.reply_task is not None and asyncio.current_task() is not self.reply_task:
                return                             # this reply has been replaced: it must not touch the new one
            log.exception("reply failed")
            self._ev("reply_error", error=str(e)[:200])
            await self._recover()
        finally:
            self.idle_since = time.monotonic()

    def _vet_end_call(self, inp: dict) -> dict:
        """The model proposes; code decides. A pass-off with gaps, open contradictions or no room
        is recorded as blocked, never as a pass-off."""
        outcome = dict(inp)
        if self.jake:
            v = self.checklist.verdict()
            outcome["decision_ending"] = self.checklist.ending()
            if v is not None:
                outcome["deal_check"] = v.note()
            if self.checklist.slots.get("email") and not outcome.get("email"):
                outcome["email"] = self.checklist.slots["email"]
        if outcome.get("outcome") == "pass_off":
            miss, contra, block = (self.checklist.missing(), self.checklist.contradictions(),
                                   self.checklist.blockers())
            outcome["checklist_missing"] = miss
            outcome["checklist_contradictions"] = contra
            outcome["checklist_blockers"] = block
            if self.free and self.checklist.sale_set() and (miss or block):
                # Free mode: a sale days away plus a seller who wants the specialist is handed
                # off with what Sam has. Sam judges "days away"; the gaps are recorded.
                outcome["urgent_handoff"] = True
            elif miss or contra or block:
                outcome["model_outcome"] = "pass_off"
                outcome["outcome"] = "pass_off_blocked"
        outcome["answers"] = dict(self.checklist.slots)
        return outcome

    async def _recover(self) -> None:
        self._wait_anchor = 0.0
        self.recoveries += 1
        if self.phase == "ending" and not self.ended.is_set():
            # the goodbye itself failed: hang up as decided, don't stay on the line unable to hear
            o = getattr(self, "_ending_outcome", None) or {"outcome": "other", "reason": "ended"}
            if o.get("outcome") != "voicemail" and await self._goodbye_talked_over():
                return                             # the seller is mid-sentence: listen, don't cut them off
            if o.get("outcome") != "voicemail":
                o = self._vet_end_call(o)          # the same check as a goodbye that was heard
            self.outcome = self.outcome or o
            await self._shutdown("end_call")
            return
        if self.recoveries > 3 or self.ended.is_set():
            self.outcome = self.outcome or {"outcome": "other", "reason": "technical failure"}
            await self._shutdown("error")
            return
        if self.playout:
            await self.playout.clear()
        self.reply_text = ""
        audio = self.pre.get("recover")
        if audio and self.playout:
            self.reply_turn += 1
            self.playout.enqueue(audio, mark=f"fx{self.reply_turn}")
            self._ev("sam", text=RECOVER_TEXT, fixed="recover")
            self.brain.add_assistant(RECOVER_TEXT)
            self.last_sam_text = RECOVER_TEXT

    async def _track(self, last_sam: str, seller: str, overlap: bool = False, asked_text: str = "") -> None:
        """Background: note what the seller just said. Never delays Sam's reply; the checklist
        he sees is updated for the next turn."""
        t0 = time.monotonic()
        got = await track_answers(self.brain.client, self.judge_model, last_sam, seller, dict(self.checklist.slots),
                                  fields=self.checklist.track_fields() if self.jake else None)
        if not got or self.ended.is_set():
            return
        if overlap and OVERLAP_GUARD and self.jake:
            asked = self.checklist.fields_asked_in(asked_text or last_sam)
            blip = len(_words(seller)) <= 3           # too few words to carry a fact nobody asked for
            kept = {k: v for k, v in got.items() if k not in asked and self.checklist.slots.get(k) != v
                    and (self.checklist.slots.get(k) or blip)}
            if kept:
                self._ev("answer_kept", kept={k: self.checklist.slots.get(k) for k in kept}, ignored=kept, heard=seller[:80])
                got = {k: v for k, v in got.items() if k not in kept}
        changed = self.checklist.record(got)
        if changed:
            self._ev("answers", saved={k: self.checklist.slots[k] for k in changed}, tracker_ms=round((time.monotonic() - t0) * 1000))

    def _apply_answers(self, res: TurnResult) -> None:
        """Save record_answers as soon as the model has finished writing, so a barge-in
        during playback can't lose them."""
        if getattr(res, "_applied", False):
            return
        res._applied = True
        for _, name, inp in res.tools:
            if name == "record_answers":
                changed = self.checklist.record(inp)
                if changed:
                    self._ev("answers", saved={k: self.checklist.slots[k] for k in changed})

    async def _reply_inner(self, spec: dict | None, note_extra: str, _depth: int) -> None:
        t_turn = time.monotonic()
        t_wait, shift = t_turn, 0.0          # what the slow-reply steps are counted from
        anchor = getattr(self, "_wait_anchor", 0.0)
        if WAIT_FROM_SOUND and anchor and t_turn >= anchor:
            t_wait, shift = anchor, WAIT_SOUND_SHIFT
        self._reply_timed_out = False
        self.reply_turn += 1
        turn = self.reply_turn
        self.reply_text = ""
        self.reply_marks = []
        self._reply_has_audio = False
        self._closing_pending = False
        self._early_answer = False
        self._voice_text_sent = False
        res = spec["res"] if spec else TurnResult()
        tts = None                      # taken below, once the slow-reply timer is already running
        self._voice_text_at = 0.0
        conv = AudioConverter(self.conv_fmt)
        first_audio = asyncio.Event()
        filler_played = False

        async def pump_audio():
            n = 0
            total = 0
            cap = SilenceCap(SILENCE_CAP_MS) if SILENCE_CAP_MS > 0 else None
            listy = False
            async for raw in tts.audio():
                if cap and not listy and LIST_PAUSE_MS > SILENCE_CAP_MS and (LIST_RX.search(self.reply_text)
                                                                               or PHONE_SAID_RX.search(self.reply_text)):
                    listy, cap.keep = True, LIST_PAUSE_MS // 20      # the text runs ahead of the voice: set before the list is heard
                ul = conv.convert(raw)
                if ul and cap:
                    ul = cap.feed(ul)
                if not ul:
                    continue
                n += 1
                total += len(ul)
                if not first_audio.is_set():
                    # The seller started talking again while this reply was being made: don't start
                    # over them. Hold the first sound while their voice is live; if words follow,
                    # the usual before-any-audio path cancels this reply silently.
                    held_from = time.monotonic()
                    while (self.svad and FIRST_SOUND_HOLD > 0 and self._voice_now(time.monotonic())
                           and time.monotonic() - held_from < FIRST_SOUND_HOLD):
                        await asyncio.sleep(0.02)
                    if time.monotonic() - held_from >= 0.04:
                        self._ev("first_sound_held", ms=round((time.monotonic() - held_from) * 1000))
                    if (typing_on or getattr(self, "_typing_live", False)) and self.playout.speaking:
                        await self.playout.clear()   # the keyboard sound stops the moment Sam has words
                    self._typing_live = False
                    first_audio.set()
                    if self._closing_pending:
                        self._lock_ending()
                    self._wait_anchor = 0.0          # Sam is heard: the next wait starts fresh
                    self._reply_has_audio = True
                    self.reply_started = time.monotonic()
                    self._ev("first_audio", ms=round((self.reply_started - t_turn) * 1000),
                             rec_at=self._rec_at())
                label = f"r{turn}:{n}"
                self.reply_marks.append((label, total))  # mu-law bytes of this reply up to this mark
                self.playout.enqueue(ul, mark=label, stream=True)
            if self.playout:      # gone if the call ended inside this reply
                tail = cap.flush() if cap else b""
                if tail:
                    total += len(tail)
                    self.playout.enqueue(tail, stream=True)
                if cap:
                    self._ev("silence_trimmed", ms=cap.dropped * 20, floor=round(cap.lowest), peak=round(cap.peak))
                self.playout.end_stream()
            return total

        typing_on = bool(getattr(self, "_typing_live", False) and self.playout and self.playout.speaking)   # left running by a restarted reply

        main_task = asyncio.current_task()

        async def filler_timer():
            """While the reply is slow: typing, then a short bridge (the seller's answer said
            back, or "Okaaay…"), then "Let me just get this down…" with more typing. Never more
            than REPLY_GIVE_UP seconds without Sam's own words: after that the reply is dropped
            and the recovery line is said."""
            nonlocal filler_played, typing_on

            async def until(at: float) -> bool:      # True when Sam's audio arrived before `at`
                left = at - (time.monotonic() - t_wait)
                if left <= 0:
                    return first_audio.is_set()
                try:
                    await asyncio.wait_for(first_audio.wait(), left)
                    return True
                except asyncio.TimeoutError:
                    return False

            def type_on() -> None:
                nonlocal typing_on
                if self.playout and not self.playout.speaking and not first_audio.is_set():
                    self.playout.enqueue(typing_clip())
                    typing_on = self._typing_live = True

            async def say(k: str, clip: bytes, **extra) -> float | None:
                nonlocal filler_played, typing_on
                if first_audio.is_set() or words_on_the_way() or not self.playout:
                    return None
                if typing_on:
                    await self.playout.clear()
                    typing_on = self._typing_live = False
                    if first_audio.is_set() or words_on_the_way() or not self.playout:
                        if not first_audio.is_set():
                            type_on()             # his words arrived while the line was being cleared
                        return None
                bed = typing_clip()
                bed = bed * (len(clip) // len(bed) + 1)
                self.playout.enqueue(g711.mix_ulaw(clip, bed[:len(clip)]))   # the phrase, with typing under it
                filler_played = True
                self._ev("filler", clip=k, **extra)
                return (time.monotonic() - t_wait) + len(clip) / 8000

            asked = getattr(self, "_last_seller_text", "").rstrip().endswith("?")
            tone = getattr(self, "_tone", None)
            easing = bool(tone and tone.steps)       # bad or good news just landed: no breezy "Okaaay"
            steps = []
            if TYPING_AFTER > 0:
                steps.append((TYPING_AFTER, "typing"))
            if FILLER_AFTER > 0:
                steps.append((FILLER_AFTER + shift, "bridge"))
                steps.append((max(HOLD_NOTE_AFTER, FILLER_AFTER + 1.5) + shift, "note"))
            busy_until = 0.0                          # a phrase is still being said until then
            give_up = REPLY_GIVE_UP + shift if REPLY_GIVE_UP > 0 else 0.0
            for at, what in steps:
                if at >= give_up > 0:
                    break
                if await until(max(at, busy_until)):
                    return
                if not self.playout:
                    return
                if what == "typing":
                    if not words_on_the_way():       # his words are a moment away: no keyboard first
                        type_on()
                    if typing_on:
                        self._ev("typing")
                    continue
                # (call 20: "Okaaay…" started 63 ms before Sam's reply was ready, and the reply then waited behind it)
                can_say = not easing and (typing_on or not self.playout.speaking) and not words_on_the_way()
                if what == "bridge":
                    clips = sorted(k for k in self.pre if k.startswith("fillerq" if asked else "filler") and (asked or not k.startswith("fillerq")))
                    echo = getattr(self, "_echo_clip", None)
                    if can_say and echo and not asked and not self._voice_text_sent:
                        r = await say("echo", echo[1], text=echo[0])   # their answer said back, not "Okaaay…"
                        if r is not None:
                            self._echo_said, busy_until = echo[0], r
                    elif can_say and clips:
                        k = clips[turn % len(clips)]
                        busy_until = await say(k, self.pre[k]) or busy_until
                    else:
                        type_on()
                elif what == "note":
                    clip = self.pre.get("holdnote")
                    if can_say and clip and not asked and filler_played:
                        busy_until = await say("holdnote", clip) or busy_until
                    else:
                        type_on()
            # keep the keyboard going, one stretch at a time, up to the limit
            while give_up > 0:
                now = time.monotonic() - t_wait
                if now >= give_up:
                    break
                if await until(min(give_up, max(busy_until, now + 0.2))):
                    return
                if (time.monotonic() - t_wait) >= busy_until:
                    type_on()
                    busy_until = (time.monotonic() - t_wait) + 2.3
            while give_up > 0 and not first_audio.is_set() and words_on_the_way():
                await asyncio.sleep(0.05)             # the voice has his words: give it its normal start time, no more
            if give_up > 0 and not first_audio.is_set():
                self._reply_timed_out = True
                self._ev("reply_timeout", secs=round(time.monotonic() - t_wait, 1))
                main_task.cancel()

        def words_on_the_way() -> bool:
            """Sam's words went to the voice a moment ago and its first sound is due."""
            at = getattr(self, "_voice_text_at", 0.0)
            return bool(self._voice_text_sent and at and time.monotonic() - at < VOICE_START_GRACE)

        def to_voice() -> None:          # call before EVERY feed of spoken text
            if not self._voice_text_sent:
                self._voice_text_sent = True
                self._voice_text_at = time.monotonic()

        filler_task = asyncio.create_task(filler_timer())
        try:
            tts = await self.tts.take()
        except BaseException:
            filler_task.cancel()
            raise
        audio_task = asyncio.create_task(pump_audio())
        ending = False
        audio_bytes = 0
        try:
            if spec:
                deltas = _drain_queue(spec["q"])
            else:
                note = self._note() + note_extra
                deltas = self.brain.stream_reply(None, note.strip() or None, res)
            buf = ""
            sent_any = False
            screening, held = True, False   # leading "notes to self" must never reach the voice
            said_all = False
            asked = False                   # a question has gone to the voice: anything after it waits

            def after_question(rest: str) -> str:
                """Text that follows Sam's question. A second question is dropped (one per reply)."""
                if asked and "?" in rest:
                    self._ev("second_question_dropped", text=rest.strip()[:160])
                    self.reply_text = self.reply_text.replace(rest, "", 1).rstrip() + " "
                    return ""
                return rest
            async for d in deltas:
                buf += d
                self.reply_text += d
                while True:
                    if screening and not sent_any:
                        probe = _chunk_point(buf, first=True)
                        if not probe:
                            break
                        if not held and not META_START_RX.search(buf[:probe]):
                            screening = False
                            continue
                        held = True                       # looks like a note: wait for the whole sentence
                        end = _sentence_end(buf)
                        if not end:
                            break
                        if _is_meta(buf[:end]):
                            self._ev("meta_dropped", text=buf[:end].strip())
                            self.reply_text = self.reply_text.replace(buf[:end], "", 1).lstrip()
                            buf, held = buf[end:].lstrip(), False
                            continue
                        screening = False
                        continue
                    if asked:
                        break                             # held until the reply is complete
                    cut = _chunk_point(buf, first=not sent_any and not self.expressive)
                    if cut and not sent_any:
                        cut = _grow_first_send(buf, cut, MIN_FIRST_SEND)   # 0 = wait for more text
                    if cut:
                        piece = buf[:cut]
                        if not sent_any and getattr(self, "_echo_said", ""):
                            piece = strip_leading_echo(piece, self._echo_said)   # he has just said it
                        voiced = self._voice_out(piece, first=not sent_any)
                        buf = buf[cut:]
                        if not TAG_RX.sub("", voiced).strip():
                            break                         # nothing left to say in this piece
                        to_voice()
                        await tts.feed(voiced, flush=not self.expressive)
                        sent_any = True
                        asked = ONE_QUESTION_CUT and "?" in TAG_RX.sub("", piece)
                    break
                # A draft's stream may have ended before its text is read back here, so `say_done`
                # alone is true from the first words. The stream marks the end of the spoken part
                # with an empty piece, in order: for a draft, only that marker counts. (Call 29: the
                # first words were sent and flushed alone, the rest as a second utterance.)
                if getattr(res, "say_done", False) and not said_all and (spec is None or d == ""):
                    said_all = True                      # the spoken part is complete: speak it now,
                    buf = after_question(buf)
                    if buf.strip() and not screening:    # don't wait for the tool call to finish
                        to_voice()
                        await tts.feed(self._voice_out(buf, first=not sent_any), flush=True)
                        buf, sent_any = "", True
                    elif sent_any:
                        await tts.flush()
            if buf.strip() and screening and not sent_any and _is_meta(buf):
                self._ev("meta_dropped", text=buf.strip())
                self.reply_text = self.reply_text.replace(buf, "", 1)
                buf = ""
            buf = after_question(buf)
            if buf.strip():
                to_voice()
                await tts.feed(self._voice_out(buf, first=not sent_any), flush=True)
            elif sent_any and asked:
                await tts.flush()
            # The model is done: its tool calls are known before the audio finishes playing.
            if getattr(res, "unspoken", ""):
                self._ev("note_unspoken", text=res.unspoken[:300])   # written outside <say>: never voiced
            if getattr(res, "action_ignored", ""):
                self._ev("action_ignored", text=res.action_ignored)  # a tag that was not standing alone
            self._apply_answers(res)
            vm_ok = getattr(self, "_seller_turns", 0) <= VOICEMAIL_MAX_TURNS   # a voicemail shows itself in the first seconds
            vm_dropped = not vm_ok and any(n == "voicemail_detected" for _, n, _ in res.tools)
            if not vm_ok and any(n == "voicemail_detected" for _, n, _ in res.tools):
                self._ev("voicemail_ignored", turns=getattr(self, "_seller_turns", 0))
                res.tools = [t for t in res.tools if t[1] != "voicemail_detected"]
            ending = any(n in ("end_call", "voicemail_detected") for _, n, _ in res.tools)
            if ending:
                # The goodbye can't be interrupted or lose its hang-up, ONCE IT IS BEING HEARD. Call 46 (Gemini,
                # review 8): the lock went on when the text was written, before any sound; the seller was already
                # answering, the first sound was held 0.8 s for her, and then played over her anyway because the
                # step that cancels a reply before its first sound had stopped running.
                self._closing_pending = True
                if first_audio.is_set() or not self.reply_text.strip():
                    self._lock_ending()
                self._ending_outcome = next(
                    (dict(i) if n == "end_call" else {**i, "outcome": "voicemail"} for _, n, i in res.tools
                     if n in ("end_call", "voicemail_detected")), None)
            await tts.finish()
            audio_bytes = await asyncio.wait_for(audio_task, 25)
            # wait for playback to drain before deciding what's next
            while self.playout and self.playout.speaking:
                await asyncio.sleep(0.03)
            # "mm-hmm"s said over Sam are not a turn of their own.
            if (_is_backchannel(self._turn_text()) or _is_courtesy(self._turn_text())) and not self.vad_speech:
                if self._answered_in_the_question():
                    self._early_answer = True
                    self._ev("early_answer_kept", text=self._turn_text(),
                             before_end_s=round(self.playout.last_voice_frame_at - self.vad_last, 2))
                else:
                    self._reset_turn()
        except BaseException:
            filler_task.cancel()
            audio_task.cancel()
            closing = asyncio.ensure_future(tts.cancel())
            closing.add_done_callback(lambda f: f.cancelled() or f.exception())
            try:
                await asyncio.wait_for(asyncio.shield(closing), 0.3)
            except BaseException:  # noqa: BLE001 - slow close: let it finish on its own
                pass
            raise
        finally:
            filler_task.cancel()
        if getattr(tts, "error", None):
            self.tts.note_error(tts)
        spoke = bool(self.reply_text.strip())
        if res.stop_reason in ("refusal", "error"):
            raise RuntimeError(f"model stopped: {res.stop_reason}")
        if spoke and not audio_bytes and not ending:
            raise RuntimeError("voice produced no audio for the reply")
        tool_names = [n for _, n, _ in res.tools]
        if not spoke and not tool_names:
            if _depth == 0:
                again = ("\n[SYSTEM: this is a live conversation with the seller, not a voicemail. Reply normally "
                         "inside <say>...</say>.]" if locals().get("vm_dropped") else "")
                await self._reply_inner(None, again, 1)  # e.g. the line came back as hidden reasoning
                return
            raise RuntimeError("empty reply twice")
        self._ev("sam", text=self.reply_text, first_token_ms=res.first_token_ms,
                 cache_read=res.cache_read, cache_write=res.cache_write, tools=tool_names, filler=filler_played,
                 net=res.net, request_id=res.request_id, model=res.model)
        self.brain.add_assistant(self.reply_text, res.tools)
        said = re.sub(r"\[[^\]]*\]", "", self.reply_text)
        m_ack = ACK_RX.match(said)
        self._openers.append(m_ack.group(1).lower() if m_ack else "")
        self._ack_only = bool(said.strip()) and "?" not in said and len(_words(said)) <= 3 and not ending
        self.last_sam_text = self.reply_text or self.last_sam_text
        self._lead_in = bool(self.jake and not tool_names and not ending and jk.lead_in_hanging(self.reply_text or ""))
        if (self.jake and ANSWER_ONLY_WAIT and said.strip() and "?" not in said and not tool_names and not ending
                and not self._lead_in and not self._ack_only and self.phase == "talk" and not self._open_wait_at):
            # An answer to the seller's question or objection, with no script question after it (as the pointer asks).
            # If the seller then says nothing, Jake picks the script back up himself instead of both sides waiting.
            self._open_wait_at = time.monotonic()
            self._ask_again_note = ("[SYSTEM: the seller has said nothing since your last line, which had no question in it. "
                                    "Go on now with the script line the POINTER gives, in the script's words. Do not repeat "
                                    "what you just said and do not mention the pause.]")
        if self.jake and jk.RETRACT_RX.search(self.reply_text or ""):
            gone = self.checklist.retract()
            if gone:
                self._ev("notes_retracted", fields=gone)
        cut, self._cut_line = getattr(self, "_cut_line", None), None
        if self.jake:
            done = self.reply_text or ""
            if cut and _continues(cut, done):     # he finished a line the seller had cut off: the two halves are one line
                done = cut["heard"] + " " + done
                self._ev("line_continued", rest=cut["rest"][:120])
            said = self.checklist.mark_said(done)     # the pointer: which script steps this reply said
            if said:
                self._ev("script_step", steps=said, open=len(self.checklist.missing()))
        if self.jake and re.search(r"seguir en espa[ñn]ol", self.reply_text or "", re.I):
            self.checklist.pointer_on = False
            await self._switch_language("es")
        if re.search(r"cut out on me", self.reply_text, re.I):
            self.badline_uses += 1
        outcome = None
        for _, name, inp in res.tools:
            if name == "end_call":
                outcome = self._vet_end_call(inp)
            elif name == "transfer":
                self._start_transfer(inp)
            elif name == "voicemail_detected":
                if getattr(self, "_seller_turns", 0) <= VOICEMAIL_MAX_TURNS:
                    outcome = {**inp, "outcome": "voicemail"}
                else:
                    # Call 23: seven minutes into a live conversation the model flagged "voicemail"
                    # alongside a normal question, and the call was cut. A person who has answered
                    # several questions is not a voicemail: the flag is ignored and the call goes on.
                    self._ev("voicemail_ignored", turns=self._seller_turns, vm_kind=str(inp.get("kind", ""))[:80])
        if outcome:
            if outcome.get("outcome") != "voicemail" and await self._goodbye_talked_over():
                return                               # the seller was mid-sentence: the call goes on
            self.outcome = outcome
            await self._shutdown("voicemail" if outcome.get("outcome") == "voicemail" else "end_call")
            return
        if not spoke and "record_answers" in tool_names and _depth == 0:
            # Saved answers before speaking: get the spoken line now (history ends in the tool result).
            await self._reply_inner(None, "", 1)

    def _answered_in_the_question(self) -> bool:
        """A bare yes/no, in a voice the detector really heard, said during the closing stretch of the yes/no
        question Sam has just finished asking: the seller's answer, given a beat early."""
        p, text = self.playout, self._turn_text()
        if not (EARLY_YES_ON and self.svad and p and self.vad_last and text and self._under_sam_voice >= 0.15):
            return False
        ws = [w.strip("-.…,'") for w in _words(text)]
        if not ws or len(ws) > 3 or not all(w in EARLY_YES_WORDS for w in ws):
            return False
        said = TAG_RX.sub("", self.reply_text or "").strip()
        if not _asked_yes_no(said):
            return False
        question = re.split(r"(?<=[.!?…])\s+", said)[-1]
        window = min(len(question) / CHARS_PER_SEC, 3.0) * 0.6 + 0.3   # they had heard the start of the question
        return self.vad_last >= p.last_voice_frame_at - window

    def _lock_ending(self) -> None:
        self._closing_pending = False
        self.phase = "ending"
        if self._paused_at or self._ducked_at:       # nothing resumes a held line once the step stops running
            self._paused_at = self._ducked_at = 0.0
            if self.playout:
                self.playout.resume()

    async def _goodbye_talked_over(self) -> bool:
        """The closing line has been said and the hang-up is next. If the seller was talking over it, let
        them finish; real words cancel the ending and become a normal turn. True = do not hang up."""
        if not (GOODBYE_VOICE > 0 and self.svad):
            return False
        voiced = self._under_sam_voice >= GOODBYE_VOICE or self._voice_now(time.monotonic())
        if not voiced and not self._turn_text().strip():
            return False                             # nobody spoke over it: hang up at once, as before
        t0 = time.monotonic()
        while time.monotonic() - t0 < GOODBYE_WAIT_MAX and not self.ended.is_set():
            now = time.monotonic()
            quiet = not self._voice_now(now) and now - self.vad_last >= GOODBYE_QUIET
            settled = now - (self.text_changed_at or 0.0) >= 0.6
            # a voice with no words yet: give the transcript a moment (a short "Wait." matters as much as a sentence)
            if quiet and settled and (self._turn_text().strip() or now - t0 >= 0.6):
                break
            await asyncio.sleep(0.05)
        if self.ended.is_set():
            return True                              # the seller hung up first
        text = self._turn_text().strip()
        ws = [w.strip("-.…,'") for w in _words(text)]
        closing = not ws or (len(ws) <= 8 and all(w in GOODBYE_WORDS or w in BACKCHANNEL for w in ws))
        self._ev("goodbye_talked_over", text=text, voice_s=round(self._under_sam_voice, 2), hung_up=closing)
        if closing:
            return False                             # "okay, bye", "thank you, you too": hang up as planned
        self.phase = "talk"
        self._ending_outcome = None
        self._closing_pending = False
        self._was_busy = False                       # these words are a turn of their own, not noise under his line
        self._next_note += ("\n[SYSTEM: you had just said your closing line, but the seller was talking over it and may not "
                            "have heard it. Do not hang up yet. Answer what they said in this turn; then, if nothing else is "
                            "open, say your closing line again and end the call.]")
        now = time.monotonic()
        self.last_speech = max(self.last_speech, now - GOODBYE_QUIET)
        self.text_changed_at = now
        return True

    # ------------------------------------------------------------- live transfer
    def _start_transfer(self, inp: dict) -> None:
        """Ending A. The model proposes; code decides: only with a pass-off decision, a specialist
        number, and no transfer already tried."""
        ok = (self.jake and self.checklist.ending() == "A" and self.call_sid
              and not (self._transfer_task and not self._transfer_task.done()))
        if inp.get("email"):
            self.checklist.record({"email": str(inp["email"])})
        if self._transfer_task and not self._transfer_task.done():
            # Call 46: the seller said "okay" while on hold, Jake answered with the transfer action a second
            # time, it was refused, and he told the seller "He's on another call right now" seconds before the
            # specialist came on. A transfer that is already under way is simply left to finish.
            self._ev("transfer_repeat_ignored")
            return
        if not ok:
            self._ev("transfer_refused", ending=self.checklist.ending() if self.jake else None)
            self.checklist.transfer_failed = True
            self._system_turn("[SYSTEM: the transfer is not available. Do not try it again. Go on with ending B now, "
                              "from \"He's on another call right now\".]")
            return
        self._transfer_task = asyncio.create_task(self._transfer())

    async def _transfer(self) -> None:
        async def before_move():
            # the specialist is on: record the result before Twilio takes the seller off our stream
            self.outcome = self._vet_end_call({"outcome": "pass_off", "ending": "A", "reason": "live transfer to the specialist"})
            # Call 39: the move ends our audio stream, and the stream's clean-up then hung up the seller's call one
            # second into the conference. From here the call belongs to the seller and the specialist.
            self.moved = True
        from . import ext_api, passoff
        to = self.transfer_to
        card = self._passoff_card()
        hbs = str(self.lead.vars.get("hbs_name") or "").strip()
        started_by = getattr(self, "created_by", "") or ""

        def ev(kind, **kw):                   # every step goes to the call's events and to the note page's timeline
            self._ev(kind, **kw)
            passoff.step(self.id, kind, **kw)

        if to == "extension":                 # ring whoever on the team has waited longest
            who = ext_api.pick()
            if who:
                ext_api.save_card(self.id, card)
                ext_api.save_room(self.id, room=f"jake-{self.id}", seller_call_sid=self.call_sid, agent=who, from_=self.transfer_from)
                passoff.save(self.id, card, agent=who, started_by=started_by, hbs=hbs)
                to = f"client:{who}?card={self.id}"
                ev("transfer_extension", agent=(ext_api.AGENTS.get(who) or {}).get("name") or who)
            else:
                passoff.save(self.id, card, started_by=started_by, hbs=hbs)
                ev("transfer_extension_nobody")
                to = ""
        elif to:                              # a phone: the note page is still made, for the CRM and the extension
            ext_api.save_card(self.id, card)
            passoff.save(self.id, card, to=to, started_by=started_by, hbs=hbs)
        # The music starts before the summary is voiced (which can take a few seconds), so the seller never sits in
        # silence after "I'm getting him on the line for you now".
        bed = None
        if to and self.playout and os.environ.get("VOICE_AGENT_HOLD_MUSIC_ON", "1").lower() in ("1", "true", "yes"):
            try:                                  # hold music for the wait, in place of the faint room tone; Jake's lines play over it
                from .playout import hold_music
                bed = (self.playout.bed, self.playout.bed_pos)
                self.playout.bed, self.playout.bed_pos = hold_music(), 0
                self.playout.bed_off_under_voice = True
                self.playout.voice_bed = bed[0] or None
                self._ev("transfer_hold_music")
            except Exception as e:  # noqa: BLE001 - no music is not a reason to stop a transfer
                log.warning("hold music failed: %s", e)
                bed = None
        brief = await self._render_brief(card, hbs, ev) if to else None

        hold = {"phase": "ring", "last": time.monotonic() - (HOLD_EVERY_SECS - HOLD_FIRST_SECS), "n": 0}
        name = str(self.lead.vars.get("seller_first_name") or "").strip()
        hbs = str(self.lead.vars.get("hbs_name") or "").strip()

        async def say(text: str) -> bool:     # one line to the seller, only when nobody is talking
            if self.ended.is_set() or self.moved or (self.reply_task and not self.reply_task.done()) or self._voice_now(time.monotonic()):
                return False
            hold["last"] = time.monotonic() + 30          # nothing else starts while this one is being said
            try:
                line = text.format(name=name, hbs=hbs or "he").replace(", .", ".").replace(" ,", ",").replace("Here's he.", "Here he is.").replace("he is just picking up", "He's just picking up")
                await asyncio.wait_for(self._speak_text(("[calm] " if self.expressive else "") + line), 8)
                return True
            except Exception as e:  # noqa: BLE001 - a holding line must never stop the transfer
                log.warning("holding line failed: %s", e)
                return False
            finally:
                hold["last"] = time.monotonic()

        async def keep_company():             # a line every few seconds, so the seller knows the call is alive
            while not self.ended.is_set() and not self.moved:
                await asyncio.sleep(0.5)
                if hold["phase"] in ("ring", "brief") and time.monotonic() - hold["last"] >= HOLD_EVERY_SECS:
                    lines = HOLD_RING_LINES if hold["phase"] == "ring" else HOLD_BRIEF_LINES
                    if await say(lines[hold["n"] % len(lines)]):
                        self._ev("transfer_hold_line", phase=hold["phase"])
                    hold["n"] += 1
        company = asyncio.create_task(keep_company()) if to else None
        self.checklist.transfer_live = True       # the call state now tells Jake the specialist is being called

        async def on_answered():              # the seller hears why there is a short wait
            hold["phase"], hold["n"] = ("brief" if brief else "done"), 0      # nothing is said: the music carries on while the specialist is filled in

        async def on_landed():                # the summary is over: check the seller is still on the line, then hand over
            hold["phase"] = "done"
            asked_at = time.monotonic()
            if not await say(STILL_THERE_TEXT):
                return
            answer = "no answer in %d seconds, handed over anyway" % STILL_THERE_WAIT
            until = time.monotonic() + STILL_THERE_WAIT
            while time.monotonic() < until and not self.ended.is_set():
                await asyncio.sleep(0.1)
                if self.last_speech > asked_at:               # the seller said something
                    answer = "the seller answered"
                    await asyncio.sleep(0.8)                  # let them finish the word
                    break
            ev("transfer_seller_checked", answer=answer)
            if self.reply_task and not self.reply_task.done():   # the hand-over line is the reply, not a new script line
                self.reply_task.cancel()
            hold["last"] = 0
            await say(HERE_HE_IS_TEXT)
        try:
            ok = bool(to) and await xfer.warm_transfer(
                seller_call_sid=self.call_sid, to=to, from_=self.transfer_from,
                room=f"jake-{self.id}", intro_ulaw=self.pre.get("transfer_intro"),
                on_event=ev, before_move=before_move, brief_ulaw=brief, on_answered=on_answered, on_landed=on_landed,
                specialist_name=hbs)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            ev("transfer_error", error=str(e)[:200])
            ok = False
        finally:
            self.checklist.transfer_live = False
            if company:
                company.cancel()
            if bed and self.playout:              # the specialist was not reached: back to the normal line for the rest of the call
                self.playout.bed, self.playout.bed_pos = bed
                self.playout.bed_off_under_voice = False
                self.playout.voice_bed = None
        if ok:
            await self._shutdown("transfer")
            return
        self.moved = False                     # the move did not happen: the call is still ours
        if self.ended.is_set():
            return
        self.outcome = None
        self.checklist.transfer_failed = True
        self._system_turn("[SYSTEM: the specialist is not available right now (he did not pick up, or his call dropped). Do not try the "
                          "transfer again. Tell the seller, then go on with ending B now, from \"He's on another call right now\", and book a time.]")

    async def _render_brief(self, card: dict, hbs: str, ev) -> bytes | None:
        """The spoken summary for the specialist, in Jake's voice. None (and the transfer goes on
        without it) if it is switched off, or the voice does not answer in time."""
        from . import passoff
        if os.environ.get("VOICE_AGENT_PASSOFF_BRIEF", "1").strip().lower() in ("0", "off", "false", "no"):
            ev("transfer_brief_skipped", why="switched off")
            return None
        try:
            text = passoff.brief_text(card, hbs)
            voiced = ("[calm] " if self.expressive else "") + speakable(text)
            raw = await asyncio.wait_for(self.tts.render(voiced), BRIEF_RENDER_SECS)
            out = AudioConverter(self.conv_fmt).convert(raw)
            if not out:
                raise RuntimeError("the voice returned no audio")
            self._ev("transfer_brief_ready", text=text, seconds=round(len(out) / 8000.0, 1))
            return out
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            ev("transfer_brief_skipped", why="the voice took too long")
        except Exception as e:  # noqa: BLE001
            ev("transfer_brief_skipped", why="the voice failed", error=str(e)[:160])
        return None

    def _passoff_card(self) -> dict:
        """What the specialist sees while the pass-off rings: who, which house, what Jake collected."""
        v = self.lead.vars
        slots = {k: x for k, x in (getattr(self.checklist, "slots", {}) or {}).items() if not k.startswith("bp_")}  # big_problems sums those up
        verdict = None
        try:
            d = self.checklist.verdict() if hasattr(self.checklist, "verdict") else None
            verdict = {"band": d.band, "note": d.note()} if d else None
        except Exception:  # noqa: BLE001
            pass
        return {"call": self.id, "seller": v.get("seller_first_name") or "", "address": v.get("address") or v.get("street") or "",
                "phone": self.lead.to, "sale_date": v.get("sale_date") or "", "answers": slots, "decision": verdict,
                "agent": "Jake" if self.jake else "Sam"}

    def _system_turn(self, note: str) -> None:
        """Jake speaks next without a seller turn (same path as the silence nudge)."""
        async def go():
            while self.reply_task and not self.reply_task.done():      # let the line in progress finish
                await asyncio.sleep(0.1)
            if self.ended.is_set():
                return
            self.brain.add_user(note)
            self._wait_anchor = 0.0
            self.idle_since = 0.0
            self.reply_task = asyncio.create_task(self._reply(None, ""))
        t = asyncio.create_task(go())
        self._track_tasks.add(t)
        t.add_done_callback(self._track_tasks.discard)

    async def _speak_text(self, text: str) -> None:
        tts = await self.tts.take()
        conv = AudioConverter(self.conv_fmt)
        await tts.feed(text, flush=True)
        await tts.finish()
        rec_at = None
        async for raw in tts.audio():
            if self.playout:
                if rec_at is None:
                    rec_at = self._rec_at()
                self.playout.enqueue(conv.convert(raw))
        self._ev("sam", text=text, live=True, rec_at=rec_at)

    # --------------------------------------------------------------- shutdown
    async def _shutdown(self, why: str) -> None:
        if self.ended.is_set():
            return
        self.ended.set()
        self._ev("end", why=why, gated_ms=self.gated_frames * 20)
        self._drop_spec()
        self._drop_pre_draft()
        for t in list(self._track_tasks):
            t.cancel()
        if getattr(self, "_warm_task", None):
            self._warm_task.cancel()
        if self._st_task and not self._st_task.done():
            self._st_task.cancel()
        cur = asyncio.current_task()
        if (self.reply_task and not self.reply_task.done() and why not in ("end_call",)
                and cur is not self.reply_task):  # (the voicemail tool shuts down from inside the reply)
            self.reply_task.cancel()
        if self._judge_task and not self._judge_task.done():
            self._judge_task.cancel()
        tt = getattr(self, "_transfer_task", None)
        if tt and not tt.done() and cur is not tt and not self.moved:
            # Once the seller has been handed over (moved), the transfer must run to its end: moving the
            # seller closes our audio stream, and that clean-up used to cancel the transfer before the
            # introduction was started.
            tt.cancel()
        if self._tick_task and asyncio.current_task() is not self._tick_task:
            self._tick_task.cancel()
        if self.playout:
            await asyncio.sleep(0.3)  # let the last frames reach Twilio
            await self.playout.stop()
        if self.stt:
            await self.stt.close()
        await self.tts.close()


def _norm(t: str) -> str:
    return " ".join(_words(t))


def _continues(cut: dict, reply: str) -> bool:
    """`reply` picks a cut-off line up where it stopped (it contains the first words of the unsaid part)."""
    start = " ".join(_words(cut.get("rest", ""))[:4])
    return bool(start) and start in _norm(TAG_RX.sub("", reply or ""))


async def _drain_queue(q: asyncio.Queue):
    while True:
        d = await q.get()
        if d is None:
            return
        yield d


_ABBR = re.compile(r"\b(Mr|Mrs|Ms|Dr|St|Ave|Rd|Jr|Sr|vs|etc)\.$")


# The model sometimes opens with a note to itself ("The email sounds incomplete, so the script says…",
# '"About an hour" is a strange answer, so I'll check…'). Thinking is off, so it lands in the spoken text.
META_START_RX = re.compile(
    r"^\s*(\[[^\]]*\]\s*)?(?:[\"“]|(?:The|This|That) (?:last |first )?(?:email|seller|caller|answer|reply|script|number|name|words?|sentence|audio|recording|line|transcript|message)\b|(?:Qualified|Not qualified|Unqualified|Status|Outcome|Decision|Summary|Checklist|Sanity check|Quick check|Check)\s*:|"
    r"(?:He|She|They)(?:'s|’s| has| have| is| are)? (?:said|seems?|sounds?|owes?|needs?|wants?|declined|refused|had)\b|Nothing here looks|Note:|Per the script|I'll (?:ask|check|re-?ask|confirm)\b|(?:He|She|They)\b|The (?:state|system|CALL STATE) note|(?:Never|Don't|Do not|Avoid|Keep it|Stay|Save|Record|Skip|Time to|Now I|I need|I should|I have to|Next|Still missing|Must-haves?|Since|Because|Given)\b|[A-Z][a-z ]{2,30} is the (?:last|next|only) (?:one|field|thing)\b)|"
    r"\b(?:the script|the seller|so I'll|sounds (?:incomplete|unclear))\b", re.I)
META_RX = re.compile(
    r"\b(?:the script|the seller|the caller|so I'll|I should (?:ask|check|confirm|re-?ask)|I need to (?:ask|check|confirm)|"
    r"before I move on|strange answer|sounds (?:incomplete|unclear)|unfinished sentence|give (?:them|him|her) a beat|looks? like an? (?:unfinished|incomplete)|I'll (?:check|ask|re-?ask|confirm) (?!(?:\w+ ){0,3}to (?:call|reach|give|get|look|ring|phone)))|"
    r"^\W*[\"“][^\"”]+[\"”],? (?:is|was|sounds|seems)\b|"
    r"^\W*(?:Qualified|Not qualified|Unqualified|Status|Outcome|Decision|Summary|Checklist|Sanity check|Quick check|Check)\s*:|"
    r"^\W*(?:He|She|They)(?:'s|’s| has| have| is| are)? (?:owes?|needs?|wants?|declined|refused|had)\b|"
    r"^\W*(?:He|She|They)(?:'s|’s)?\b[^.?!]*\b(?:so I|I need|I'll|I can|I should|I have to|that makes|qualified|ULTRA)\b|"
    r"\b(?:state note|CALL STATE|checklist|ULTRA|record_answers|end_call|must-haves?|tracked field)\b|not a pass-?off|"
    r"\bmakes (?:him|her|them) qualified\b|\bis the (?:last|next|only) (?:one|field|thing) to (?:save|ask|get)\b|\bthen I can move\b|"
    r"^\W*(?:Never|Don't|Do not|Avoid) (?:confirm|suggest|mention|say|ask|offer|give|read)\b|\bI'll keep it (?:neutral|short|brief|light)\b|"
    r"^\W*Nothing here looks|^\W*The (?:audio|recording|transcript) (?:just )?(?:said|says|was|is)\b|\bwhich is the sort of\b|\bphone system plays\b|\bdeal-?breaker\b|\b(?:fine|okay|ok) to note\b|\bnote and move (?:on|past)\b", re.I)


def _is_meta(sentence: str) -> bool:
    return bool(META_RX.search(sentence.strip()))


def _sentence_end(buf: str) -> int:
    """End of the first whole sentence in buf (terminator followed by whitespace), else 0."""
    for m in re.finditer(r"[.?!…][\"”']?(?=\s)", buf):
        if m.group(0)[0] == "." and _ABBR.search(buf[:m.end()]):
            continue
        return m.end()
    return 0


def _grow_first_send(buf: str, cut: int, minimum: int) -> int:
    """The first piece sent to the voice must be at least `minimum` characters, or the voice
    service speaks it as a separate utterance with a long pause after it. Extends `cut` to a
    later sentence end; 0 means no boundary is far enough yet (wait for more text)."""
    while cut < minimum:
        nxt = _chunk_point(buf[cut:], first=False)
        if not nxt:
            return 0
        cut += nxt
    return cut


def _chunk_point(buf: str, *, first: bool) -> int:
    """Where to cut the streamed text for TTS: the first clause (>=4 words, at , ; —)
    goes out fast; after that, whole sentences. Never inside a number or after an
    abbreviation."""
    for m in re.finditer(r"[.?!…](?=\s)|[,;—](?=\s)", buf):
        end = m.end()
        piece = buf[:end]
        ch = m.group(0)
        if ch in ",;—" and not first:
            continue
        if ch in ",;—" and len(_words(piece)) < 4:
            continue
        if ch == "." and _ABBR.search(piece):
            continue
        if re.search(r"\d[.,]$", piece) and re.match(r"\s*\d", buf[end:]):
            continue
        return end
    return 0
