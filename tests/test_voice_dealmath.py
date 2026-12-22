"""The pass-off deal formula (app/voice_agent/dealmath.py)."""
from app.voice_agent import dealmath as dm


def test_value_prefers_zillow_and_drops_far_off_propstream():
    v = dm.market_value(zillow=200_000, realtor=190_000, propstream=120_000)
    assert v.amount == 200_000 and v.source == "zillow" and v.confidence == "high"
    assert dm.market_value(realtor=150_000, propstream=148_000).source == "realtor"
    assert dm.market_value(propstream=90_000).source == "propstream"
    assert dm.market_value().amount is None


def test_seller_number_wins_over_estimates():
    assert dm.estimate_owed(seller_total=120_000, principal=90_000, propstream_open=80_000) == dm.Owed(120_000, "seller")
    est = dm.estimate_owed(principal=100_000, months_behind=4, payment=1_000)
    assert est.source == "estimate" and est.amount == 100_000 + 4_000 + dm.FORECLOSURE_FEES
    assert dm.estimate_owed(propstream_open=70_000).source == "propstream"
    assert dm.estimate_owed(paid_off=True, propstream_open=70_000).amount == 0


def test_three_bands():
    # share = (owed + repairs + $30k costs) / value
    assert dm.evaluate(200_000, 100_000, condition=9).band == "pass"          # 65%
    assert dm.evaluate(200_000, 170_000, condition=9).band == "borderline"    # 100%
    assert dm.evaluate(200_000, 195_000, condition=9).band == "borderline"    # 112.5%
    assert dm.evaluate(200_000, 230_000, condition=9).band == "stop"          # 130%


def test_underwater_creative_deal_is_borderline_not_stop():
    v = dm.evaluate(200_000, 230_000, condition=9, creative_ok=True)
    assert v.band == "borderline" and any("subject-to" in r for r in v.reasons)


def test_condition_and_big_problems_cost_money():
    good = dm.evaluate(200_000, 145_000, condition=9)                 # 87.5% -> pass
    rough = dm.evaluate(200_000, 145_000, condition=3)                # +6% -> 93.5% -> borderline
    worse = dm.evaluate(200_000, 145_000, condition=3, big_problems=True)
    assert good.band == "pass" and rough.band == "borderline" and worse.repairs > rough.repairs


def test_unknown_numbers_are_not_a_stop():
    assert dm.evaluate(None, 100_000).band == "unknown"
    assert dm.evaluate(200_000, None).band == "unknown"


def test_offer_range_never_below_what_they_owe():
    v = dm.evaluate(200_000, 140_000, condition=9)
    lo, hi = v.offer_range
    assert lo >= 140_000 and hi <= 200_000 * dm.OFFER_HIGH
    assert dm.evaluate(200_000, 160_000, condition=9).offer_range is None   # owed above the top of the range
    assert "BORDERLINE" in dm.evaluate(200_000, 170_000).note()


def test_costs_are_30k_but_capped_on_cheap_houses():
    assert dm.evaluate(200_000, 100_000, condition=9).costs == 30_000
    assert dm.evaluate(100_000, 50_000, condition=9).costs == 15_000      # 15% of value
    assert dm.evaluate(52_800, 46_762, condition=9).band != "stop"         # a sold deal a flat $30k stopped


def test_market_numbers_missing_change_nothing():
    assert dm.market_factor().factor == 1.0
    a, b = dm.evaluate(200_000, 145_000, condition=9), dm.evaluate(200_000, 145_000, condition=9, pending=None, sold_30=None)
    assert a == b and a.market_factor == 1.0


def test_weak_slowing_market_discounts_the_value():
    m = dm.market_factor(pending=10, dom=120, sold_30=5, sold_90=45, sold_180=90)
    assert m.condition_discount == 0.10 and m.velocity_discount == 0.10 and m.factor == 0.81
    assert dm.market_factor(pending=35, dom=20, sold_30=14, sold_90=45, sold_180=90).factor == 1.0   # healthy
    assert dm.market_factor(sold_30=0, sold_90=3, sold_180=6).velocity_discount == 0                # too few sales to read
    assert dm.market_factor(pending=0, dom=999, sold_30=0, sold_90=300, sold_180=600).factor >= 1 - dm.MARKET_CAP
    v = dm.evaluate(200_000, 145_000, condition=9, pending=10, dom=120, sold_30=5, sold_90=45, sold_180=90)
    assert v.band == "borderline" and v.market_factor == 0.81 and any("market" in r for r in v.reasons)
