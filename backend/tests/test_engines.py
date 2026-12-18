from datetime import datetime, timedelta

import pytest

from app.modules import devices as dev, mules, risk_engine as eng, synthetic

NOW = datetime(2026, 6, 1, 14, 0)


def normal_history(n=30, med=1500):
    return [(NOW - timedelta(days=i % 40 + 1, hours=i % 5), med * (0.5 + (i % 7) / 7), f"BEN{i % 4}") for i in range(n)]


def base_ctx(**kw):
    c = eng.Context(history=normal_history(), known_devices={"dev-home": NOW - timedelta(days=100)}, trusted_devices={"dev-home"},
                    beneficiary_added_at={f"BEN{i}": NOW - timedelta(days=60) for i in range(4)})
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def txn(amount, ben="BEN0", device="dev-home", ts=NOW, **kw):
    return eng.TxnInput("T1", "C1", "A1", ben, amount, ts, device, **kw)


def test_normal_payment_is_low():
    r = eng.assess(txn(1400), base_ctx())
    assert r["band"] == "low" and r["recommended_action"] == "allow"


def test_brief_scenario_new_device_new_beneficiary_95k_rapid_is_high():
    c = base_ctx()
    c.known_devices["atk"] = NOW - timedelta(minutes=30)
    c.beneficiary_added_at["MULE1"] = NOW - timedelta(minutes=12)
    c.history += [(NOW - timedelta(minutes=m), 20000, "OTHER_NEW") for m in (3, 6, 9)]
    c.recent_logins = [{"ts": NOW - timedelta(hours=2), "event_type": "password_reset", "success": True, "device_hash": "atk", "lat": None, "lon": None, "risk_score": 40}]
    r = eng.assess(txn(95000, "MULE1", "atk"), c)
    assert r["band"] == "high" and r["recommended_action"] in ("hold_for_review", "escalate_to_investigator")
    codes = {i["code"] for i in r["indicators"]}
    assert {"new_device", "amount_extreme", "first_payment_to_beneficiary"} <= codes
    assert "₹95,000" in r["explanation"] and r["policy_note"]


def test_single_weak_signal_never_blocks():
    c = base_ctx()
    r = eng.assess(txn(1500, device="brand-new-phone"), c)
    assert r["band"] == "low"


def test_single_category_evidence_capped_below_high():
    c = base_ctx()
    c.history += [(NOW - timedelta(minutes=m), 100, "BEN0") for m in (1, 2, 3, 4, 5, 6)]  # velocity only
    r = eng.assess(txn(100), c)
    assert r["band"] != "high"


def test_trusted_device_scam_style_payment_gets_stepup_not_hold():
    c = base_ctx()
    c.beneficiary_added_at["NEW"] = NOW - timedelta(minutes=10)
    r = eng.assess(txn(40000, "NEW"), c)
    assert r["band"] == "medium" and r["recommended_action"] == "step_up_authentication"
    assert r["components"]["trusted_context_cap_applied"]


def test_familiar_payee_large_amount_not_flagged():
    c = base_ctx()
    c.history.append((NOW - timedelta(days=30), 12000, "LANDLORD"))
    c.beneficiary_added_at["LANDLORD"] = NOW - timedelta(days=90)
    assert eng.assess(txn(12000, "LANDLORD"), c)["band"] == "low"


def test_cold_start_is_gentle():
    c = eng.Context(known_devices={"d": NOW - timedelta(days=2)}, trusted_devices={"d"})
    r = eng.assess(eng.TxnInput("T", "C", "A", "B", 2000, NOW, "d"), c)
    assert r["band"] in ("low", "medium") and "amount_extreme" not in {i["code"] for i in r["indicators"]}


def test_impossible_travel_is_one_signal_only():
    c = base_ctx(recent_logins=[{"ts": NOW - timedelta(minutes=20), "event_type": "login", "success": True, "device_hash": "dev-home", "lat": 19.07, "lon": 72.88, "risk_score": 0}])
    r = eng.assess(txn(1400, lat=51.5, lon=-0.12), c)
    assert "impossible_travel" in {i["code"] for i in r["indicators"]} and r["band"] != "high"


def test_scores_are_bounded_and_deterministic():
    r1, r2 = eng.assess(txn(5000), base_ctx()), eng.assess(txn(5000), base_ctx())
    assert 0 <= r1["score"] <= 100 and r1["score"] == r2["score"]


def test_ml_anomaly_ranks_extremes_higher():
    m = eng.get_model()
    normal = eng.features(txn(1400), base_ctx())
    odd = eng.features(txn(500000, "X", "atk"), base_ctx())
    assert m.score(odd) > m.score(normal)


