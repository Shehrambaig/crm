"""Our own phone voice agent ("Sam"), built on the raw ElevenLabs APIs instead of the
hosted ElevenAgents platform.

Pipeline (one asyncio task group per call):

    Twilio <Connect><Stream>  --mu-law 8k-->  Scribe v3 Live realtime STT (turn prediction)
          ^                                          |
          |                                   turn manager (when has the seller finished?)
          |                                          v
    playout clock (20 ms frames,  <--mu-law--  ElevenLabs TTS (eleven_v4_turbo)  <--text--  Claude
    office ambience mixed under)

Modules:
    g711       mu-law encode/decode + mixing helpers (pure Python, no audioop)
    playout    real-time 20 ms frame clock that keeps background ambience continuous
    prompts    Sam's system prompt, procedures, FUS script and NEPQ knowledge
    stt        Scribe v3 Live WebSocket client
    tts        ElevenLabs TTS WebSocket client
    llm        Claude streaming brain + tools (end_call, voicemail)
    session    the per-call orchestrator (turn-taking, barge-in, fillers, rant cut-in)
    routes     FastAPI: start a test call, the Twilio media WebSocket, status callbacks
    store      crm.voice_agent_calls (transcript + timings per call)
"""

# The CRM's Settings read .env into a typed object only; this package reads its keys
# (ELEVENLABS_API_KEY, VOICE_AGENT_*) from the environment, so load .env without
# overriding anything already set (systemd EnvironmentFile on the box wins).
from dotenv import load_dotenv as _load_dotenv

_load_dotenv(override=False)
