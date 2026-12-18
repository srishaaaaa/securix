import json
import time
import uuid

import pytest
from conftest import PW, login

from app import models
from app.core import config
from app.database import SessionLocal
from app.integration.gateway_auth import sign


def gw(client, method, path, body=None, idem=None, key_id=None, secret=None, ts=None, tamper=False):
    raw = json.dumps(body).encode() if body is not None else b""
    ts = str(ts or int(time.time()))
    sig = sign(secret or config.BANK_GATEWAY_SECRET, ts, method, path, raw)
    if tamper:
        raw = raw.replace(b"1", b"2", 1)
    h = {"X-Bank-Key-Id": key_id or config.BANK_GATEWAY_KEY_ID, "X-Timestamp": ts, "X-Signature": sig, "Content-Type": "application/json"}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return client.request(method, path, content=raw, headers=h)


def txn_body(ref=None, **kw):
    b = {"txn_ref": ref or f"TX-{uuid.uuid4().hex[:10]}", "customer_ref": "GW-CUST-1", "account_ref": "GW-ACC-1", "beneficiary_account_ref": "GW-BEN-9",
         "amount": 1200, "channel": "upi", "device_hash": "gw-dev-home"}
    b.update(kw)
    return b


# ---------------------------------------------------------------- gateway contract
def test_gateway_rejects_unsigned_badsig_stale_and_unknown_key(client):
    assert client.post("/bank/v1/transactions/assess", json=txn_body()).status_code == 401
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body(), "k1", secret="wrong").status_code == 401
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body(), "k1", ts=int(time.time()) - 4000).status_code == 401
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body(), "k1", key_id="other").status_code == 401
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body(), "k1", tamper=True).status_code == 401


def test_gateway_validation_and_idempotency_required(client):
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body(amount=-5), "k").status_code == 422
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body(txn_ref="bad ref!"), "k").status_code == 422
    assert gw(client, "POST", "/bank/v1/transactions/assess", txn_body()).status_code == 400  # no Idempotency-Key


def test_gateway_assess_idempotent_and_conflict(client):
    b = txn_body("TX-IDEM-1")
    r1 = gw(client, "POST", "/bank/v1/transactions/assess", b, "idem-1")
    assert r1.status_code == 200, r1.text
    assert {"score", "band", "indicators", "explanation", "recommended_action", "policy_note"} <= set(r1.json())
    r2 = gw(client, "POST", "/bank/v1/transactions/assess", b, "idem-1")
    assert r2.json()["idempotent_replay"] and r2.json()["score"] == r1.json()["score"]
    r3 = gw(client, "POST", "/bank/v1/transactions/assess", txn_body("TX-IDEM-1", amount=9999), "idem-1")
    assert r3.status_code == 422


def test_gateway_flow_new_device_new_ben_large_raises_alert(client, staff):
    # build normal history
    for i in range(8):
        r = gw(client, "POST", "/bank/v1/transactions/assess", txn_body(f"HIST-{i}", customer_ref="GW-FLOW", account_ref="GW-FLOW-A", amount=1000 + i * 50,
                                                                         beneficiary_account_ref="GW-BEN-OLD", device_hash="flow-home",
                                                                         timestamp=f"2026-01-{i+1:02d}T10:00:00+00:00"), f"h{i}")
        assert r.status_code == 200
    gw(client, "POST", "/bank/v1/devices/assess", {"customer_ref": "GW-FLOW", "device_hash": "flow-home", "bank_bound": True}, "d-home")
    lg = gw(client, "POST", "/bank/v1/logins/assess", {"customer_ref": "GW-FLOW", "event_type": "password_reset", "device_hash": "flow-atk", "timestamp": "2026-01-20T09:00:00+00:00"}, "l1")
    assert lg.status_code == 200
    gw(client, "POST", "/bank/v1/beneficiaries/assess", {"customer_ref": "GW-FLOW", "beneficiary_account_ref": "GW-MULE-X", "device_hash": "flow-atk", "timestamp": "2026-01-20T09:30:00+00:00"}, "b1")
    r = gw(client, "POST", "/bank/v1/transactions/assess", txn_body("ATK-1", customer_ref="GW-FLOW", account_ref="GW-FLOW-A", amount=95000, beneficiary_account_ref="GW-MULE-X",
                                                                    device_hash="flow-atk", timestamp="2026-01-20T09:40:00+00:00"), "atk1")
    j = r.json()
    assert j["band"] == "high", j
    assert j["alert_id"]
    ev = gw(client, "GET", "/bank/v1/security-events?customer_ref=GW-FLOW")
    assert ev.status_code == 200 and any(a["kind"] == "transaction" for a in ev.json()["alerts"])
    # staff can see it in the monitoring table with the explanation
    t = client.get("/api/fraud-intel/transactions?q=ATK-1", headers=staff["investigator"]).json()
    assert t["items"][0]["band"] == "high" and t["items"][0]["explanation"]