# ---------------- account takeover
def login_ctx(**kw):
    c = dev.LoginContext(devices={"home": {"first_seen": NOW - timedelta(days=200), "trusted": True, "revoked": False}})
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def test_trusted_device_login_low():
    r = dev.assess_login(dev.LoginInput("C1", NOW, device_hash="home"), login_ctx())
    assert r["band"] == "low" and r["score"] == 0


def test_new_phone_alone_is_not_high_and_vpn_not_scored():
    r = dev.assess_login(dev.LoginInput("C1", NOW, device_hash="phone2", ip_is_proxy=True), login_ctx())
    assert r["band"] != "high" and "VPN" in r["explanation"] and "proxy" not in {i["code"] for i in r["indicators"]}


def test_reset_then_new_device_after_failures_is_high():
    c = login_ctx(recent_events=[
        {"ts": NOW - timedelta(minutes=50 + i), "event_type": "login", "success": False, "device_hash": "x"} for i in range(4)] +
        [{"ts": NOW - timedelta(hours=1), "event_type": "password_reset", "success": True, "device_hash": "x"}])
    r = dev.assess_login(dev.LoginInput("C1", NOW, device_hash="atk"), c)
    assert r["band"] == "high" and r["notify_customer"] and "step_up" in r["recommended_action"]


def test_sim_change_signal_then_new_device():
    c = login_ctx(recent_events=[{"ts": NOW - timedelta(hours=5), "event_type": "sim_change", "success": True, "device_hash": None}])
    r = dev.assess_login(dev.LoginInput("C1", NOW, device_hash="atk"), c)
    assert "sim_change_then_new_device" in {i["code"] for i in r["indicators"]}


def test_device_shared_by_many_customers():
    r = dev.assess_login(dev.LoginInput("C1", NOW, device_hash="farm"), login_ctx(device_customer_count=5))
    assert "device_many_accounts" in {i["code"] for i in r["indicators"]}


# ---------------- mules
def T(s, r, a, mins):
    return {"sender": s, "receiver": r, "amount": a, "ts": NOW + timedelta(minutes=mins)}


def test_mule_fan_in_pass_through_flagged_salary_account_not():
    tx = [T(f"V{i}", "MULE", 20000, i * 30) for i in range(6)] + [T("MULE", "CASH", 110000, 6 * 30 + 20)]
    # an ordinary account: salary in monthly, spends all day independent of inflow
    tx += [T("EMPLOYER", "NORMAL", 60000, 0)] + [T("NORMAL", f"SHOP{i}", 800, 300 + i * 600) for i in range(12)]
    r = mules.analyse(tx)
    assert r["scores"]["MULE"]["score"] >= 60 and r["scores"]["MULE"]["tier"] == "high"
    assert r["scores"]["NORMAL"]["score"] < 35
    assert {i["code"] for i in r["scores"]["MULE"]["indicators"]} >= {"fan_in", "rapid_pass_through"}


def test_round_trip_cycle_vs_innocent_cycle():
    ring = [T("A", "B", 50000, 0), T("B", "C", 49000, 60), T("C", "A", 48000, 120)]
    assert any(i["code"] == "circular_flow" for i in mules.analyse(ring)["scores"]["A"]["indicators"])
    innocent = [T("A", "B", 500, 0), T("B", "C", 90000, 60 * 24 * 10), T("C", "A", 20, 60 * 24 * 20)]
    assert not any(i["code"] == "circular_flow" for i in mules.analyse(innocent)["scores"]["A"]["indicators"])


def test_shared_device_link_and_graph_payload():
    r = mules.analyse([T("A", "B", 100, 0)], {"A": {"d1"}, "Z": {"d1"}})
    assert "shared_device" in {i["code"] for i in r["scores"]["A"]["indicators"]} if "A" in r["scores"] else True
    g = mules.graph_payload(r, {"A"})
    assert {"nodes", "edges"} <= set(g)


def test_single_pattern_never_a_strong_lead():
    tx = [T(f"S{i}", "MERCH", 100, i) for i in range(8)]
    assert mules.analyse(tx)["scores"]["MERCH"]["score"] <= 45


# ---------------- measured evaluation on synthetic data
@pytest.fixture(scope="module")
def evaluation():
    from app.modules import evaluation as ev
    return ev.evaluate(seed=7, n_customers=100, days=50)


def test_measured_quality_thresholds(evaluation):
    a, h = evaluation["operating_point_alert_on_medium_or_high"], evaluation["operating_point_hold_on_high"]
    assert a["recall"] >= 0.9 and a["false_positive_rate"] <= 0.03
    assert h["precision"] >= 0.8 and h["false_positive_rate"] <= 0.005
    assert evaluation["detection_latency"]["missed_incidents"] == 0
    assert evaluation["scoring_latency_ms"]["p95"] < 250
    assert evaluation["mule_detection"]["recall"] >= 0.5
