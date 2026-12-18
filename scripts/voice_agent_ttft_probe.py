"""Claude time-to-first-word test: the live request, then the same with ONE thing changed.
Run from the CRM folder: .venv/bin/python /path/ttft_probe.py [runs]"""
import asyncio, json, os, statistics as st, sys, time
sys.path.insert(0, ".")
from dotenv import load_dotenv
load_dotenv(".env", override=True)
from app.config import get_settings
from app.voice_agent import llm as L

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 8
key = (os.environ.get("anthropic_voice") or "").strip() or get_settings().anthropic_api_key
LEAD = {"seller_first_name": "Linda", "street": "Maple Street", "call_direction": "outbound", "hbs_name": "Mike",
        "lead_channel": "got our letter", "beds": "3", "baths": "2", "sqft": "1,400", "listed": "No", "tone": "on"}
FULL = L.build_system(LEAD)
STATIC, LEADBLOCK = FULL[0]["text"], FULL[1]["text"]

def system(chars=None):
    s = STATIC if chars is None else STATIC[:chars]
    return [{"type": "text", "text": s, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": LEADBLOCK}]

HIST = [
    ("user", "Hello?"),
    ("assistant", "<say>Hey Linda, it's just Sam with Auction-Proof. I noticed you reached out about possibly selling the place on Maple Street, right..?</say>"),
    ("user", "Yeah, yeah. I think so."),
    ("assistant", "<say>Okay yeah, I just had a few minutes between meetings to get back to you. Is now still an okay time?</say>"),
    ("user", "Right now it's fine. Yeah, I got a few minutes."),
    ("assistant", "<say>Cool. Real quick, in case we get cut off, what's a good email for you?</say>"),
    ("user", "It's linda at example dot com."),
]
NOTE = ("CALL STATE (private, never read aloud): collected so far: email. Still needed, in script order: best phone number, "
        "why they reached out, what had them thinking about selling, timeline, who is on title, beds/baths/square feet check, "
        "condition 1 to 10, big problems, updates, motivation, total owed, main loan, behind or not, asking price. "
        "Ask the next one only. One question per reply. Speak only inside <say>.")

def messages():
    m = [{"role": r, "content": c} for r, c in HIST]
    m[-1] = {"role": "user", "content": [{"type": "text", "text": HIST[-1][1], "cache_control": {"type": "ephemeral"}}]}
    m.append({"role": "system", "content": NOTE})
    return m

def params(**kw):
    p = dict(model=L.MODEL, max_tokens=600, system=system(), tools=L.REPLY_TOOLS, messages=messages(),
             thinking={"type": "between_tools"}, output_config={"effort": "medium"},
             betas=[L.FALLBACK_BETA], fallbacks="default")
    for k, v in kw.items():
        if v is None: p.pop(k, None)
        else: p[k] = v
    return p

LOW = {"effort": "low"}
VARIANTS = {
    "A live settings (38k prompt)":        params(),
    "B no actions attached":               params(tools=None),
    "C effort low":                        params(output_config=LOW),
    "D fallback option off":               params(betas=None, fallbacks=None),
    "E max reply length 160":              params(max_tokens=160),
    "F prompt ~16k tokens":                params(system=system(45000)),
    "G prompt ~4k tokens":                 params(system=system(11500)),
    "H no actions+low+no fallback (38k)":  params(tools=None, output_config=LOW, betas=None, fallbacks=None),
    "I same as H, prompt ~4k tokens":      params(tools=None, output_config=LOW, betas=None, fallbacks=None, system=system(11500)),
}

async def one(client, p):
    net = {}
    L._TRACE.set(net)
    t0 = time.perf_counter()
    r = {"headers": None, "first": None, "say": None}
    text = ""
    beta = "betas" in p
    ctx = client.beta.messages.stream(**p) if beta else client.messages.stream(**p)
    async with ctx as s:
        r["headers"] = (time.perf_counter() - t0) * 1000
        async for ev in s:
            if getattr(ev, "type", "") == "content_block_delta" and getattr(ev.delta, "type", "") == "text_delta" and ev.delta.text:
                if r["first"] is None: r["first"] = (time.perf_counter() - t0) * 1000
                text += ev.delta.text
                if r["say"] is None and "<say>" in text and len(text.split("<say>", 1)[1].strip()) > 0:
                    r["say"] = (time.perf_counter() - t0) * 1000
        fin = await s.get_final_message()
    r["total"] = (time.perf_counter() - t0) * 1000
    u = fin.usage
    r.update(cache_read=getattr(u, "cache_read_input_tokens", 0), cache_write=getattr(u, "cache_creation_input_tokens", 0),
             inp=u.input_tokens, out=u.output_tokens, stop=fin.stop_reason, text=text[:90],
             tools=[b.name for b in fin.content if getattr(b, "type", "") == "tool_use"], http=net.get("http"))
    return r

async def main():
    client = L.shared_client(key)
    res = {k: [] for k in VARIANTS}
    for k, p in VARIANTS.items():                       # prime every cache; not counted
        try:
            r = await one(client, p)
            print("prime", k, "| first %.0f ms | cache read %s write %s | %s" % (r["first"] or -1, r["cache_read"], r["cache_write"], r["text"][:50]), flush=True)
        except Exception as e:
            print("prime FAILED", k, type(e).__name__, str(e)[:200], flush=True); res[k] = None
    await asyncio.sleep(3)
    for i in range(RUNS):
        for k, p in VARIANTS.items():
            if res[k] is None: continue
            try:
                res[k].append(await one(client, p))
            except Exception as e:
                print("run failed", k, type(e).__name__, str(e)[:160], flush=True)
            await asyncio.sleep(0.4)
        print("round", i + 1, "done", flush=True)
    print("\n%-38s %3s %8s %6s %6s %8s %8s %7s %5s" % ("variant", "n", "median", "min", "max", "headers", "1st word", "cached", "out"))
    for k, rs in res.items():
        if not rs: print("%-38s  no data" % k); continue
        f = [r["first"] for r in rs if r["first"]]; h = [r["headers"] for r in rs]; s_ = [r["say"] for r in rs if r["say"]]
        print("%-38s %3d %8.0f %6.0f %6.0f %8.0f %8.0f %7d %5.0f" % (k, len(f), st.median(f), min(f), max(f), st.median(h),
              st.median(s_) if s_ else -1, st.median([r["cache_read"] for r in rs]), st.median([r["out"] for r in rs])))
    json.dump(res, open("/home/ubuntu/va_tmp/ttft_probe.json", "w") if os.path.isdir("/home/ubuntu/va_tmp") else open("ttft_probe.json", "w"))

asyncio.run(main())
