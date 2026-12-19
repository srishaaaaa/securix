"""ScamShield API: customer checks and scam reports, staff review."""
import json
import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import auth as auth_utils
from .. import models
from ..bank_models import BankPayment
from ..core import audit
from ..core.rate_limit import rate_limit
from ..core.rbac import require_permission
from ..database import get_db
from ..fraud_models import Beneficiary, FraudCase, FraudReport, ScamCheck
from ..modules import bank as bank_service
from ..modules import reports, scamshield
from ..modules.risk_engine import TxnInput
from .cases import apply_decision
from .bank import customer

router = APIRouter(prefix="/api/scamshield", tags=["scamshield"])


@router.get("/status")
def status(user=Depends(customer), db: Session = Depends(get_db)):
    ref = user.customer_ref
    rows = db.query(ScamCheck).filter(ScamCheck.customer_ref == ref).order_by(ScamCheck.created_at.desc()).limit(20).all() if ref else []
    acct = bank_service.get_account(db, user)
    payees = db.query(Beneficiary).filter_by(customer_ref=acct.customer_ref).all() if acct else []
    waiting = [bank_service.payment_dict(p) for p in db.query(BankPayment).filter(
        BankPayment.account_id == acct.id, BankPayment.status.in_(["pending_confirmation", "held_for_review"])).all()] if acct else []
    return {"has_account": bool(acct), "recent": [scamshield.check_dict(c) for c in rows], "waiting": waiting,
            "payees": [{"id": b.id, "name": b.nickname or "Payee", "account_no": b.beneficiary_account_ref} for b in payees],
            "tips": scamshield.SAFETY_TIPS,
            "scope_note": "ScamShield only looks at your payments and what you choose to share. It does not read your calls, SMS or chats."}


class MessageIn(BaseModel):
    text: str = Field(min_length=5, max_length=4000)


@router.post("/analyze-message", dependencies=[Depends(rate_limit("scam-message", 30, 3600))])
def analyze_message(body: MessageIn, user=Depends(customer), db: Session = Depends(get_db)):
    res = scamshield.analyse_message(body.text)
    audit.log(db, "scamshield:message_check", f"level={res['level']} flags={','.join(f['code'] for f in res['flags'])}", user_id=user.id)
    return res


class AnalyzeIn(BaseModel):
    payee_account_no: str = Field(pattern=r"^[A-Za-z0-9]{6,20}$")
    amount: float = Field(gt=0, le=1_000_000)
    remark: str = Field(default="", max_length=120)
    message: Optional[str] = Field(default=None, max_length=4000)
    asked_by_stranger: bool = False
    feeling_rushed: bool = False
    on_call: bool = False


@router.post("/analyze", dependencies=[Depends(rate_limit("scam-analyze", 60, 3600))])
def analyze(body: AnalyzeIn, user=Depends(customer), db: Session = Depends(get_db), x_device_id: Optional[str] = Header(default=None)):
    """Pre-payment check. Moves no money."""
    a = bank_service.require_account(db, user)
    payee = body.payee_account_no.strip().upper()
    t = TxnInput("PRE-" + uuid.uuid4().hex[:12], a.customer_ref, a.account_no, payee, round(body.amount, 2), scamshield.now_ts(),
                 bank_service.device_hash(x_device_id), "upi")
    res = scamshield.evaluate(db, t, scamshield.preview_engine(db, t), remark=body.remark, message=body.message,
                              declared={"asked_by_stranger": body.asked_by_stranger, "feeling_rushed": body.feeling_rushed, "on_call": body.on_call})
    scamshield.record(db, a.customer_ref, res, source="precheck", payee_account_no=payee, amount=t.amount, simulated=True)
    audit.log(db, "scamshield:precheck", f"level={res['level']} action={res['action']}", user_id=user.id, commit=False)
    db.commit()
    return res


class ReportIn(BaseModel):
    description: str = Field(min_length=10, max_length=2000)
    payment_ref: Optional[str] = Field(default=None, max_length=64)
    payee_account_no: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9]{6,20}$")


