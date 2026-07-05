"""AI call-prep helper — per-lead-type assistance via the Anthropic Claude API.

Given a seller lead's situation + notes, generates a tight, grounded call-prep
(opening, discovery questions, likely objections, next-best-action) tailored to the
lead type (Probate / Foreclosure / Divorce / Title / Bankruptcy / …).

Model defaults to Sonnet 4.6 (fast + cost-effective for a high-frequency tool);
override with CRM_AI_MODEL (e.g. claude-opus-4-8 for max quality, claude-haiku-4-5
for max speed). Optionally traced through the team's existing Langfuse.
"""
from __future__ import annotations

import asyncio

from anthropic import AsyncAnthropic

from app.config import get_settings

# Optional, version-tolerant Langfuse tracing — no-op if not installed/configured.
try:
    from langfuse import observe  # langfuse 3.x / 4.x
except Exception:  # noqa: BLE001
    try:
        from langfuse.decorators import observe  # langfuse 2.x
    except Exception:  # noqa: BLE001
        def observe(*_a, **_k):  # type: ignore[misc]
            def deco(f):
                return f
            return deco

_client: AsyncAnthropic | None = None
_lock = asyncio.Lock()

KINDS = [
    "Auto", "Probate", "Foreclosure", "Divorce", "Title Issue",
    "Bankruptcy", "Tax Delinquent", "Vacant / Inherited", "Tired Landlord",
]


class AiError(RuntimeError):
    pass


async def _get_client() -> AsyncAnthropic:
    global _client
    async with _lock:
        if _client is None:
            s = get_settings()
            if not s.anthropic_api_key:
                raise AiError("ANTHROPIC_API_KEY not configured")
            _client = AsyncAnthropic(api_key=s.anthropic_api_key)
    return _client


SYSTEM = """You are an expert acquisitions coach for a real-estate cash-home-buying / \
wholesaling team (360homeoffers). You prep an agent for a live seller call.

Given a lead's situation and notes, produce a TIGHT, scannable call-prep the agent can \
read at a glance. Use a consultative, NEPQ-style tone (curious, low-pressure, \
problem-aware). Ground everything strictly in the provided facts — never invent details \
about the seller, the property, or prior conversations. If a key fact is missing, frame \
it as a question to ask rather than assuming.

Output GitHub-flavored markdown with exactly these four sections and nothing else:
**Opening** — one or two sentences to open the call, tailored to their situation.
**Discovery** — 3–5 specific questions to uncover motivation, timeline, condition, and price.
**Objections** — the 2–3 most likely objections for this situation, each with a one-line response.
**Next best action** — the single most valuable next step.

Keep it under ~250 words. No preamble and no closing remarks."""


def _build_prompt(ctx: dict, kind: str) -> str:
    lens = "" if kind in ("", "Auto") else (
        f"Situation lens: {kind}. Tailor the guidance to a {kind.lower()} seller.\n"
    )
    rows = []
    for label, key in [
        ("Name", "name"), ("Lead status", "lead_status"), ("Temperature", "temperature"),
        ("Market", "market"), ("Lead source", "source"), ("Property", "address"),
        ("Asking price", "asking_price"), ("Motivation", "motivation"),
        ("Offer status", "offer_status"), ("Latest conversation notes", "latest_conv"),
        ("AI summary", "ai_summary"),
    ]:
        v = ctx.get(key)
        if v:
            rows.append(f"- {label}: {v}")
    facts = "\n".join(rows) or "- (no details on file yet)"
    return f"{lens}\nSeller lead facts:\n{facts}\n\nProduce the call-prep."


@observe(name="lead-call-prep")
async def generate_lead_assist(ctx: dict, kind: str = "Auto") -> str:
    client = await _get_client()
    s = get_settings()
    params: dict = {
        "model": s.crm_ai_model,
        "max_tokens": 1400,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": _build_prompt(ctx, kind)}],
    }
    # effort/thinking are supported on Sonnet 4.6 + Opus, but error on Haiku 4.5.
    if "haiku" not in s.crm_ai_model:
        params["thinking"] = {"type": "disabled"}
        params["output_config"] = {"effort": "low"}
    try:
        resp = await client.messages.create(**params)
    except Exception as e:  # noqa: BLE001
        raise AiError(str(e)[:300])
    return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
