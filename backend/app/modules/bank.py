"""Demo-bank service layer: accounts, payments with a live fraud check, cards, scenarios.

Everything here is SIMULATED money inside this database. The point is to give the
fraud-intelligence layer a realistic payment journey to protect:

  low    -> payment completes
  medium -> scam warning + customer must re-confirm with their password (step-up)
  high   -> payment is HELD, an alert + investigator case is opened; staff decide
           (released / rejected) and the customer sees the outcome.

No decision here is final or irreversible in a real-world sense, and nothing talks to a real bank.
"""
import csv
import hashlib
import io
import json
import random
import uuid
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import auth as auth_utils
from .. import models
from ..bank_models import BankAccount, BankCard, BankEntry, BankPayment
from ..core import audit
from ..fraud_models import Beneficiary, Device, FraudAlert, RiskAssessment, ScamCheck, Transaction
from . import reports, scamshield, service
from .risk_engine import TxnInput

OPENING_BALANCE = 150000.0
MAX_SINGLE = 1_000_000.0
CHANNELS = ("upi", "imps", "neft", "rtgs")


# ------------------------------------------------------------------ helpers
def device_hash(device_id: str | None) -> str:
    raw = (device_id or "unknown-device").strip()[:128]
    return "dv_" + hashlib.sha256(("securix-demo|" + raw).encode()).hexdigest()[:20]


def mask_name(name: str) -> str:
    parts = [p for p in (name or "").split() if p]
    return " ".join(p[0] + "*" * max(2, len(p) - 1) for p in parts) or "Unknown"


def kyc_state(db: Session, user: models.User) -> dict:
    rows = db.query(models.Verification).filter_by(user_id=user.id).all()
    if not rows:
        return {"status": "not_started", "label": "Identity verification not started"}
    if any(r.status == models.VerificationStatus.approved for r in rows):
        return {"status": "approved", "label": "Identity verified"}
    if any(r.status == models.VerificationStatus.under_review for r in rows):
        return {"status": "under_review", "label": "Identity under review by the bank"}
    if all(r.status == models.VerificationStatus.rejected for r in rows):
        return {"status": "rejected", "label": "Identity verification was not approved"}
    return {"status": "in_progress", "label": "Identity verification in progress"}


def get_account(db: Session, user: models.User) -> BankAccount | None:
    return db.query(BankAccount).filter_by(user_id=user.id).first()


def require_account(db: Session, user: models.User) -> BankAccount:
    a = get_account(db, user)
    if not a:
        raise HTTPException(409, "Open your account first.")
    if a.status != "active":
        raise HTTPException(403, "This account is not active.")
    return a


def _entry(db, acct, amount, description, ref=None, kind="transfer", ts=None):
    db.add(BankEntry(account_id=acct.id, ts=ts or datetime.utcnow(), amount=round(amount, 2), description=description, ref=ref, kind=kind))


def account_dict(a: BankAccount, user: models.User) -> dict:
    return {"id": a.id, "account_no": a.account_no, "masked": "XXXXXX" + a.account_no[-4:], "type": a.account_type, "ifsc": a.ifsc,
            "balance": round(a.balance, 2), "daily_limit": a.daily_limit, "status": a.status, "opened_at": a.opened_at,
            "holder": user.full_name, "customer_ref": a.customer_ref, "simulated": True}


# ------------------------------------------------------------------ onboarding
def open_account(db: Session, user: models.User, device_id: str | None) -> BankAccount:
    if user.role != models.UserRole.customer:
        raise HTTPException(403, "Only customers can open an account.")
    if get_account(db, user):
        raise HTTPException(409, "You already have an account.")
    k = kyc_state(db, user)
    if k["status"] != "approved":
        raise HTTPException(409, f"{k['label']}. Your account opens as soon as identity verification is approved.")
    if not user.customer_ref:
        n = (db.query(func.count(BankAccount.id)).scalar() or 0) + 1
        ref = f"BNK{n:06d}"
        while db.query(models.User).filter_by(customer_ref=ref).first():
            n += 1
            ref = f"BNK{n:06d}"
        user.customer_ref = ref
    for _ in range(20):
        no = "SXB" + "".join(random.choice("0123456789") for _ in range(9))
        if not db.query(BankAccount).filter_by(account_no=no).first():
            break
    acct = BankAccount(user_id=user.id, customer_ref=user.customer_ref, account_no=no, balance=OPENING_BALANCE)
    db.add(acct)
    db.flush()
    _entry(db, acct, OPENING_BALANCE, "Account opening balance (simulated)", kind="opening")
    db.add(BankCard(account_id=acct.id, last4="".join(random.choice("0123456789") for _ in range(4))))
    now = datetime.utcnow()
    service.upsert_device(db, user.customer_ref, device_hash(device_id), now, simulated=True, label="This device (account opening)",
                          trusted=True)
    audit.log(db, "bank:open_account", f"account={acct.account_no} customer={user.customer_ref}", user_id=user.id, commit=False)
    db.commit()
    return acct