@router.post("/report", dependencies=[Depends(rate_limit("scam-report", 10, 3600))])
def report(body: ReportIn, user=Depends(customer), db: Session = Depends(get_db)):
    a = bank_service.require_account(db, user)
    payment = None
    if body.payment_ref:
        payment = db.query(BankPayment).filter_by(payment_ref=body.payment_ref, account_id=a.id).first()
        if not payment:
            raise HTTPException(404, "Payment not found.")
    payee = payment.payee_account_no if payment else (body.payee_account_no or "").strip().upper() or None
    r = reports.create_report(db, customer_ref=a.customer_ref, category=None, description=body.description,
                              amount=payment.amount if payment else None, txn_ref=body.payment_ref, simulated=True)
    case = db.query(FraudCase).filter_by(id=r.case_id).first() if r.case_id else None
    if not case and payment and payment.case_ref:
        case = db.query(FraudCase).filter_by(case_ref=payment.case_ref).first()
    if not case:
        case = reports.create_case(db, title=f"[{r.reference}] Customer-reported scam", customer_ref=a.customer_ref, priority="high",
                                   source_report_id=r.id, actor_label="ScamShield report")
        r.case_id, r.status = case.id, "under_review"

    rows = db.query(ScamCheck).filter_by(payment_ref=body.payment_ref).all() if payment else []
    if not rows:
        blank = {"score": 0.0, "level": "medium", "action": "warn", "indicators": []}
        rows = [scamshield.record(db, a.customer_ref, blank, source="report", payment_ref=body.payment_ref, payee_account_no=payee,
                                  payee_name=payment.payee_name if payment else "", amount=payment.amount if payment else None, simulated=True)]
    for c in rows:
        c.customer_action, c.report_ref, c.case_ref = "reported", r.reference, case.case_ref

    stopped = False
    if payment and payment.status in ("pending_confirmation", "held_for_review"):
        payment.status, payment.resolution_note = "cancelled", "Stopped because you reported it as a scam. No money left your account."
        payment.case_ref = case.case_ref
        stopped = True
    audit.log(db, "scamshield:report", f"{r.reference} payment={body.payment_ref or '-'} case={case.case_ref}", user_id=user.id, commit=False)
    db.commit()
    message = f"Report {r.reference} received. Our fraud team will review it (case {case.case_ref})."
    if stopped:
        message += " The waiting payment was stopped."
    elif payment and payment.status == "completed":
        message += " This payment already left your account - contact your bank's helpline now; recovery is not guaranteed."
    return {"reference": r.reference, "case_ref": case.case_ref, "stopped": stopped, "message": message}


# ------------------------------------------------------------------ staff
@router.get("/admin/flagged")
def flagged(level: Optional[str] = None, review: Optional[str] = None, limit: int = Query(100, le=300),
            user=Depends(require_permission("txn:read")), db: Session = Depends(get_db)):
    qs = db.query(ScamCheck).filter((ScamCheck.level != "low") | (ScamCheck.customer_action == "reported"))
    if level:
        qs = qs.filter(ScamCheck.level == level)
    if review:
        qs = qs.filter(ScamCheck.review_status == review)
    rows = qs.order_by(ScamCheck.created_at.desc()).limit(limit).all()
    pay = {p.payment_ref: p.status for p in db.query(BankPayment).filter(BankPayment.payment_ref.in_([c.payment_ref for c in rows if c.payment_ref])).all()}
    return [{**scamshield.check_dict(c, staff=True), "payment_status": pay.get(c.payment_ref)} for c in rows]


@router.get("/admin/checks/{check_id}")
def detail(check_id: str, user=Depends(require_permission("txn:read")), db: Session = Depends(get_db)):
    c = db.query(ScamCheck).filter_by(id=check_id).first()
    if not c:
        raise HTTPException(404, "Check not found.")
    out = scamshield.check_dict(c, staff=True)
    p = db.query(BankPayment).filter_by(payment_ref=c.payment_ref).first() if c.payment_ref else None
    out["payment"] = bank_service.payment_dict(p) if p else None
    out["recipient"] = scamshield.recipient_flags(db, c.payee_account_no) if c.payee_account_no else None
    r = db.query(FraudReport).filter_by(reference=c.report_ref).first() if c.report_ref else None
    out["report"] = {"reference": r.reference, "description": r.description, "status": r.status} if r else None
    trail = []
    if c.payment_ref:
        trail = db.query(models.AuditLog).filter(models.AuditLog.detail.like(f"%{c.payment_ref}%")).order_by(models.AuditLog.created_at).all()
    out["audit_trail"] = [{"at": a.created_at, "action": a.action, "detail": a.detail} for a in trail]
    audit.log(db, "access:scam_check", f"check={c.id}", user_id=user.id)
    return out


class DecisionIn(BaseModel):
    decision: Literal["confirmed_scam", "genuine", "inconclusive"]
    note: str = Field(min_length=10, max_length=2000)


@router.post("/admin/checks/{check_id}/decision")
def decide(check_id: str, body: DecisionIn, user=Depends(require_permission("case:decide")), db: Session = Depends(get_db)):
    c = db.query(ScamCheck).filter_by(id=check_id).first()
    if not c:
        raise HTTPException(404, "Check not found.")
    if c.review_status != "pending":
        raise HTTPException(409, "This item was already reviewed.")
    case = db.query(FraudCase).filter_by(case_ref=c.case_ref).first() if c.case_ref else None
    mapped = {"confirmed_scam": "confirmed_fraud", "genuine": "false_positive", "inconclusive": "inconclusive"}[body.decision]
    if case and not case.status.value.startswith("closed"):
        apply_decision(db, case, user, mapped, body.note)     # same four-eyes rule and payment handling as Cases
        if c.payment_ref:
            bank_service.on_case_decision(db, c.payment_ref, mapped)
    elif c.payment_ref and body.decision == "confirmed_scam":
        bank_service.on_case_decision(db, c.payment_ref, mapped)
    # A "genuine" review never completes a payment the customer has not confirmed.
    c.review_status, c.review_note, c.reviewed_by_id, c.reviewed_at = body.decision, body.note, user.id, scamshield.now_ts()
    audit.log(db, "scamshield:decision", f"check={c.id} payment={c.payment_ref or '-'} decision={body.decision}", user_id=user.id, commit=False)
    db.commit()
    return {**scamshield.check_dict(c, staff=True), "indicators": json.loads(c.indicators or "[]")}