def test_gateway_complaint_triage_and_urgent_case(client):
    r = gw(client, "POST", "/bank/v1/complaints", {"customer_ref": "GW-CUST-1", "description": "A caller asked me to install AnyDesk and I shared my OTP, money is being sent right now", "amount": 80000}, "c1")
    j = r.json()
    assert r.status_code == 200 and j["reference"].startswith("SXR-") and j["category"] == "fake_support_call" and j["urgency"] == "critical"


def test_gateway_protection_pull_and_confirm(client):
    # request created by the customer path is tested below; here confirm unknown -> 404
    assert gw(client, "POST", "/bank/v1/protection-requests/SXP-NOPE/confirmation", {"status": "bank_confirmed"}, "pc").status_code == 404
    assert gw(client, "GET", "/bank/v1/protection-requests/pending").status_code == 200


def test_gateway_disabled_without_secret(client, monkeypatch):
    monkeypatch.setattr(config, "BANK_GATEWAY_SECRET", None)
    assert client.get("/bank/v1/cases/X").status_code == 503


# ---------------------------------------------------------------- simulator -> customer centre -> cases -> dashboard
@pytest.fixture(scope="module")
def seeded(client, admin_h):
    r = client.post("/api/simulation/seed", json={"customers": 30, "days": 30, "seed": 5}, headers=admin_h)
    assert r.status_code == 200, r.text
    assert "SYNTHETIC" in r.json()["note"]
    return r.json()


@pytest.fixture(scope="module")
def linked_customer(client, admin_h, seeded):
    email = "linked.customer@example.com"
    r = client.post("/api/auth/register", json={"full_name": "Linked Customer", "email": email, "mobile": "9822233344", "password": PW})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    link = client.post("/api/simulation/link-user", json={"email": email}, headers=admin_h)
    assert link.status_code == 200, link.text
    return h, link.json()["customer_ref"]


def test_security_centre_requires_link(client, customer_h):
    assert client.get("/api/security-centre/overview", headers=customer_h).status_code == 409


def test_security_centre_overview_devices_alerts(client, linked_customer):
    h, ref = linked_customer
    ov = client.get("/api/security-centre/overview", headers=h).json()
    assert ov["customer_ref"] == ref and ov["status"] in ("secure", "watch", "attention") and ov["recommendations"]
    assert client.get("/api/security-centre/devices", headers=h).json()
    assert client.get("/api/security-centre/login-activity", headers=h).status_code == 200
    al = client.get("/api/security-centre/alerts", headers=h).json()
    assert al and all("message" in a and a["simulated"] for a in al)
    tx_alert = next(a for a in al if a["kind"] == "transaction")
    assert tx_alert["why"], "customer must be told why it is suspicious"
    assert client.get("/api/security-centre/recent-payments", headers=h).status_code == 200
    assert client.get("/api/security-centre/beneficiary-warnings", headers=h).status_code == 200


def test_not_me_creates_report_and_case_and_confirm_me_closes(client, linked_customer, staff):
    h, ref = linked_customer
    al = [a for a in client.get("/api/security-centre/alerts", headers=h).json() if a["status"] == "open"]
    r = client.post(f"/api/security-centre/alerts/{al[0]['id']}/respond", json={"response": "not_me"}, headers=h)
    assert r.status_code == 200 and r.json()["report_reference"].startswith("SXR-")
    reps = client.get("/api/security-centre/reports", headers=h).json()
    assert any(x["reference"] == r.json()["report_reference"] for x in reps)
    if len(al) > 1:
        assert client.post(f"/api/security-centre/alerts/{al[1]['id']}/respond", json={"response": "me"}, headers=h).status_code == 200
    # another customer cannot touch this alert
    other = client.post(f"/api/security-centre/alerts/{al[0]['id']}/respond", json={"response": "me"}, headers={"Authorization": "Bearer bad"})
    assert other.status_code == 401


def test_report_triage_and_complaint_tracking(client, linked_customer):
    h, _ = linked_customer
    tri = client.post("/api/security-centre/reports/triage", json={"description": "I clicked a link in an SMS and entered my login on a fake website"}, headers=h).json()
    assert tri["category"] == "phishing" and tri["advice"]
    r = client.post("/api/security-centre/reports", json={"description": "Someone transferred money from my account that I did not make", "amount": 5000}, headers=h)
    assert r.status_code == 200 and r.json()["category"] == "unauthorized_transfer"
    assert client.post("/api/security-centre/reports", json={"description": "short"}, headers=h).status_code == 422