# ------------------------------------------------------------------ payees
def payee_dict(b: Beneficiary, db: Session) -> dict:
    internal = db.query(BankAccount).filter_by(account_no=b.beneficiary_account_ref).first()
    holder = db.query(models.User).filter_by(id=internal.user_id).first() if internal else None
    return {"id": b.id, "name": b.nickname or "Payee", "account_no": b.beneficiary_account_ref,
            "masked": "XXXXXX" + b.beneficiary_account_ref[-4:], "added_at": b.added_at,
            "internal": bool(internal), "verified_name": mask_name(holder.full_name) if holder else None}


def add_payee(db: Session, user: models.User, acct: BankAccount, name: str, account_no: str, device_id: str | None) -> dict:
    if account_no == acct.account_no:
        raise HTTPException(400, "You cannot add your own account as a payee.")
    if db.query(Beneficiary).filter_by(customer_ref=acct.customer_ref, beneficiary_account_ref=account_no).first():
        raise HTTPException(409, "This payee is already in your list.")
    res = service.assess_beneficiary(db, acct.customer_ref, account_no, device_hash=device_hash(device_id), simulated=True, record=True)
    b = db.query(Beneficiary).filter_by(customer_ref=acct.customer_ref, beneficiary_account_ref=account_no).first()
    b.nickname = name
    internal = db.query(BankAccount).filter_by(account_no=account_no).first()
    warnings = [i["label"] for i in res["indicators"]]
    holder = db.query(models.User).filter_by(id=internal.user_id).first() if internal else None
    if holder and holder.full_name.split()[0].lower() not in name.lower():
        warnings.append("The name you entered does not match the account holder's name on record. Check it before paying.")
    audit.log(db, "bank:add_payee", f"payee={account_no} band={res['band']}", user_id=user.id, commit=False)
    db.commit()
    return {"payee": payee_dict(b, db), "risk_band": res["band"], "warnings": warnings, "recommended_action": res["recommended_action"]}


# ------------------------------------------------------------------ payments
def payment_dict(p: BankPayment) -> dict:
    return {"payment_ref": p.payment_ref, "payee_name": p.payee_name, "payee_account": "XXXXXX" + p.payee_account_no[-4:],
            "amount": p.amount, "channel": p.channel, "remark": p.remark, "status": p.status, "risk_band": p.risk_band,
            "risk_score": p.risk_score, "explanation": p.explanation, "indicators": json.loads(p.indicators or "[]"),
            "case_ref": p.case_ref, "resolution_note": p.resolution_note, "created_at": p.created_at, "scenario": p.scenario}


STATUS_TEXT = {
    "completed": "Payment completed.",
    "pending_confirmation": "We paused this payment for a safety check. Read the warning, then confirm with your password if it is genuine.",
    "held_for_review": "Held for security review. No money has left your account. Our fraud team will review it.",
    "rejected": "This payment was blocked after review. No money left your account.",
    "cancelled": "This payment was cancelled. No money left your account.",
}


def _spent_today(db: Session, acct: BankAccount) -> float:
    start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return float(db.query(func.coalesce(func.sum(BankPayment.amount), 0.0)).filter(
        BankPayment.account_id == acct.id, BankPayment.status == "completed", BankPayment.created_at >= start).scalar() or 0.0)


def _complete(db: Session, p: BankPayment, note: str = ""):
    acct = db.query(BankAccount).filter_by(id=p.account_id).first()
    if acct.balance < p.amount:
        p.status, p.resolution_note = "cancelled", "Cancelled: insufficient balance at release time."
        return
    acct.balance = round(acct.balance - p.amount, 2)
    _entry(db, acct, -p.amount, f"{p.channel.upper()} to {p.payee_name or 'payee'} ({p.remark or 'transfer'})", ref=p.payment_ref)
    dest = db.query(BankAccount).filter_by(account_no=p.payee_account_no).first()
    if dest and dest.id != acct.id:
        dest.balance = round(dest.balance + p.amount, 2)
        sender = db.query(models.User).filter_by(id=acct.user_id).first()
        _entry(db, dest, p.amount, f"Received from {sender.full_name if sender else 'customer'}", ref=p.payment_ref, kind="received")
    p.status, p.updated_at = "completed", datetime.utcnow()
    if note:
        p.resolution_note = note


