"""ScamShield and Fraud Network Intelligence."""
import pytest

from app import models
from app.database import SessionLocal
from app.modules import scamshield
from conftest import PW, login


def _customer(client, name, email, mobile="9000000001"):
    r = client.post("/api/auth/register", json={"full_name": name, "email": email, "mobile": mobile, "password": PW})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['access_token']}", "X-Device-Id": "browser-" + email}
    db = SessionLocal()
    try:
        u = db.query(models.User).filter_by(email=email).first()
        db.add(models.Verification(user_id=u.id, status=models.VerificationStatus.approved))
        db.commit()
    finally:
        db.close()
    assert client.post("/api/bank/open-account", headers=h).status_code == 200
    return h


@pytest.fixture(scope="module")
def cust(client):
    h = _customer(client, "Kiran Das", "kiran.scam@example.com", "9111111111")
    assert client.post("/api/bank/demo/scenarios/everyday", headers=h).status_code == 200  # builds history
    return h


def _payee(client, h, name, no):
    r = client.post("/api/bank/payees", headers=h, json={"name": name, "account_no": no})
    assert r.status_code == 200, r.text
    return r.json()["payee"]["id"]


def test_message_analysis_flags_scams_and_not_ordinary_text():
    bad = scamshield.analyse_message("URGENT: this is the bank officer. Your account will be blocked, share the OTP immediately")
    assert bad["level"] in ("high", "critical") and {"credential_request", "urgency"} <= {f["code"] for f in bad["flags"]}
    assert scamshield.analyse_message("Lunch at one tomorrow? I'll bring the photos.")["level"] == "low"


def test_declared_pressure_holds_the_payment_and_opens_a_case(client, cust):
    pid = _payee(client, cust, "New Person", "STRANGER0001")
    r = client.post("/api/bank/payments", headers=cust,
                    json={"payee_id": pid, "amount": 40000, "asked_by_stranger": True, "feeling_rushed": True, "on_call": True}).json()
    assert r["status"] == "held_for_review" and r["case_ref"]
    assert r["scamshield"]["level"] in ("high", "critical") and r["new_balance"] > 40000


def test_precheck_moves_no_money(client):
    cust = _customer(client, "Latha Rao", "latha.scam@example.com", "9222222222")
    assert client.post("/api/bank/demo/scenarios/everyday", headers=cust).status_code == 200
    before = client.get("/api/bank/overview", headers=cust).json()["account"]["balance"]
    def check(amount, **extra):
        return client.post("/api/scamshield/analyze", headers=cust, json={"payee_account_no": "STRANGER0002", "amount": amount, **extra}).json()

    c4 = check(400); assert c4["action"] == "allow", [(i["code"], i["points"]) for i in c4["indicators"]] + [c4["score"]]
    small_pressured = check(400, feeling_rushed=True)
    assert small_pressured["action"] == "warn", small_pressured     # pressure warns; a small sum is not held
    big = check(45000)
    assert big["action"] == "hold" and big["indicators"]          # the engine itself rates this high
    assert client.get("/api/bank/overview", headers=cust).json()["account"]["balance"] == before


def test_report_stops_waiting_payment(client, cust):
    pid = _payee(client, cust, "Another New", "STRANGER0003")
    p = client.post("/api/bank/payments", headers=cust, json={"payee_id": pid, "amount": 39000}).json()
    assert p["status"] in ("pending_confirmation", "held_for_review")
    r = client.post("/api/scamshield/report", headers=cust,
                    json={"payment_ref": p["payment_ref"], "description": "A caller told me to send this urgently."})
    assert r.status_code == 200, r.text
    assert r.json()["stopped"] and r.json()["case_ref"]
    status = client.get("/api/scamshield/status", headers=cust).json()
    assert not any(w["payment_ref"] == p["payment_ref"] for w in status["waiting"])


def test_staff_review_needs_permission_and_blocks_confirmed_scam(client, cust, staff):
    pid = _payee(client, cust, "Held Person", "STRANGER0004")
    p = client.post("/api/bank/payments", headers=cust,
                    json={"payee_id": pid, "amount": 30000, "asked_by_stranger": True, "on_call": True}).json()
    assert p["status"] == "held_for_review"
    rows = client.get("/api/scamshield/admin/flagged", headers=staff["investigator"]).json()
    check = next(c for c in rows if c["payment_ref"] == p["payment_ref"])
    body = {"decision": "confirmed_scam", "note": "Customer confirmed the caller was fake."}
    url = f"/api/scamshield/admin/checks/{check['id']}/decision"
    assert client.post(url, headers=staff["investigator"], json=body).status_code == 403
    assert client.get("/api/scamshield/admin/flagged", headers=cust).status_code == 403
    r = client.post(url, headers=staff["reviewer"], json=body)
    assert r.status_code == 200, r.text
    d = client.get(f"/api/scamshield/admin/checks/{check['id']}", headers=staff["reviewer"]).json()
    assert d["payment"]["status"] == "rejected" and any(a["action"] == "scamshield:warning" for a in d["audit_trail"])
    assert client.post(url, headers=staff["reviewer"], json=body).status_code == 409


def test_network_scores_mules_but_not_shared_family_device(client, admin_h, staff):
    assert client.post("/api/network-intel/demo-data", headers=admin_h).status_code == 200
    s = client.get("/api/network-intel/summary?min_score=0", headers=staff["investigator"]).json()
    by = {a["account"]: a for a in s["accounts"]}
    assert by["NETMULE01"]["level"] in ("high", "critical") and by["NETMULE01"]["reasons"]
    for fam in ("NETFAMILY01", "NETFAMILY02"):
        assert by[fam]["level"] == "low" and by[fam]["note"]
    assert by["NETVICTIM01"]["level"] == "low"
    kinds = {r["type"] for r in s["relationships"]}
    assert {"shared_device", "shared_ip", "common_recipient", "circular_transfer", "pass_through"} <= kinds
    assert any("NETMULE01" in n["suspicious_accounts"] for n in s["networks"])


def test_network_graph_and_node_inspection(client, staff, cust):
    g = client.get("/api/network-intel/graph", headers=staff["investigator"]).json()
    assert {"account", "device", "ip"} <= {n["kind"] for n in g["nodes"]} and g["edges"]
    d = client.get("/api/network-intel/nodes/acc:NETMULE01", headers=staff["investigator"]).json()
    assert d["connections"] and d["transactions"]
    assert client.get("/api/network-intel/nodes/acc:NOPE", headers=staff["investigator"]).status_code == 404
    assert client.get("/api/network-intel/summary", headers=cust).status_code == 403