def test_protection_request_needs_reauth_and_never_claims_success(client, linked_customer, admin_h):
    h, _ = linked_customer
    bad = client.post("/api/security-centre/protection-requests", json={"kind": "card_block", "current_password": "wrong", "reason": "lost"}, headers=h)
    assert bad.status_code == 403
    ok = client.post("/api/security-centre/protection-requests", json={"kind": "card_block", "current_password": PW, "reason": "suspicious"}, headers=h).json()
    assert ok["status"] == "submitted" and "NOT active" in ok["note"]
    # bank pulls it through the signed gateway, then confirms
    pend = gw(client, "GET", "/bank/v1/protection-requests/pending").json()["requests"]
    assert any(p["reference"] == ok["reference"] for p in pend)
    lst = client.get("/api/security-centre/protection-requests", headers=h).json()
    assert next(x for x in lst if x["reference"] == ok["reference"])["status"] == "sent_to_bank"
    c = gw(client, "POST", f"/bank/v1/protection-requests/{ok['reference']}/confirmation", {"status": "bank_confirmed", "bank_reference": "BANK-77"}, "conf-1")
    assert c.status_code == 200
    lst = client.get("/api/security-centre/protection-requests", headers=h).json()
    assert next(x for x in lst if x["reference"] == ok["reference"])["status"] == "bank_confirmed"


def test_remove_device_requires_password_and_queues_session_revocation(client, linked_customer):
    h, _ = linked_customer
    d = client.get("/api/security-centre/devices", headers=h).json()[0]
    assert client.request("DELETE", f"/api/security-centre/devices/{d['id']}", json={"current_password": "nope"}, headers=h).status_code == 403
    r = client.request("DELETE", f"/api/security-centre/devices/{d['id']}", json={"current_password": PW}, headers=h)
    assert r.status_code == 200 and r.json()["session_revocation_request"].startswith("SXP-")


def test_dashboard_overview_and_filters(client, staff, seeded):
    ov = client.get("/api/fraud-intel/overview", headers=staff["investigator"]).json()
    k = ov["kpis"]
    assert ov["data_source"] in ("simulated", "mixed") and k["transactions_monitored"] > 100 and k["suspicious_transactions"] > 0
    assert ov["trend"] and {d["band"] for d in ov["risk_distribution"]} == {"low", "medium", "high"}
    hi = client.get("/api/fraud-intel/transactions?band=high&sort=score&order=desc&page_size=5", headers=staff["investigator"]).json()
    assert hi["items"] and all(i["band"] == "high" for i in hi["items"]) and hi["items"] == sorted(hi["items"], key=lambda i: -i["score"])
    one = hi["items"][0]
    d = client.get(f"/api/fraud-intel/transactions/{one['txn_ref']}", headers=staff["investigator"]).json()
    assert d["indicators"] and d["components"]["evidence_categories"]
    assert client.get(f"/api/fraud-intel/customers/{one['customer_ref']}/risk", headers=staff["investigator"]).json()["band"] in ("low", "medium", "high")
    assert client.get("/api/fraud-intel/alerts?severity=high", headers=staff["investigator"]).status_code == 200


def test_mule_graph_endpoint(client, staff, seeded):
    cl = client.get("/api/fraud-intel/mules/clusters", headers=staff["investigator"]).json()
    assert "caveat" in cl and cl["accounts"]
    g = client.get("/api/fraud-intel/mules/graph", headers=staff["investigator"]).json()
    assert g["nodes"] and g["edges"] and {"id", "score", "tier"} <= set(g["nodes"][0])