def submit_payment(db: Session, user: models.User, acct: BankAccount, *, payee_account_no: str, payee_name: str, amount: float,
                   channel: str = "upi", remark: str = "", device_id: str | None = None, ip: str | None = None,
                   scenario: str | None = None, ts: datetime | None = None, declared: dict | None = None,
                   message: str | None = None) -> dict:
    if channel not in CHANNELS:
        raise HTTPException(400, "Unsupported payment channel.")
    amount = round(float(amount), 2)
    if amount <= 0 or amount > MAX_SINGLE:
        raise HTTPException(400, f"Amount must be between ₹1 and ₹{MAX_SINGLE:,.0f}.")
    if payee_account_no == acct.account_no:
        raise HTTPException(400, "You cannot pay your own account.")
    if amount > acct.balance:
        raise HTTPException(400, "Insufficient balance.")
    if _spent_today(db, acct) + amount > acct.daily_limit:
        raise HTTPException(400, f"This would exceed your daily limit of ₹{acct.daily_limit:,.0f}.")
    ref = "SXB-" + uuid.uuid4().hex[:12]
    t = TxnInput(ref, acct.customer_ref, acct.account_no, payee_account_no, amount, ts or datetime.utcnow(), device_hash(device_id), channel)
    res = service.assess_transaction(db, t, ip=ip, simulated=True)
    # ScamShield runs before any money moves; the stricter of the two recommendations applies
    scam = scamshield.evaluate(db, t, res, declared=declared, message=message, remark=remark)
    band = scamshield.strictest(res["band"], scam["action"])
    explanation, indicators = res["explanation"], list(res["indicators"])
    if band != "low":
        have = {i["code"] for i in indicators}
        indicators = [i for i in scam["indicators"] if i["code"] not in have] + indicators
    if band != res["band"]:
        explanation = f"ScamShield: {scam['summary']} {explanation}"
    p = BankPayment(payment_ref=ref, account_id=acct.id, customer_ref=acct.customer_ref, payee_name=payee_name,
                    payee_account_no=payee_account_no, amount=amount, channel=channel, remark=remark[:120], risk_band=band,
                    risk_score=max(res["score"], scam["score"]) if band != res["band"] else res["score"], explanation=explanation,
                    indicators=json.dumps(indicators), scenario=scenario)
    db.add(p)
    if band == "low":
        _complete(db, p)
    elif band == "medium":
        p.status = "pending_confirmation"
    else:
        p.status = "held_for_review"
        case = reports.create_case(db, title=f"[{ref}] Held payment ₹{amount:,.0f} to {payee_name or payee_account_no[-4:]}",
                                   customer_ref=acct.customer_ref, priority="urgent" if res["score"] >= 80 else "high",
                                   source_alert_id=res.get("alert_id"), actor_label="demo bank payment hold")
        p.case_ref = case.case_ref
    if band != "low" and res["band"] == "low":   # only ScamShield flagged it: still tell the customer
        service.raise_alert(db, customer_ref=acct.customer_ref, kind="transaction", severity=band, subject_ref=ref, simulated=True,
                            title=f"Payment of ₹{amount:,.0f} needs a closer look", customer_message=scam["summary"],
                            internal_detail=scam["summary"])
    scamshield.record(db, acct.customer_ref, scam, source="payment", payment_ref=ref, payee_account_no=payee_account_no,
                      payee_name=payee_name, amount=amount, case_ref=p.case_ref, simulated=True)
    if scam["level"] != "low":
        audit.log(db, "scamshield:warning", f"{ref} level={scam['level']} action={scam['action']}", user_id=user.id, commit=False)
    db.commit()
    out = payment_dict(p)
    out["message"] = STATUS_TEXT[p.status]
    out["scamshield"] = scam
    out["recommended_action"] = res["recommended_action"]
    out["policy_note"] = res.get("policy_note")
    out["new_balance"] = round(db.query(BankAccount).filter_by(id=acct.id).first().balance, 2)
    return out


