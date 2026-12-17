"""Policy tests for the Numbers Hub (app/number_admin.py) and the assignment-aware
inbound routing helpers (twilio_routes._assigned_emails / _dial_list). Pure
functions only — the Twilio walkers and SQL around them stay thin."""
from __future__ import annotations

from app import number_admin as na
from app.twilio_routes import _assigned_emails, _dial_list

ROSTER = [
    {"email": "ali@x.com", "department": "Acquisitions"},
    {"email": "dana@x.com", "department": "Disposition"},
    {"email": "tess@x.com", "department": "Transaction Coordinator"},
    {"email": "solo@x.com", "department": None},  # prefs-only user, no Podio row
]


# ------------------------------------------------------------ inbound routing ---

def test_unassigned_number_rings_everyone():
    assert _assigned_emails(None, ROSTER) == [r["email"] for r in ROSTER]


def test_agent_line_rings_only_its_owner_even_if_pool_opted_out():
    # the owner isn't in the opted-in roster rows at all — still rings them
    assign = {"kind": "agent", "target": "vip@x.com"}
    assert _assigned_emails(assign, ROSTER) == ["vip@x.com"]


def test_department_line_rings_department_members_case_insensitive():
    assign = {"kind": "department", "target": "disposition"}
    assert _assigned_emails(assign, ROSTER) == ["dana@x.com"]


def test_empty_department_falls_back_to_full_roster():
    assign = {"kind": "department", "target": "Marketing"}
    assert _assigned_emails(assign, ROSTER) == [r["email"] for r in ROSTER]


def test_campaign_label_does_not_change_routing():
    assign = {"kind": "campaign", "target": "July mailer"}
    assert _assigned_emails(assign, ROSTER) == [r["email"] for r in ROSTER]


def test_blank_target_falls_back():
    assert _assigned_emails({"kind": "agent", "target": "  "}, ROSTER) == \
        [r["email"] for r in ROSTER]


# -------------------------------------------------- Twilio 10-target dial cap ---

def test_dial_list_caps_at_ten_and_online_agents_survive_the_cut():
    emails = [f"agent{i:02d}@x.com" for i in range(13)]
    pres = {"agent12@x.com": {"online": True}}  # alphabetically last, but tab open
    targets = _dial_list(emails, pres, "")
    assert len(targets) == 10
    assert targets[0] == {"client": "agent_agent12"}  # online rings first, never dropped


def test_dial_list_reserves_room_for_pstn_forwards():
    emails = [f"agent{i:02d}@x.com" for i in range(13)]
    targets = _dial_list(emails, {}, "+15551230001, +15551230002")
    assert len(targets) == 10
    assert targets[-2:] == [{"number": "+15551230001"}, {"number": "+15551230002"}]


def test_dial_list_dedupes_identities_case_insensitively():
    targets = _dial_list(["B@x.com", "a@x.com", "b@x.com"], {}, "")
    assert targets == [{"client": "agent_a"}, {"client": "agent_b"}]


def test_dial_list_empty_roster_still_rings_pstn_forwards():
    assert _dial_list([], {}, "+15551230001") == [{"number": "+15551230001"}]


# ---------------------------------------------------------------- cost bucket ---

OWNED = {"6624304416": "+16624304416", "7275550100": "+17275550100"}


def _call(frm, to, dur, price, when="Mon, 06 Jul 2026 15:45:01 +0000"):
    return {"from": frm, "to": to, "duration": str(dur), "price": price, "start_time": when}


def _msg(frm, to, price, when="Mon, 06 Jul 2026 15:45:01 +0000"):
    return {"from": frm, "to": to, "price": price, "date_sent": when}


def test_bucket_attributes_outbound_by_from_and_inbound_by_to():
    rows = na.bucket_usage(OWNED, [
        _call("+16624304416", "+16015550123", 60, "-0.0140"),   # outbound from ours
        _call("+16015550123", "+16624304416", 30, "-0.0085"),   # inbound to ours
    ], [])
    out = rows[("+16624304416", "2026-07-06")]
    assert out["calls_out"] == 1 and out["calls_in"] == 1
    assert out["voice_secs"] == 90
    assert round(out["voice_cost"], 4) == 0.0225


def test_bucket_skips_client_legs_and_unknown_numbers():
    rows = na.bucket_usage(OWNED, [
        _call("client:agent_dev", "+16015550123", 60, "-0.014"),  # browser leg, no our-number end
        _call("+15555550123", "+15555550999", 60, "-0.014"),      # not ours at all
    ], [])
    assert rows == {}


def test_bucket_handles_unpriced_and_unparseable_records():
    rows = na.bucket_usage(OWNED, [
        _call("+16624304416", "+16015550123", 10, None),          # still rating
        _call("+16624304416", "+16015550123", 10, "-0.007", when="not a date"),
    ], [
        _msg("+17275550100", "+16015550123", None),
        _msg("+16015550123", "+17275550100", "-0.0079"),
    ])
    voice = rows[("+16624304416", "2026-07-06")]
    assert voice["calls_out"] == 1 and voice["voice_cost"] == 0.0
    sms = rows[("+17275550100", "2026-07-06")]
    assert sms["sms_out"] == 1 and sms["sms_in"] == 1
    assert round(sms["sms_cost"], 4) == 0.0079


# ------------------------------------------------------------------ telemetry ---

def test_finish_telemetry_rates_and_thresholds():
    tele = {
        "a": {**na._blank_tele(), "dials": 100, "connected": 40, "human": 2, "screened": 4,
              "silent": 4, "sms_sent": 50, "sms_delivered": 45, "stops": 1},
        "b": na._blank_tele(),  # a silent number: no divide-by-zero, no fake zeros
    }
    out = na.finish_telemetry(tele)
    a = out["a"]
    assert a["answer_pct"] == 40
    assert a["human_pct"] is None          # AMD screened < 5 calls -> not enough signal
    assert a["silent_pct"] == 10
    assert a["delivered_pct"] == 90
    assert a["stop_pct"] == 2.0
    b = out["b"]
    assert b["answer_pct"] is None and b["delivered_pct"] is None


# ------------------------------------------------------------- classification ---

def test_trust_product_classification():
    assert na.classify_trust_product("SHAKEN/STIR trust product") == "shaken"
    assert na.classify_trust_product("CNAM — 360 Home Offers") == "cnam"
    assert na.classify_trust_product("Voice Integrity") == "voice_integrity"
    assert na.classify_trust_product("Secondary Customer Profile") is None
    assert na.classify_trust_product(None) is None


def test_geo_and_pricing_buckets():
    assert na.state_for("+16624304416") == "MS"
    assert na.state_for("+17275550100") == "FL"
    assert na.state_for("+18005550100") is None       # toll-free has no state
    assert na.number_type("+18885550100") == "toll free"
    assert na.number_type("+16624304416") == "local"