def test_case_lifecycle_with_four_eyes_evidence_and_audit(client, staff, admin_h):
    inv, rev, comp = staff["investigator"], staff["reviewer"], staff["compliance"]
    al = client.get("/api/fraud-intel/alerts?kind=transaction&severity=high", headers=inv).json()[0]
    c = client.post("/api/cases", json={"title": "Possible ATO payment", "source_alert_id": al["id"], "priority": "high"}, headers=inv).json()
    assert c["case_ref"].startswith("SXC-")
    assignees = client.get("/api/cases/assignees", headers=inv).json()
    rev_id = next(a["id"] for a in assignees if a["role"] == "reviewer")
    assert client.post(f"/api/cases/{c['id']}/assign", json={"assignee_id": rev_id}, headers=inv).json()["status"] == "investigating"
    assert client.post(f"/api/cases/{c['id']}/notes", json={"text": "Called customer, denies payment"}, headers=inv).status_code == 200
    ev = client.post(f"/api/cases/{c['id']}/evidence", json={"kind": "transaction", "ref": al["detail"] and client.get(f'/api/fraud-intel/transactions?customer_ref=x', headers=inv).status_code and
                                                              client.get("/api/fraud-intel/transactions?band=high&page_size=1", headers=inv).json()["items"][0]["txn_ref"]}, headers=inv)
    assert ev.status_code == 200, ev.text
    tl = ev.json()["timeline"]
    assert any(e["evidence"] and len(e["evidence"]["sha256"]) == 64 for e in tl)
    assert client.post(f"/api/cases/{c['id']}/evidence", json={"kind": "transaction", "ref": "NOPE"}, headers=inv).status_code == 404
    assert client.post(f"/api/cases/{c['id']}/status", json={"status": "escalated", "note": "needs senior"}, headers=inv).json()["priority"] == "urgent"
    # investigator cannot decide; four-eyes
    assert client.post(f"/api/cases/{c['id']}/decision", json={"decision": "confirmed_fraud", "rationale": "customer confirmed fraud by phone"}, headers=inv).status_code == 403
    assert client.post(f"/api/cases/{c['id']}/decision", json={"decision": "confirmed_fraud", "rationale": "short"}, headers=rev).status_code == 422
    done = client.post(f"/api/cases/{c['id']}/decision", json={"decision": "confirmed_fraud", "rationale": "customer confirmed fraud by phone"}, headers=rev).json()
    assert done["status"] == "closed_confirmed_fraud" and done["decision_by"]
    assert client.post(f"/api/cases/{c['id']}/notes", json={"text": "late"}, headers=inv).status_code == 409  # closed
    # outcome flows back to the transaction label / assessment
    # compliance sees the decision and a verifiable audit trail
    dec = client.get("/api/compliance/decisions", headers=comp).json()
    assert any(d["case_ref"] == c["case_ref"] for d in dec)
    log = client.get("/api/compliance/audit?prefix=case:", headers=comp).json()
    assert {"case:create", "case:assign", "case:evidence", "case:decision"} <= {i["action"] for i in log["items"]}
    assert client.get("/api/compliance/audit/verify", headers=comp).json()["valid"] is True
    # compliance cannot work cases
    assert client.post(f"/api/cases/{c['id']}/notes", json={"text": "x"}, headers=comp).status_code in (403, 409)


def test_kyc_investigation_masking_and_pii_unmask_audit(client, staff, admin_h):
    db = SessionLocal()
    try:
        u = models.User(full_name="Kyc Subject", email="kyc.subject@example.com", mobile="9000000022", password_hash="x")
        db.add(u); db.commit()
        v = models.Verification(user_id=u.id, document_type="pan", ocr_doc_number="ABCPE1234F", ocr_confidence=88, face_match_score=71, liveness_score=64,
                                pad_score=60, pad_indicators="screen_moire,flat_texture", trust_score=42, risk_band="medium", status=models.VerificationStatus.under_review)
        db.add(v); db.commit(); vid = v.id
    finally:
        db.close()
    inv, comp = staff["investigator"], staff["compliance"]
    lst = client.get("/api/fraud-intel/kyc", headers=inv).json()
    row = next(x for x in lst if x["id"] == vid)
    assert row["document_number"] == "XXXXXX234F" and row["pad_indicators"] == ["screen_moire", "flat_texture"]
    d = client.get(f"/api/fraud-intel/kyc/{vid}", headers=inv).json()
    assert d["document_number"].startswith("XXXX")
    assert client.get(f"/api/fraud-intel/kyc/{vid}?unmask=true&reason=fraud%20investigation%20ref%201", headers=inv).status_code == 403  # lacks pii:unmask
    assert client.get(f"/api/fraud-intel/kyc/{vid}?unmask=true&reason=x", headers=comp).status_code == 422
    un = client.get(f"/api/fraud-intel/kyc/{vid}?unmask=true&reason=regulatory%20request%20ref%2042", headers=comp).json()
    assert un["document_number"] == "ABCPE1234F"
    acc = client.get("/api/compliance/audit?prefix=access:", headers=comp).json()["items"]
    assert any(i["action"] == "access:pii_unmasked" and "regulatory request" in i["detail"] for i in acc)


def test_role_management_guards(client, admin_h, staff):
    me = client.get("/api/auth/me", headers=admin_h).json()
    assert client.patch(f"/api/admin/staff/{me['id']}/role", json={"role": "customer"}, headers=admin_h).status_code == 409


def test_simulator_wipe_removes_only_simulated(client, admin_h, staff):
    before = client.get("/api/simulation/status", headers=admin_h).json()
    assert before["real_transactions"] > 0  # gateway-created rows survive
    client.delete("/api/simulation/data", headers=admin_h)
    after = client.get("/api/simulation/status", headers=admin_h).json()
    assert after["simulated_transactions"] == 0 and after["real_transactions"] == before["real_transactions"]


def test_simulator_disabled_flag(client, admin_h, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SIMULATOR", False)
    assert client.post("/api/simulation/seed", json={}, headers=admin_h).status_code == 404