def _get_payment(db: Session, acct: BankAccount, ref: str) -> BankPayment:
    p = db.query(BankPayment).filter_by(payment_ref=ref, account_id=acct.id).first()
    if not p:
        raise HTTPException(404, "Payment not found.")
    return p


def confirm_payment(db: Session, user: models.User, acct: BankAccount, ref: str, password: str) -> dict:
    p = _get_payment(db, acct, ref)
    if p.status != "pending_confirmation":
        raise HTTPException(409, "This payment does not need confirmation (or has already been handled).")
    if not auth_utils.verify_password(password, user.password_hash):
        raise HTTPException(403, "Password confirmation failed.")
    _complete(db, p, "Confirmed by the customer after a scam warning.")
    al = db.query(FraudAlert).filter_by(customer_ref=acct.customer_ref, kind="transaction", subject_ref=ref).first()
    if al:
        al.status, al.customer_response = "acknowledged_ok", "confirmed_genuine"
    scamshield.customer_acted(db, ref, "continued")
    audit.log(db, "bank:confirm_payment", f"{ref} amount={p.amount}", user_id=user.id, commit=False)
    db.commit()
    out = payment_dict(p)
    out["message"] = STATUS_TEXT[p.status]
    return out


def cancel_payment(db: Session, user: models.User, acct: BankAccount, ref: str, not_me: bool = False) -> dict:
    p = _get_payment(db, acct, ref)
    if p.status not in ("pending_confirmation", "held_for_review"):
        raise HTTPException(409, "This payment can no longer be cancelled.")
    p.status, p.updated_at = "cancelled", datetime.utcnow()
    p.resolution_note = "Reported by the customer as not made by them." if not_me else "Cancelled by the customer."
    al = db.query(FraudAlert).filter_by(customer_ref=acct.customer_ref, kind="transaction", subject_ref=ref).first()
    if al:
        al.status, al.customer_response = ("reported_not_me" if not_me else "closed"), ("not_me" if not_me else "cancelled")
    scamshield.customer_acted(db, ref, "reported" if not_me else "cancelled")
    audit.log(db, "bank:cancel_payment", f"{ref} not_me={not_me}", user_id=user.id, commit=False)
    db.commit()
    out = payment_dict(p)
    out["message"] = STATUS_TEXT["cancelled"]
    return out


def on_case_decision(db: Session, txn_ref: str, decision: str):
    """Called from the staff case-decision endpoint: applies the investigator's decision to a held payment."""
    for c in db.query(ScamCheck).filter(ScamCheck.payment_ref == txn_ref).all():
        c.review_status = {"confirmed_fraud": "confirmed_scam", "false_positive": "genuine"}.get(decision, "inconclusive")
        c.reviewed_at = datetime.utcnow()
    p = db.query(BankPayment).filter(BankPayment.payment_ref == txn_ref,
                                     BankPayment.status.in_(["held_for_review", "pending_confirmation"])).first()
    if not p:
        return
    if decision == "false_positive":
        _complete(db, p, "Released after review: our team confirmed this payment was genuine.")
    elif decision == "confirmed_fraud":
        p.status, p.resolution_note = "rejected", "Blocked after review: confirmed as fraud. No money left your account."
    else:
        p.status, p.resolution_note = "cancelled", "Cancelled for your protection after an inconclusive review. Contact the bank if this was genuine."
    p.updated_at = datetime.utcnow()


# ------------------------------------------------------------------ statement / overview
def statement(db: Session, acct: BankAccount, q: str | None = None, limit: int = 200) -> list[dict]:
    rows = db.query(BankEntry).filter_by(account_id=acct.id).order_by(BankEntry.ts.desc(), BankEntry.id.desc()).limit(1000).all()
    bal, out = acct.balance, []
    for e in rows:   # running balance computed backwards from the current balance
        out.append({"id": e.id, "ts": e.ts, "description": e.description, "ref": e.ref, "kind": e.kind,
                    "credit": e.amount if e.amount > 0 else 0.0, "debit": -e.amount if e.amount < 0 else 0.0, "balance": round(bal, 2)})
        bal -= e.amount
    if q:
        ql = q.lower()
        out = [r for r in out if ql in (r["description"] or "").lower() or ql in (r["ref"] or "").lower()]
    return out[:limit]


