"""Demo-bank journey: onboarding gate, payments through the fraud check, staff release/reject."""
import pytest

from app import models
from app.database import SessionLocal
from conftest import PW, login


def _make_customer(client, name, email):
    r = client.post("/api/auth/register", json={"full_name": name, "email": email, "mobile": "9876500000", "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}", "X-Device-Id": "browser-" + email}


def _approve_kyc(email):
    db = SessionLocal()
    try:
        u = db.query(models.User).filter_by(email=email).first()
        db.add(models.Verification(user_id=u.id, status=models.VerificationStatus.approved))
        db.commit()
    finally:
        db.close()


@pytest.fixture(scope="module")
def cust(client):
    h = _make_customer(client, "Meera Iyer", "meera.bank@example.com")
    return h


def test_account_requires_approved_kyc(client, cust):
    r = client.post("/api/bank/open-account", headers=cust)
    assert r.status_code == 409 and "verification" in r.text.lower()
    ov = client.get("/api/bank/overview", headers=cust).json()
    assert ov["account"] is None and ov["kyc"]["status"] == "not_started"


def test_open_account_after_kyc(client, cust):
    _approve_kyc("meera.bank@example.com")
    r = client.post("/api/bank/open-account", headers=cust)
    assert r.status_code == 200, r.text
    assert r.json()["balance"] == 150000.0 and r.json()["simulated"] is True
    assert client.post("/api/bank/open-account", headers=cust).status_code == 409


def test_staff_cannot_use_customer_portal(client, admin_h):
    assert client.get("/api/bank/overview", headers=admin_h).status_code == 403


def test_everyday_payment_completes_and_statement_balances(client, cust):
    r = client.post("/api/bank/demo/scenarios/everyday", headers=cust)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["status"] == "completed" and r.json()["result"]["risk_band"] == "low"
    st = client.get("/api/bank/statement", headers=cust).json()
    ov = client.get("/api/bank/overview", headers=cust).json()
    assert st[0]["balance"] == ov["account"]["balance"]            # running balance ends at the real balance
    assert round(150000 - 850, 2) == ov["account"]["balance"]


def test_scam_payee_needs_password_confirmation(client, cust):
    r = client.post("/api/bank/demo/scenarios/scam_payee", headers=cust).json()
    pay = r["result"]
    assert pay["risk_band"] in ("medium", "high"), pay
    bal_before = client.get("/api/bank/overview", headers=cust).json()["account"]["balance"]
    if pay["status"] == "pending_confirmation":
        bad = client.post(f"/api/bank/payments/{pay['payment_ref']}/confirm", json={"current_password": "wrong-password"}, headers=cust)
        assert bad.status_code == 403
        ok = client.post(f"/api/bank/payments/{pay['payment_ref']}/confirm", json={"current_password": PW}, headers=cust)
        assert ok.status_code == 200 and ok.json()["status"] == "completed"
        assert client.get("/api/bank/overview", headers=cust).json()["account"]["balance"] == round(bal_before - 38000, 2)


def test_unknown_device_payment_is_held_then_staff_rejects(client, cust, staff, admin_h):
    bal_before = client.get("/api/bank/overview", headers=cust).json()["account"]["balance"]
    r = client.post("/api/bank/demo/scenarios/stolen_device", headers=cust).json()
    pay = r["result"]
    assert pay["risk_band"] == "high" and pay["status"] == "held_for_review", pay
    assert pay["case_ref"] and pay["indicators"]
    # money did NOT move while held
    assert client.get("/api/bank/overview", headers=cust).json()["account"]["balance"] == bal_before
    # the investigator finds the case and decides
    cases = client.get("/api/cases", headers=staff["investigator"]).json()
    items = cases["items"] if isinstance(cases, dict) else cases
    case = next(c for c in items if c["case_ref"] == pay["case_ref"])
    d = client.post(f"/api/cases/{case['id']}/decision", headers=admin_h,
                    json={"decision": "confirmed_fraud", "rationale": "Unknown device and new payee; customer unreachable."})
    assert d.status_code == 200, d.text
    after = [p for p in client.get("/api/bank/payments", headers=cust).json() if p["payment_ref"] == pay["payment_ref"]][0]
    assert after["status"] == "rejected" and "No money left" in after["resolution_note"]
    assert client.get("/api/bank/overview", headers=cust).json()["account"]["balance"] == bal_before


def test_false_positive_releases_held_payment(client, cust, staff, admin_h):
    r = client.post("/api/bank/demo/scenarios/stolen_device", headers=cust).json()
    pay = r["result"]
    assert pay["status"] == "held_for_review"
    bal = client.get("/api/bank/overview", headers=cust).json()["account"]["balance"]
    cases = client.get("/api/cases", headers=admin_h).json()
    items = cases["items"] if isinstance(cases, dict) else cases
    case = next(c for c in items if c["case_ref"] == pay["case_ref"])
    assert client.post(f"/api/cases/{case['id']}/decision", headers=admin_h,
                       json={"decision": "false_positive", "rationale": "Customer confirmed by phone."}).status_code == 200
    after = [p for p in client.get("/api/bank/payments", headers=cust).json() if p["payment_ref"] == pay["payment_ref"]][0]
    assert after["status"] == "completed"
    assert client.get("/api/bank/overview", headers=cust).json()["account"]["balance"] == round(bal - 95000, 2)


def test_limits_and_validation(client, cust):
    payees = client.get("/api/bank/payees", headers=cust).json()
    assert payees
    big = client.post("/api/bank/payments", json={"payee_id": payees[0]["id"], "amount": 99999999}, headers=cust)
    assert big.status_code == 422
    r = client.post("/api/bank/payments", json={"payee_id": "nope", "amount": 10}, headers=cust)
    assert r.status_code == 404


def test_reset_restores_balance(client, cust):
    assert client.post("/api/bank/demo/reset", headers=cust).status_code == 200
    assert client.get("/api/bank/overview", headers=cust).json()["account"]["balance"] == 150000.0


def test_cards_toggle(client, cust):
    cards = client.get("/api/bank/cards", headers=cust).json()
    r = client.post(f"/api/bank/cards/{cards[0]['id']}", json={"action": "block"}, headers=cust)
    assert r.status_code == 200 and r.json()[0]["status"] == "blocked"


@pytest.mark.parametrize("key", ["everyday", "scam_payee", "stolen_device", "mule_account", "card_testing"])
def test_every_demo_scenario_lands_in_its_promised_band(client, key):
    email = f"scenario.{key}@example.com"
    h = _make_customer(client, "Scenario Tester", email)
    _approve_kyc(email)
    assert client.post("/api/bank/open-account", headers=h).status_code == 200
    r = client.post(f"/api/bank/demo/scenarios/{key}", headers=h)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["matched_expectation"], (key, j["result"]["risk_band"], j["scenario"]["expect"])


def test_statement_is_chronological_and_never_negative(client):
    email = "ledger.check@example.com"
    h = _make_customer(client, "Ledger Check", email)
    _approve_kyc(email)
    client.post("/api/bank/open-account", headers=h)
    client.post("/api/bank/demo/scenarios/everyday", headers=h)
    rows = client.get("/api/bank/statement", headers=h).json()
    assert all(r["balance"] >= 0 for r in rows)
    oldest = rows[-1]
    assert oldest["description"].startswith("Account opening") and oldest["balance"] == 150000.0
