"""Customer-facing SECURIX Security Centre API.

Authentication: the signed-in SECURIX user must be linked to a bank `customer_ref`.
In a real deployment the bank's gateway authenticates the customer and this link
comes from the bank session; here the JWT user + `customer_ref` stand in for it.
Sensitive actions (remove device, protection requests) require the customer to
re-enter their password - a stand-in for the bank's own step-up authentication.
SECURIX never executes freezes/blocks itself: it records a REQUEST for the bank.
"""
import json
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import auth as auth_utils, models
from ..core import audit
from ..core.rate_limit import rate_limit
from ..database import get_db
from ..fraud_models import (Beneficiary, Device, FraudAlert, FraudReport, LoginEvent, ProtectionRequest, RiskAssessment, Transaction)
from ..modules import reports, service

router = APIRouter(prefix="/api/security-centre", tags=["security-centre"])


def me(user: models.User = Depends(auth_utils.get_current_user)) -> models.User:
    if not user.customer_ref:
        raise HTTPException(409, "Your SECURIX login is not linked to a bank customer profile yet.")
    return user


class Reauth(BaseModel):
    current_password: str = Field(min_length=1, max_length=72)


def _reauth(user: models.User, password: str):
    if not auth_utils.verify_password(password, user.password_hash):
        raise HTTPException(403, "Password confirmation failed.")


@router.get("/overview")
def overview(user: models.User = Depends(me), db: Session = Depends(get_db)):
    ref = user.customer_ref
    risk = service.unified_customer_risk(db, ref)
    open_alerts = db.query(FraudAlert).filter(FraudAlert.customer_ref == ref, FraudAlert.status == "open").count()
    devs = db.query(Device).filter_by(customer_ref=ref, revoked=False).all()
    untrusted = [d for d in devs if not d.trusted]
    v = db.query(models.Verification).filter_by(user_id=user.id).order_by(models.Verification.created_at.desc()).first()
    recs = []
    if open_alerts:
        recs.append({"id": "review_alerts", "text": f"Review {open_alerts} security alert(s).", "severity": "high"})
    if untrusted:
        recs.append({"id": "review_devices", "text": f"Confirm or remove {len(untrusted)} device(s) you haven't marked as yours.", "severity": "medium"})
    if not v or v.status.value != "approved":
        recs.append({"id": "complete_kyc", "text": "Finish identity verification to unlock full protection.", "severity": "medium"})
    recs.append({"id": "never_share", "text": "Your bank never asks for your PIN, OTP or to install screen-sharing apps.", "severity": "info"})
    status = "attention" if (open_alerts or risk["band"] == "high") else "watch" if (untrusted or risk["band"] == "medium") else "secure"
    return {"customer_ref": ref, "status": status, "risk": {"band": risk["band"], "explanation": risk["explanation"]},
            "open_alerts": open_alerts, "devices": {"total": len(devs), "unconfirmed": len(untrusted)},
            "identity": {"status": v.status.value if v else "not_started", "verification_id": v.id if v else None},
            "recommendations": recs}


@router.get("/devices")
def devices(user: models.User = Depends(me), db: Session = Depends(get_db)):
    rows = db.query(Device).filter_by(customer_ref=user.customer_ref).order_by(Device.last_seen.desc()).all()
    return [{"id": d.id, "label": d.label or d.model or "Device", "os": d.os, "first_seen": d.first_seen, "last_seen": d.last_seen,
             "trusted": d.trusted, "revoked": d.revoked, "device_hash_tail": d.device_hash[-6:]} for d in rows]


@router.post("/devices/{device_id}/trust")
def trust_device(device_id: str, body: Reauth, user: models.User = Depends(me), db: Session = Depends(get_db)):
    _reauth(user, body.current_password)
    d = db.query(Device).filter_by(id=device_id, customer_ref=user.customer_ref).first()
    if not d:
        raise HTTPException(404, "Device not found.")
    d.trusted, d.revoked = True, False
    audit.log(db, "customer:device_trusted", f"device={d.id}", user_id=user.id)
    return {"ok": True}