def statement_csv(rows: list[dict], acct: BankAccount) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["# SECURIX DEMO BANK - simulated statement", acct.account_no])
    w.writerow(["Date", "Description", "Reference", "Debit", "Credit", "Balance"])
    for r in rows:
        w.writerow([r["ts"].strftime("%Y-%m-%d %H:%M"), r["description"], r["ref"] or "", f"{r['debit']:.2f}" if r["debit"] else "",
                    f"{r['credit']:.2f}" if r["credit"] else "", f"{r['balance']:.2f}"])
    return buf.getvalue()


def cards_list(db: Session, acct: BankAccount) -> list[dict]:
    return [{"id": c.id, "masked": "XXXX XXXX XXXX " + c.last4, "network": c.network, "kind": c.kind, "status": c.status,
             "online_enabled": c.online_enabled, "international_enabled": c.international_enabled, "daily_limit": c.daily_limit}
            for c in db.query(BankCard).filter_by(account_id=acct.id).all()]


def overview(db: Session, user: models.User, device_id: str | None) -> dict:
    k = kyc_state(db, user)
    acct = get_account(db, user)
    out = {"kyc": k, "account": None, "simulated": True}
    if not acct:
        return out
    ref = acct.customer_ref
    pay = db.query(BankPayment).filter_by(account_id=acct.id).order_by(BankPayment.created_at.desc()).limit(8).all()
    attention = [payment_dict(p) for p in pay if p.status in ("pending_confirmation", "held_for_review")]
    open_alerts = db.query(func.count(FraudAlert.id)).filter(FraudAlert.customer_ref == ref, FraudAlert.status == "open").scalar() or 0
    known = db.query(Device).filter_by(customer_ref=ref, device_hash=device_hash(device_id), revoked=False).first()
    out.update({
        "account": account_dict(acct, user),
        "recent": statement(db, acct, limit=6),
        "attention": attention,
        "payments": [payment_dict(p) for p in pay],
        "cards": cards_list(db, acct),
        "spent_today": round(_spent_today(db, acct), 2),
        "security": {"open_alerts": int(open_alerts), "this_device_known": bool(known), "this_device_trusted": bool(known and known.trusted)},
    })
    return out


# ------------------------------------------------------------------ demo history + scenarios
def ensure_demo_history(db: Session, user: models.User, acct: BankAccount, device_id: str | None):
    """A new account has no behaviour to compare against, which makes every demo look 'cold'. Add ~30 days of
    ordinary, clearly-simulated payments to two long-standing payees so scenarios have a realistic baseline."""
    ref = acct.customer_ref
    if db.query(func.count(Transaction.id)).filter(Transaction.customer_ref == ref, Transaction.txn_ref.like("SXH-%")).scalar():
        return
    rng = random.Random(ref)
    now = datetime.utcnow()
    payees = [("Rent - Kumar Properties", "DEMO" + "".join(rng.choice("0123456789") for _ in range(8))),
              ("Daily Mart Groceries", "DEMO" + "".join(rng.choice("0123456789") for _ in range(8)))]
    dh = device_hash(device_id)
    service.upsert_device(db, ref, dh, now - timedelta(days=60), simulated=True, trusted=True, label="This device")
    d = db.query(Device).filter_by(customer_ref=ref, device_hash=dh).first()
    if d:
        d.first_seen = now - timedelta(days=60)
    for name, no in payees:
        if not db.query(Beneficiary).filter_by(customer_ref=ref, beneficiary_account_ref=no).first():
            db.add(Beneficiary(customer_ref=ref, beneficiary_account_ref=no, nickname=name, added_at=now - timedelta(days=55), is_simulated=True))
    total = 0.0
    for i in range(18):
        day = rng.randint(1, 29)
        ts = (now - timedelta(days=day)).replace(hour=rng.choice([10, 12, 17, 19]), minute=rng.randint(0, 59))
        name, no = payees[0] if i % 6 == 0 else payees[1]
        amt = float(rng.randint(8000, 12000)) if i % 6 == 0 else float(rng.randint(250, 1800))
        total += amt
        tref = f"SXH-{uuid.uuid4().hex[:10]}"
        db.add(Transaction(txn_ref=tref, customer_ref=ref, account_ref=acct.account_no, beneficiary_account_ref=no, amount=amt, channel="upi",
                           device_hash=dh, ts=ts, is_simulated=True, label="legit"))
        _entry(db, acct, -amt, f"UPI to {name}", ref=tref, kind="history", ts=ts)
    # date the account as opened 31 days ago so the ledger reads chronologically (opening, salary, spending, today)
    opening = db.query(BankEntry).filter_by(account_id=acct.id, kind="opening").first()
    if opening:
        opening.ts = now - timedelta(days=31)
    acct.opened_at = now - timedelta(days=31)
    # the ordinary spending above is funded by a matching salary credit, so the demo balance stays healthy
    _entry(db, acct, total, "Salary credit (simulated)", kind="history", ts=now - timedelta(days=30))
    db.commit()


