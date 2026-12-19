"""Customer fraud reports + AI-assisted complaint triage + case helpers.

Triage is a transparent keyword/phrase classifier (no external LLM call: complaint
text is personal data and must not leave the bank's boundary). It only SUGGESTS a
category/urgency to speed up routing; a human always confirms."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..fraud_models import (CaseEvent, CaseStatus, FraudAlert, FraudCase, FraudReport, ProtectionRequest,
                            RiskAssessment, Transaction)

CATEGORIES = {
    "unauthorized_transfer": ["unauthori", "didn't make", "did not make", "not me", "money debited", "deducted without", "transfer i did not"],
    "upi_scam": ["upi", "collect request", "qr code", "scan", "refund", "phonepe", "gpay", "google pay", "paytm", "wrong number"],
    "phishing": ["phishing", "fake website", "link", "sms link", "clicked", "login page", "fake app", "lookalike"],
    "fake_support_call": ["called me", "phone call", "caller", "customer care", "pretended", "claimed to be", "anydesk", "teamviewer", "screen shar", "remote"],
    "identity_theft": ["identity", "my pan", "my aadhaar", "kyc misuse", "account opened in my name", "loan in my name"],
    "suspicious_login": ["login", "sign in", "signed in", "password changed", "new device", "otp i didn't request", "sim"],
    "card_fraud": ["card", "atm", "pos", "swipe", "cvv"],
}
CAT_LABEL = {"unauthorized_transfer": "Unauthorised transfer", "upi_scam": "UPI scam", "phishing": "Phishing / fake website",
             "fake_support_call": "Fake customer-support call", "identity_theft": "Identity theft",
             "suspicious_login": "Suspicious login", "card_fraud": "Card fraud", "other": "Other"}
URGENT = ["just now", "right now", "immediately", "hacked", "shared otp", "shared my otp", "gave otp", "told them my pin", "anydesk",
          "teamviewer", "still on the call", "money is being", "all my money", "emptied"]


def classify(text: str, amount: float | None = None) -> dict:
    t = (text or "").lower()
    scores = {c: sum(1 for k in kws if k in t) for c, kws in CATEGORIES.items()}
    best = max(scores, key=scores.get)
    cat = best if scores[best] > 0 else "other"
    urgent_hits = [u for u in URGENT if u in t]
    urgency = "critical" if (urgent_hits and (amount or 0) >= 10000) or len(urgent_hits) >= 2 else \
        "high" if urgent_hits or (amount or 0) >= 50000 else "normal"
    advice = ["Do not share OTP, PIN or passwords with anyone.", "Contact your bank's official helpline from the number on your card/app."]
    if urgency in ("high", "critical"):
        advice.insert(0, "Use Emergency Protection now to ask your bank to restrict transactions or block your card.")
    if cat == "fake_support_call":
        advice.append("If a caller asked you to install a screen-sharing app, uninstall it and do not log in until your bank confirms your device is safe.")
    return {"category": cat, "label": CAT_LABEL[cat], "urgency": urgency, "matched_signals": urgent_hits, "advice": advice}


def _next_ref(db: Session, prefix: str, model) -> str:
    # highest issued number + 1: a row count would repeat a reference after simulated rows are deleted
    col = model.case_ref if hasattr(model, "case_ref") else model.reference
    head = f"{prefix}-{datetime.utcnow().year}-"
    last = db.query(func.max(col)).filter(col.like(head + "%")).scalar()
    return f"{head}{(int(last[len(head):]) if last else 0) + 1:06d}"


def create_case(db: Session, *, title, customer_ref=None, priority="medium", source_alert_id=None, source_report_id=None,
                created_by_id=None, actor_label="system") -> FraudCase:
    c = FraudCase(case_ref=_next_ref(db, "SXC", FraudCase), title=title, customer_ref=customer_ref, priority=priority,
                  source_alert_id=source_alert_id, source_report_id=source_report_id, created_by_id=created_by_id)
    db.add(c)
    db.flush()
    db.add(CaseEvent(case_id=c.id, actor_id=created_by_id, event_type="status", detail=f"Case opened by {actor_label}"))
    return c


def create_report(db: Session, *, customer_ref: str, category: str | None, description: str, amount: float | None = None,
                  txn_ref: str | None = None, simulated: bool = False) -> FraudReport:
    tri = classify(description, amount)
    cat = category if category in CAT_LABEL else tri["category"]
    r = FraudReport(reference=_next_ref(db, "SXR", FraudReport), customer_ref=customer_ref, category=cat, suggested_category=tri["category"],
                    urgency=tri["urgency"], description=description, amount=amount, txn_ref=txn_ref, is_simulated=simulated)
    db.add(r)
    db.flush()
    if tri["urgency"] in ("high", "critical"):
        case = create_case(db, title=f"[{r.reference}] {CAT_LABEL[cat]} - {tri['urgency']} urgency", customer_ref=customer_ref,
                           priority="urgent" if tri["urgency"] == "critical" else "high", source_report_id=r.id, actor_label="complaint triage")
        r.case_id, r.status = case.id, "under_review"
    db.commit()
    return r


def create_protection_request(db: Session, *, customer_ref: str, kind: str, reason: str, simulated=False) -> ProtectionRequest:
    p = ProtectionRequest(reference=_next_ref(db, "SXP", ProtectionRequest), customer_ref=customer_ref, kind=kind, reason=reason,
                          status="submitted", is_simulated=simulated,
                          status_note="Request recorded. SECURIX has asked your bank to apply this; it is NOT active until the bank confirms.")
    db.add(p)
    db.commit()
    return p


def evidence_snapshot(db: Session, kind: str, ref: str) -> tuple[str, str]:
    """Returns (human description, canonical JSON string) of the evidence at attach time."""
    if kind == "transaction":
        t = db.query(Transaction).filter_by(txn_ref=ref).first()
        r = db.query(RiskAssessment).filter_by(subject_type="transaction", subject_ref=ref).first()
        if not t:
            raise ValueError("transaction not found")
        payload = {"txn_ref": t.txn_ref, "customer_ref": t.customer_ref, "amount": t.amount, "beneficiary": t.beneficiary_account_ref,
                   "ts": t.ts.isoformat(), "score": r.score if r else None, "band": r.band if r else None,
                   "indicators": json.loads(r.indicators) if r else []}
    elif kind == "alert":
        a = db.query(FraudAlert).filter_by(id=ref).first()
        if not a:
            raise ValueError("alert not found")
        payload = {"id": a.id, "kind": a.kind, "severity": a.severity, "title": a.title, "internal": a.internal_detail, "created": a.created_at.isoformat()}
    elif kind == "graph_snapshot":
        from . import mules, service
        snap = service.network_snapshot(db)
        payload = {"focus": ref, "graph": mules.graph_payload(snap, {ref}), "score": snap["scores"].get(ref)}
    elif kind == "verification":
        from .. import models
        v = db.query(models.Verification).filter_by(id=ref).first()
        if not v:
            raise ValueError("verification not found")
        payload = {"id": v.id, "trust_score": v.trust_score, "status": v.status.value, "risk_band": v.risk_band, "forgery": v.forgery_score,
                   "pad": v.pad_score, "synthetic": v.synthetic_identity_score}
    else:
        payload = {"note": ref}
    s = json.dumps(payload, sort_keys=True, default=str)
    return f"{kind}:{ref}", s


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()