@router.delete("/devices/{device_id}")
def remove_device(device_id: str, body: Reauth, user: models.User = Depends(me), db: Session = Depends(get_db)):
    _reauth(user, body.current_password)
    d = db.query(Device).filter_by(id=device_id, customer_ref=user.customer_ref).first()
    if not d:
        raise HTTPException(404, "Device not found.")
    d.revoked, d.trusted = True, False
    req = reports.create_protection_request(db, customer_ref=user.customer_ref, kind="revoke_sessions",
                                            reason=f"Customer removed device {d.device_hash[-6:]}; revoke its active sessions")
    audit.log(db, "customer:device_removed", f"device={d.id} request={req.reference}", user_id=user.id)
    return {"ok": True, "session_revocation_request": req.reference,
            "note": "Device removed from SECURIX. Ending its live bank sessions needs the bank's confirmation (request submitted)."}


@router.get("/login-activity")
def login_activity(user: models.User = Depends(me), db: Session = Depends(get_db), limit: int = 30):
    rows = db.query(LoginEvent).filter_by(customer_ref=user.customer_ref).order_by(LoginEvent.ts.desc()).limit(min(limit, 100)).all()
    return [{"id": r.id, "ts": r.ts, "event_type": r.event_type, "success": r.success, "city": r.geo_city, "risk_band": r.risk_band,
             "reasons": [i["label"] for i in json.loads(r.indicators or "[]")[:3]]} for r in rows]


@router.get("/alerts")
def alerts(user: models.User = Depends(me), db: Session = Depends(get_db)):
    rows = db.query(FraudAlert).filter_by(customer_ref=user.customer_ref).order_by(FraudAlert.created_at.desc()).limit(50).all()
    out = []
    for a in rows:
        d = {"id": a.id, "kind": a.kind, "severity": a.severity, "title": a.title, "message": a.customer_message, "status": a.status,
             "created_at": a.created_at, "simulated": a.is_simulated}
        if a.kind == "transaction" and a.subject_ref:
            ra = db.query(RiskAssessment).filter_by(subject_type="transaction", subject_ref=a.subject_ref).first()
            if ra:
                d["why"] = [{"label": i["label"], "detail": i.get("evidence", "")} for i in json.loads(ra.indicators)[:5]]
        out.append(d)
    return out


class RespondIn(BaseModel):
    response: Literal["me", "not_me"]


@router.post("/alerts/{alert_id}/respond")
def respond_alert(alert_id: str, body: RespondIn, user: models.User = Depends(me), db: Session = Depends(get_db)):
    a = db.query(FraudAlert).filter_by(id=alert_id, customer_ref=user.customer_ref).first()
    if not a:
        raise HTTPException(404, "Alert not found.")
    a.customer_response = body.response
    result = {"ok": True}
    if body.response == "me":
        a.status = "acknowledged_ok"
        audit.log(db, "customer:alert_confirmed_ok", f"alert={a.id}", user_id=user.id)
    else:
        a.status = "reported_not_me"
        r = reports.create_report(db, customer_ref=user.customer_ref, category=None, simulated=a.is_simulated,
                                  description=f"Customer says this was not them: {a.title}. {a.internal_detail or ''} urgent hacked immediately")
        a.case_id = r.case_id
        audit.log(db, "customer:alert_not_me", f"alert={a.id} report={r.reference}", user_id=user.id)
        result.update(report_reference=r.reference, next_step="We opened a fraud report. Use Emergency Protection to ask your bank to restrict your account or card now.")
    db.commit()
    return result


