# AI FUS agent ("Sam"): decisions and plan

Decided with the user on 2026-12-14. Script: `FUS FINAL Script.docx` (v5.3, in ~/Downloads).

## What it does
- Runs the FUS script v5.3 word for word: connection, situation (decision-maker, title, probate tab), property, problem awareness, money block, then the pass-off decision.
- Qualified (the script's 4 checks) → warm transfer to a closer, using the CRM pass-off round-robin (`app/handoff.py`).
- Not qualified → the script's wrap-up, then Pass-off? = No with the reasons.
- After every call, writes to Podio Seller Leads (app 26741112) automatically. "Full auto" means it sets every (FUS) field, Lead Temperature, Lead Status, Follow Up Date, Pass-off?, Not Qualified Because/Notes, and presses Post to Pass Offs Channel.

## Who it calls
- Inbound: it answers when nobody on the team picks up (about 20s), starting on ONE test number.
- Outbound: on demand, to any number the user names, for testing.
- Unknown inbound caller: it asks for name and property address and creates a new Seller Lead.

## Settings
- Name: Sam, with 360 Homes.
- AI disclosure for real sellers: DECIDE LATER. It's off for testing, and must be decided before any real seller is called.
- Temperature: ULTRA = has to sell (auction set, losing the house is inevitable). HOT = strongly motivated, wants it handled soon. WARM = thinking about selling. COLD = no real reason or no rush.
- Lead Status: the script's own rules (Short/Long Nurture by how far out, Interested - (Appt Set) when booked).
- Testing: writes go ONLY to a test Seller Lead ("TEST – AI FUS") until the user signs off.

## Stack choice (open)
Bland and ElevenLabs both stay in. Both get the same tests before we pick:
1. Hearing test: real seller audio from 20–30 mixed Podio call recordings (Communications app 27967429, fields call-recording / google-drive-recording-url-2 / transcript), run through each stack's speech-to-text and scored on accuracy. The user's team does the listening.
2. Role-play from transcripts: compare script-following and Podio fill.
3. Someone from the ACQ team talks to both agents live.

## Podio field map (Seller Leads, FUS section)
why-they-reached-out-fus · decision-maker-on-the-line-fus · decision-maker-notes-fus · executor-administrator-on-the-line-fus · if-not-who-is-fus · was-there-a-will-fus · probate-status-fus · what-stage-fus · other-heirs-on-the-same-page-fus · mortgage-or-liens · bedroom-count-fus · bathroom-count-fus · sqft-fus · listed-with-an-agent-fus · listing-notes-fus · occupancy-fus · last-time-seller-was-inside-fus · condition-rating-1-10-fus · condition-notes-fus · big-problems-fus · big-problems-notes-fus · updated-in-the-last-5-years-fus · motivation-fus · selling-time-frame-fus · total-owed-everything-fus · seller-owed-vs-propstream-owed · principal-balance-fus · where-did-this-number-come-from-fus · months-behind-fus-2 · monthly-payment-fus · past-due-balance-fus · auction · auction-date-fus · 2nd-loan-or-lien-fus · 2nd-loan-type-fus · 2nd-loan-amount-fus · 2nd-loan-included-in-total-owed-fus · additional-loans-liens-fus · bankruptcy-fus · bankruptcy-notes-fus · asking-price-fus · asking-price-notes-fus · marketing-offer · other-offers-fus · other-offer-amount-fus-2 · email-address · alternate-phone-number · lead-temperature · lead-status · task (Follow Up Date) · pass-off · not-qualified-because · not-qualified-notes · post-to-pass-offs-channel · follow-up-assigned-to (Closer Assigned)

## To-do later (the user asked to be reminded)
- [ ] Texts: the "Live Pass Off" template to the HBS and "Appt Prep" to the seller (the user sends the template text).
- [ ] Google Calendar access for closer callbacks (auth method still open).
- [ ] Which closers it hands off to and books for.
- [ ] AI disclosure decision before any real seller call.

## Built (2026-12-14)
- Script in both knowledge bases: ElevenLabs doc FZsJZpdIcFJqhur5vQ39 (attached in "prompt" mode, so the whole script is in context every turn). Bland KB 912188fd-9e9b-48a2-8a1d-f05930d8fe51.
- ElevenLabs agent "Sam – FUS script v5.3 (TEST)": agent_8801m9t8sdpwfs3be123qr2fwx86. Its system prompt holds the rules plus Oscar's keep-on-track rule. The first message is the script's Opener.
- Bland: test-call template in the session scratchpad (bland_fus_call.json). The full script is in the task (Bland's KB is search-only) and the KB is attached as a tool.

## Keep-on-track rule (Oscar, ACQ lead)
Off-track means ~30s or 2 answers in a row. First a soft redirect, then the "hello? can you hear me? you cut out" move at the seller's next pause, then the next script question. At most 3 times per call. Never during grief/probate, foreclosure stress, or when the long answer IS the answer to the script question. Never interrupt mid-sentence.

## NEPQ knowledge (2026-12-14)
- Source: nepq-knowledge.md (from the proactive session, built from 360proactive). Voice version: nepq-kb-voice.md (video section and the SMS "quote 60% on listed houses" rule removed). Call-scoring rubric kept separate in nepq-call-rubric.md, for scoring test calls.
- Bland KB: c8916192-7195-4d24-8d65-d88d33a95426 (full voice version). It's on the FUS call template.
- ElevenLabs: 3 docs (PJk3BEGvoa668i87LJ4m, LbJw3MQESlIyukqrfklU, x7qSREz554gOct4v3Mzg), attached to the FUS agent as searchable reference (RAG on, 6 chunks / 8k chars). The script stays in "prompt" mode. The ElevenLabs copy is lightly condensed: examples from other industries (B2B, health, video calls) were trimmed. Everything about seller calls is kept.
- Marked CONFIDENTIAL in the source: keep these knowledge bases private.

## Top-tier settings for testing (2026-12-14; downgrade later)
- ElevenLabs FUS agent: LLM claude-sonnet-5-5 (temperature 0.3), TTS eleven_v4 (top quality, not turbo/flash), ASR scribe_v3_live high, with keyword boost, background-voice filtering ON. Was deepseek-v41-flash and the default TTS.
- Bland: its API has no LLM choice. Best available = a Bland Curated BTTS_V3 voice (Aaron), noise_cancellation on, keyword boost, temperature 0.4.
- Downgrade candidates once we have a baseline: LLM → claude-haiku-5-5 / gemini flash; TTS → eleven_v4_turbo / flash_v2.

## "Voice drops out for ~0.3s" root cause (2026-12-14)
- ElevenLabs test call conv_9301m9ej4gkpeq9r4daa6xk7jdyv (to the +92 cell): 9 of the agent's 17 turns were marked INTERRUPTED, usually 1–3 words in ("Okay,...", "I'm Sam,...", "I'm sorry,..."). A sound on the caller's line (mm-hmm, echo, background noise, or speaking over a delayed line) triggered barge-in, so the agent stopped instantly and then restarted. That is the "drops and comes back". Bland's transcripts show the same cut-offs ("...on the right-"). Bland's own recording shows its audio left Bland clean, so the extra 1–2s holes were the forwarding route (662 → 727 → browser in Pakistan).
- Fixes applied to the FUS agents: ElevenLabs turn_eagerness=patient, backchannel ignore-terms (mm-hmm, yeah, okay, right, uh-huh…) plus the English defaults, first message can't be interrupted, background-voice filter on. Bland interruptibility 2→1.
- Remaining factor: international mobile line to Pakistan (delay → talk-over). Oscar's test should use a direct US phone.
- Confirmed in conv_8501m9ejfy7sffnvrebw2xyggtcg: the seller said "Yeah." and paused for ~0.2s. The agent jumped in after only 224 ms of silence ("Okay, good. So before I grab Mike…"). The seller kept going ("Sure, yeah."), the agent cut itself off, then restarted with almost the same sentence. That's the "dropped and came back". Also turned speculative_turn OFF (it starts replying before the turn is confirmed).

## INTERNAL TEST MODE: AI denial (2026-12-14), MUST REMOVE before any real seller
- At the user's request, for the side-by-side test against human reps, both FUS agents now stay in character as Sam if asked "are you an AI/robot?" (ElevenLabs version agtvrsn_3601m9tc0w2ceq3rvbyn6028sha7; Bland template bland-fus-call-template.json, rule "INTERNAL TEST MODE").
- Only for calls to team members (Oscar / ACQ) who know it's an AI. Before any call to a real seller: delete the INTERNAL TEST MODE line from both and set the real disclosure policy.

## Correction (2026-12-14): Bland "training"
Bland's Model Garden training does NOT fine-tune the agent's brain. It trains Oatmeal, Bland's simulated CALLER, on our recorded Bland calls (caller audio → speaker references), so practice calls sound like real sellers. Bland's agent LLM can't be chosen or fine-tuned. Sam improves only through the prompt, knowledge base and settings.

## Accuracy test 1: real pass-off call (2026-12-14)
Libet's 14-min FUS call with Jimmy Duggins (Podio comm 3403360834, qualified ULTRA pass-off), played into a phone call to a silent listener agent on each platform. Results in docs/ai-voice-research/accuracy-test/ (gitignored: real seller PII).
- Transcript agreement with ElevenLabs-on-file reference: ElevenLabs phone 94.1% (understated: it writes numbers as digits), Bland 92.5%.
- Bland misheard: "Jimmy"→"Dima" (opening), "missed payments"→"mispayments", "Libet"→"Libby". ElevenLabs phone: "salon suite"→partly "laundry room".
- FUS fields (25): both got every hard fact (address, 4/2.5/2,390, 8/10, kitchen + solar, $270k, Feb 2, no lien, no bankruptcy, $350k bottom line, sole decision-maker, pass-off = Yes). ElevenLabs kept the missed payments in motivation; Bland dropped them and guessed occupancy. Temperature (Libet: ULTRA): ElevenLabs HOT, Bland WARM.
- Cost of the test ≈ $5.35. Silent-listener agent: agent_5801m9tck7pvfb1a6bgsre6798jb (skip_turn every turn, works). 727-284-6518 restored to the CRM inbound hook afterwards.

## Accuracy batch (2026-12-14): 5 real pass-off calls, fields graded against the reps' Podio entries
Calls: Conyers, Harrisburg, Oak Brook (not qualified), Mount Juliet, and Jimmy Duggins (Atlanta). Each was played down a real phone line to silent listeners. Graded only on fields that had a Podio value; facts not said on the call were excluded.
- ElevenLabs (phone + built-in data collection, Sonnet 5.5): 93/102 correct (91%), 7 wrong, 1 missed, 1 partial
- AssemblyAI (file) + Claude Sonnet 5.5 extraction: 89/99 correct (90%), 4 wrong, 6 partial
- Bland (phone + analyze): 78/102 correct (76%), 9 wrong, 6 missed, 9 partial
- Transcript agreement against ElevenLabs Scribe-on-file: EL phone 89–94%, AAI 86–91%, Bland 85–89%. This measure favours ElevenLabs, because the reference is ElevenLabs' own transcriber.
- Bland's errors: answered "listed with agent = Yes" when the seller said no; said "no bankruptcy" when one was filed and dismissed; heard "30" as 30 months behind (it was $30k past due); dropped principal and past-due figures; marked a seller who asked for a callback as pass-off; took the rep's name for the seller's.
- Shared errors: invented a relocation state/city; temperature disagreed with Podio on 3/5 calls (Podio may have changed after the call).
- Tuning applied: FUS agent turn_timeout 10s, 3s filler, end_call tool added (it had none), 29 keyterms; Bland template keyterms; extraction rules in fus-extraction-spec.md.
- Data: accuracy-test/batch-2026-12-14/ (gitignored, PII).

## Voice + latency (2026-12-14, after Oscar's tests)
- User picked library voice **Nick – Casual Professional** (xKhbyU7E3bC6T89Kn26c) over the generic default; stability 0.4.
- Response gap on Oscar's ElevenLabs call (conv_7701…): turn-end wait 0.2–1.4 s (patient) + LLM first token 0.55–2.05 s (Sonnet 5.5) + TTS first audio 0.56–0.93 s (Eleven v4) = about 1.5–3.5 s.
- Changed: TTS eleven_v4 → eleven_v4_turbo (the real-time model); filler "mm-hmm/okay/gotcha" at 1.5 s (was 3 s).
- Kept: patient turn-taking and speculative turn off (they fixed the jump-in dropouts). Next lever if still slow: LLM Sonnet 5.5 → Haiku 5.5.

## Prompt split into procedures (2026-12-15), PUBLISHED on both ElevenLabs agents
- Main Sam (agent_8801…) version agtvrsn_3801m9v4at2se3sbqf2pr3cm5mzn: prompt 8,133 -> 4,213 chars. Expressive copy (agent_5301…) version agtvrsn_6701m9v4c9vjfceb3sgeawxm2syh.
- 5 procedures: Handle call direction and opening; Redirect off-track seller (Oscar's rule); Qualify seller and execute pass-off (+ temperature rule); Fast-track urgent sellers; Money-block pushback.
- Kept always-on in the prompt: ask the sale date on any foreclosure mention, direct answer to "can you help?", max 3-item lists, one-line email read-back, always get a 1-10 condition number, no bad-line move during grief/foreclosure, never confirm the letter offer.
- The Architect's half-finished draft had dropped the Oscar fixes; they were added back before publishing. No simulation tests were run yet (user: no calls for now).

## Greeting before pickup (found 2026-12-15)
- ElevenLabs Oscar call: Sam's opener started 1s after Twilio connected; the callee's first sound was at 19s and "Hi, this is Linda" at 25s, so the opener played to nobody (call screening/pickup delay). ElevenLabs speaks first_message as soon as the line connects.
- Bland had wait_for_greeting=true and waited for "Hello!"; its glitch was a restart when the opener collided with the hello.
- Proposed fix (not yet applied): ElevenLabs first_message empty so Sam waits for "hello", opener moved to the prompt, plus a short "Hello?" if nobody speaks after a few seconds; voicemail detection on.
- APPLIED 2026-12-15 (both ElevenLabs agents, published): first_message empty + initial_wait_time 3s (Sam waits for hello, says "Hello?" into silence), single "Hey Linda" opener in the prompt, never restart the opener, voicemail_detection tool (no message left), turn_eagerness patient -> normal for snappier replies. Bland template: single-hey first_sentence + never-restart rule (wait_for_greeting already true). Untested on a live call yet.

## Empathy fixes after the user's expressive test call (2026-12-15, conv_4301m9vb0e5wfbev0yx8p3710fm4), PUBLISHED on both agents
- Found: the static "Okay..." filler fired after sad news (slow turns = procedure load / long reply); Sam gave one sympathy line then re-asked the same money question 4x word for word.
- Fixes: soft-timeout filler now LLM-generated to match emotion ("Oh no..." for bad news, never "Okay"), max 1 per turn; new procedure "Seller shares something sad or personal" (real reaction + one caring question first, bridge back through what they said, never repeat a question verbatim, short ack for repeated stories, 3rd detour = Oscar soft redirect, no bad-line move on grief/illness/losing the house); 2 always-on lines in the prompt.
- Same call confirmed: wait-for-hello worked (one "Hello?", then one "Hey Linda"), most replies ~0.5s LLM TTFB.
- Not yet ported to the Bland template.

## Research 2026-12-15: can Sam cut in on a 30s+ rant natively? NO
- ElevenLabs docs (conversation-flow, client-to-server events) have no "max caller speech" / barge-in-on-user setting. Agent only speaks when turn detection ends the user's turn.
- Native levers only: turn_eagerness (eager/normal/patient; can differ per workflow node), turn_timeout (silence only), interruptions (user->agent only).
- Client-to-server events (contextual_update, user_message, user_activity) need our own websocket bridge (rejected: user wants no added overhead); user_message mid-speech behaviour is undocumented.
- Decision: no bridge. Handle rants in the prompt: step in at the first pause after a long off-topic story.

## Own voice agent on raw ElevenLabs APIs (2026-12-15) — BUILT, not yet called
Code: app/voice_agent/ (g711, playout, stt, tts, llm, session, routes, prompts/). Tests: tests/test_voice_agent.py (21, offline).
Pipeline: Twilio <Connect><Stream> → Scribe v3 Live (ulaw_8000, manual commit, turn_probability) → our turn manager → Claude Sonnet 5.5 (between_tools, cached prompt w/ script+all procedures+NEPQ, prewarmed while ringing) → eleven_v4_turbo text-to-dialogue WS (Nick, pcm_16000→μ-law) → our 20 ms playout clock (office bed mixed, Twilio marks for heard-text).
Beyond ElevenAgents: speculative drafts (no audio before turn end), "yeah." not a turn unless Sam asked yes/no, trailing "and/so/um" holds 1.5 s, backchannels never interrupt Sam, monologue cut-in (25 s off-topic / 60 s cap, never grief/foreclosure, at a micro-pause), no mid-call procedure loads, call-state tracker (Haiku 5.5, off critical path) injects missing script fields + contradictions, pre-rendered opener/"Hello?"/fillers, own stereo recording.
Test-only: POST /api/voice-agent/test-call (admin, VOICE_AGENT_TEST_NUMBERS allowlist). Env: ELEVENLABS_API_KEY, VOICE_AGENT_TEST_NUMBERS, VOICE_AGENT_FROM, optional VOICE_AGENT_AMBIENCE (office WAV; default = synthetic room tone), VOICE_AGENT_TRACKER_MODEL, VOICE_AGENT_TTS_FORMAT.
Unverified until first call: stability via voice_settings on the dialogue WS; ulaw/pcm format on that WS; Scribe turn_probability quality at 8 kHz; nginx WS upgrade for /api/voice-agent/media on the box.
Rant cut-in revised (2026-12-15, user's design): we time the seller's continuous floor; at VOICE_AGENT_RANT_CHECK_SECS (default 60; Oscar's rule was 30) ONE Haiku 5.5 check (VOICE_AGENT_RANT_MODEL) returns {interrupt, sensitive, on_topic, gist}; yes → cut in at next micro-pause (≤6 s, else talk over) opening with a pre-rendered "{Name}…" clip, then restate gist + one closed question; no/sensitive/error → recheck every 20 s. Research: no product/framework does agent-initiated interruption; call-centre training = name first, restate, closed question, never cut off someone explaining the problem.