def _payee_or_create(db: Session, acct: BankAccount, name: str, no: str, device_id: str | None, *, record: bool) -> str:
    if record and not db.query(Beneficiary).filter_by(customer_ref=acct.customer_ref, beneficiary_account_ref=no).first():
        service.assess_beneficiary(db, acct.customer_ref, no, device_hash=device_hash(device_id), simulated=True, record=True)
        b = db.query(Beneficiary).filter_by(customer_ref=acct.customer_ref, beneficiary_account_ref=no).first()
        b.nickname = name
        db.commit()
    return no


SCENARIOS = [
    {"key": "everyday", "title": "Everyday payment", "expect": "low",
     "story": "You pay ₹850 to a grocer you have paid many times, from your usual device.",
     "teaches": "Normal behaviour passes instantly - no friction for genuine customers."},
    {"key": "scam_payee", "title": "Scam: urgent new payee", "expect": "medium",
     "story": "Someone phones pretending to be from your bank and talks you into sending ₹38,000 to a brand-new payee, urgently.",
     "teaches": "A scam warning and a password re-confirmation appear before any money moves."},
    {"key": "stolen_device", "title": "Account takeover: unknown device", "expect": "high",
     "story": "A fraudster logs in from a device never seen before and tries to send ₹95,000 to a new account.",
     "teaches": "The payment is held, an alert and an investigator case are opened, and the customer is told why."},
    {"key": "mule_account", "title": "Payment to a mule account", "expect": "high",
     "story": "You are asked to pay ₹60,000 into an account that already receives money from many unrelated people.",
     "teaches": "Network analysis flags the receiving account, not just your behaviour (a small simulated mule ring is created for this)."},
    {"key": "card_testing", "title": "Rapid small test payments", "expect": "high",
     "story": "Five small payments in a minute to one new payee - a classic way to test stolen credentials.",
     "teaches": "Velocity checks catch bursts even when every single amount looks harmless."},
]


def list_scenarios() -> list[dict]:
    return SCENARIOS


MULE_DEMO_ACCOUNT = "MULEDEMO01"


def ensure_demo_mule_ring(db: Session) -> str:
    """Creates (once) a small, clearly-simulated money-mule ring: eight unrelated victims pay one account in a few
    hours and it immediately forwards ~90% onward. The mule engine then scores it as a real network signal."""
    if db.query(func.count(Transaction.id)).filter(Transaction.beneficiary_account_ref == MULE_DEMO_ACCOUNT).scalar():
        return MULE_DEMO_ACCOUNT
    rng = random.Random(11)
    base = datetime.utcnow() - timedelta(hours=7)
    for i in range(8):
        amt = float(rng.randint(12000, 24000))
        t_in = base + timedelta(minutes=20 * i)
        db.add(Transaction(txn_ref=f"SXM-in{i}-{uuid.uuid4().hex[:6]}", customer_ref=f"MVC{i:03d}", account_ref=f"VICT{i:04d}",
                           beneficiary_account_ref=MULE_DEMO_ACCOUNT, amount=amt, channel="imps", ts=t_in, is_simulated=True, label="fraud"))
        db.add(Transaction(txn_ref=f"SXM-out{i}-{uuid.uuid4().hex[:6]}", customer_ref="MULECUST01", account_ref=MULE_DEMO_ACCOUNT,
                           beneficiary_account_ref="MULEDEMO02", amount=round(amt * 0.9, 2), channel="imps",
                           ts=t_in + timedelta(minutes=35), is_simulated=True, label="fraud"))
    db.commit()
    service.invalidate_network_cache()
    return MULE_DEMO_ACCOUNT