@router.get("/beneficiary-warnings")
def beneficiary_warnings(user: models.User = Depends(me), db: Session = Depends(get_db)):
    out = []
    for b in db.query(Beneficiary).filter_by(customer_ref=user.customer_ref).all():
        res = service.assess_beneficiary(db, user.customer_ref, b.beneficiary_account_ref, record=False)
        if res["band"] != "low":
            out.append({"payee": "account ending " + b.beneficiary_account_ref[-4:], "band": res["band"], "reasons": [i["label"] for i in res["indicators"]]})
    return out


class ReportIn(BaseModel):
    category: Optional[str] = Field(default=None, max_length=40)
    description: str = Field(min_length=10, max_length=4000)
    amount: Optional[float] = Field(default=None, ge=0, le=1e9)
    txn_ref: Optional[str] = Field(default=None, max_length=64)


@router.post("/reports", dependencies=[Depends(rate_limit("report", 10, 3600))])
def new_report(body: ReportIn, user: models.User = Depends(me), db: Session = Depends(get_db)):
    r = reports.create_report(db, customer_ref=user.customer_ref, category=body.category, description=body.description, amount=body.amount, txn_ref=body.txn_ref)
    audit.log(db, "customer:fraud_report", f"ref={r.reference} cat={r.category} urgency={r.urgency}", user_id=user.id)
    tri = reports.classify(body.description, body.amount)
    return {"reference": r.reference, "status": r.status, "category": r.category, "category_label": reports.CAT_LABEL[r.category],
            "urgency": r.urgency, "advice": tri["advice"]}


@router.post("/reports/triage")
def triage(body: ReportIn, user: models.User = Depends(me)):
    """Live suggestion while the customer types (no data stored)."""
    return reports.classify(body.description, body.amount)


@router.get("/reports")
def my_reports(user: models.User = Depends(me), db: Session = Depends(get_db)):
    rows = db.query(FraudReport).filter_by(customer_ref=user.customer_ref).order_by(FraudReport.created_at.desc()).all()
    return [{"reference": r.reference, "category": reports.CAT_LABEL.get(r.category, r.category), "status": r.status, "urgency": r.urgency,
             "amount": r.amount, "created_at": r.created_at, "updated_at": r.updated_at, "simulated": r.is_simulated} for r in rows]


class ProtectIn(Reauth):
    kind: Literal["account_hold", "txn_restriction", "card_block"]
    reason: str = Field(default="", max_length=1000)


@router.post("/protection-requests", dependencies=[Depends(rate_limit("protect", 10, 3600))])
def request_protection(body: ProtectIn, user: models.User = Depends(me), db: Session = Depends(get_db)):
    _reauth(user, body.current_password)
    p = reports.create_protection_request(db, customer_ref=user.customer_ref, kind=body.kind, reason=body.reason)
    audit.log(db, "customer:protection_request", f"ref={p.reference} kind={p.kind}", user_id=user.id)
    return {"reference": p.reference, "status": p.status, "note": p.status_note}


@router.get("/protection-requests")
def my_protection(user: models.User = Depends(me), db: Session = Depends(get_db)):
    rows = db.query(ProtectionRequest).filter_by(customer_ref=user.customer_ref).order_by(ProtectionRequest.created_at.desc()).all()
    return [{"reference": r.reference, "kind": r.kind, "status": r.status, "note": r.status_note, "created_at": r.created_at, "updated_at": r.updated_at,
             "simulated": r.is_simulated} for r in rows]


@router.get("/recent-payments")
def recent_payments(user: models.User = Depends(me), db: Session = Depends(get_db)):
    rows = db.query(Transaction).filter_by(customer_ref=user.customer_ref).order_by(Transaction.ts.desc()).limit(15).all()
    ra = {r.subject_ref: r for r in db.query(RiskAssessment).filter(RiskAssessment.subject_ref.in_([t.txn_ref for t in rows])).all()} if rows else {}
    return [{"txn_ref": t.txn_ref, "ts": t.ts, "amount": t.amount, "payee": "account ending " + t.beneficiary_account_ref[-4:], "channel": t.channel,
             "risk_band": ra[t.txn_ref].band if t.txn_ref in ra else None} for t in rows]