def run_scenario(db: Session, user: models.User, acct: BankAccount, key: str, device_id: str | None, ip: str | None) -> dict:
    sc = next((s for s in SCENARIOS if s["key"] == key), None)
    if not sc:
        raise HTTPException(404, "Unknown scenario.")
    ensure_demo_history(db, user, acct, device_id)
    acct = db.query(BankAccount).filter_by(id=acct.id).first()
    ref = acct.customer_ref
    steps = []
    attacker = "demo-attacker-" + uuid.uuid4().hex[:8]

    def pay(name, no, amount, dev, remark, channel="upi"):
        needed = amount + 1
        if acct.balance < needed:
            raise HTTPException(400, "Not enough demo balance for this scenario. Use 'Reset my demo' on the Demo Lab page.")
        r = submit_payment(db, user, acct, payee_account_no=no, payee_name=name, amount=amount, channel=channel, remark=remark,
                           device_id=dev, ip=ip, scenario=key)
        steps.append(r)
        return r

    if key == "everyday":
        no = db.query(Beneficiary).filter(Beneficiary.customer_ref == ref, Beneficiary.nickname == "Daily Mart Groceries").first()
        name, no = "Daily Mart Groceries", no.beneficiary_account_ref
        pay(name, no, 850.0, device_id, "groceries")
    elif key == "scam_payee":
        name = "Priya Nair (new)"
        no = "SCAM" + uuid.uuid4().hex[:8].upper()
        _payee_or_create(db, acct, name, no, device_id, record=True)
        pay(name, no, 38000.0, device_id, "urgent - bank officer asked me to transfer")
    elif key == "stolen_device":
        name = "Rahul Verma (new)"
        no = "NEW" + uuid.uuid4().hex[:9].upper()
        _payee_or_create(db, acct, name, no, attacker, record=True)
        pay(name, no, 95000.0, attacker, "transfer", channel="imps")
    elif key == "mule_account":
        no = ensure_demo_mule_ring(db)
        name = "Account ending " + no[-4:]
        _payee_or_create(db, acct, name, no, device_id, record=True)
        pay(name, no, 60000.0, device_id, "payment", channel="imps")
    elif key == "card_testing":
        name = "Online Store (new)"
        no = "TEST" + uuid.uuid4().hex[:8].upper()
        _payee_or_create(db, acct, name, no, attacker, record=True)
        base = datetime.utcnow()
        for i in range(5):
            r = submit_payment(db, user, acct, payee_account_no=no, payee_name=name, amount=float(199 + i * 100), channel="upi",
                               remark="test", device_id=attacker, ip=ip, scenario=key, ts=base + timedelta(seconds=10 * i))
            steps.append(r)
    final = steps[-1]
    worst = max(steps, key=lambda s: {"low": 0, "medium": 1, "high": 2}.get(s["risk_band"], 0))
    return {"scenario": sc, "result": worst, "steps": steps,
            "customer_sees": worst["message"],
            "staff_sees": ("A new alert and case are open in Fraud intelligence." if worst["risk_band"] != "low" else "Nothing - low risk payments are not queued."),
            "case_ref": worst.get("case_ref"), "matched_expectation": worst["risk_band"] == sc["expect"], "last": final}


def reset_demo(db: Session, user: models.User, acct: BankAccount):
    ref = acct.customer_ref
    refs = [r[0] for r in db.query(Transaction.txn_ref).filter(Transaction.customer_ref == ref, Transaction.is_simulated == True).all()]  # noqa: E712
    if refs:
        db.query(RiskAssessment).filter(RiskAssessment.subject_ref.in_(refs)).delete(synchronize_session=False)
        db.query(FraudAlert).filter(FraudAlert.customer_ref == ref, FraudAlert.subject_ref.in_(refs)).delete(synchronize_session=False)
        db.query(Transaction).filter(Transaction.txn_ref.in_(refs)).delete(synchronize_session=False)
    db.query(ScamCheck).filter(ScamCheck.customer_ref == ref, ScamCheck.is_simulated == True).delete(synchronize_session=False)  # noqa: E712
    db.query(BankPayment).filter_by(account_id=acct.id).delete(synchronize_session=False)
    db.query(BankEntry).filter_by(account_id=acct.id).delete(synchronize_session=False)
    db.query(Beneficiary).filter(Beneficiary.customer_ref == ref, Beneficiary.is_simulated == True).delete(synchronize_session=False)  # noqa: E712
    acct.balance = OPENING_BALANCE
    _entry(db, acct, OPENING_BALANCE, "Account opening balance (simulated)", kind="opening")
    audit.log(db, "bank:reset_demo", f"customer={ref}", user_id=user.id, commit=False)
    db.commit()
