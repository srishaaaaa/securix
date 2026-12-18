"""Staff-facing Fraud Intelligence API (overview, transaction monitoring, mule network, KYC investigation)."""
import json
import os
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import models
from ..core import audit, crypto
from ..core.rbac import has_permission, require_permission
from ..database import get_db
from ..fraud_models import FraudAlert, FraudCase, CaseStatus, LoginEvent, RiskAssessment, Transaction, Device
from ..modules import mules, service

router = APIRouter(prefix="/api/fraud-intel", tags=["fraud-intel"])


@router.get("/overview")
def overview(days: int = Query(30, ge=1, le=365), user=Depends(require_permission("overview:read")), db: Session = Depends(get_db)):
    latest = db.query(func.max(Transaction.ts)).scalar() or datetime.utcnow()
    since = latest - timedelta(days=days)
    total = db.query(func.count(Transaction.id)).filter(Transaction.ts >= since).scalar() or 0
    ras = db.query(RiskAssessment).filter(RiskAssessment.subject_type == "transaction", RiskAssessment.created_at >= since - timedelta(days=3650)).all()
    bands = {"low": 0, "medium": 0, "high": 0}
    for r in ras:
        bands[r.band] = bands.get(r.band, 0) + 1
    # trend by transaction day (join on txn ts)
    rows = db.query(func.date(Transaction.ts), RiskAssessment.band, func.count(RiskAssessment.id)).join(
        RiskAssessment, RiskAssessment.subject_ref == Transaction.txn_ref).filter(Transaction.ts >= since).group_by(func.date(Transaction.ts), RiskAssessment.band).all()
    trend: dict = {}
    for d, band, n in rows:
        t = trend.setdefault(str(d), {"date": str(d), "low": 0, "medium": 0, "high": 0}); t[band] = n
    high_accounts = db.query(RiskAssessment.customer_ref, func.count(RiskAssessment.id), func.max(RiskAssessment.score)).filter(
        RiskAssessment.band == "high", RiskAssessment.subject_type == "transaction").group_by(RiskAssessment.customer_ref).order_by(func.count(RiskAssessment.id).desc()).limit(10).all()
    cases = dict(db.query(FraudCase.status, func.count(FraudCase.id)).group_by(FraudCase.status).all())
    cases = {k.value: v for k, v in cases.items()}
    sim = db.query(func.count(Transaction.id)).filter(Transaction.is_simulated == True).scalar() or 0  # noqa: E712
    lat = [r.latency_ms for r in ras[-500:]]
    return {
        "window_days": days, "as_of": latest,
        "data_source": "simulated" if sim and sim == (db.query(func.count(Transaction.id)).scalar() or 0) else "mixed" if sim else "live",
        "kpis": {"transactions_monitored": total, "suspicious_transactions": bands["medium"] + bands["high"], "high_risk_transactions": bands["high"],
                 "high_risk_accounts": len(high_accounts), "open_alerts": db.query(FraudAlert).filter(FraudAlert.status == "open").count(),
                 "pending_investigations": sum(v for k, v in cases.items() if k in ("open", "investigating", "escalated")),
                 "confirmed_fraud_cases": cases.get("closed_confirmed_fraud", 0), "false_positive_cases": cases.get("closed_false_positive", 0),
                 "avg_scoring_latency_ms": round(sum(lat) / len(lat), 1) if lat else None},
        "risk_distribution": [{"band": k, "count": v} for k, v in bands.items()],
        "trend": sorted(trend.values(), key=lambda x: x["date"]),
        "top_high_risk_accounts": [{"customer_ref": c, "high_risk_txns": n, "max_score": s} for c, n, s in high_accounts],
        "cases_by_status": cases,
    }


@router.get("/transactions")
def transactions(band: Optional[str] = None, q: Optional[str] = None, status: Optional[str] = None, min_amount: Optional[float] = None,
                 date_from: Optional[datetime] = None, date_to: Optional[datetime] = None,
                 sort: str = "ts", order: str = "desc", page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                 suspicious_only: bool = False, user=Depends(require_permission("txn:read")), db: Session = Depends(get_db)):
    qs = db.query(Transaction, RiskAssessment).join(RiskAssessment, RiskAssessment.subject_ref == Transaction.txn_ref)
    if band:
        qs = qs.filter(RiskAssessment.band == band)
    if suspicious_only:
        qs = qs.filter(RiskAssessment.band != "low")
    if status:
        qs = qs.filter(RiskAssessment.investigation_status == status)
    if min_amount is not None:
        qs = qs.filter(Transaction.amount >= min_amount)
    if date_from:
        qs = qs.filter(Transaction.ts >= date_from)
    if date_to:
        qs = qs.filter(Transaction.ts <= date_to)
    if q:
        like = f"%{q}%"
        qs = qs.filter(Transaction.txn_ref.ilike(like) | Transaction.customer_ref.ilike(like) | Transaction.beneficiary_account_ref.ilike(like))
    cols = {"ts": Transaction.ts, "amount": Transaction.amount, "score": RiskAssessment.score}
    col = cols.get(sort, Transaction.ts)
    qs = qs.order_by(col.desc() if order == "desc" else col.asc())
    total = qs.count()
    rows = qs.offset((page - 1) * page_size).limit(page_size).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"txn_ref": t.txn_ref, "customer_ref": t.customer_ref, "amount": t.amount, "beneficiary": t.beneficiary_account_ref, "channel": t.channel,
         "ts": t.ts, "score": r.score, "band": r.band, "recommended_action": r.recommended_action, "status": r.investigation_status,
         "indicators": [i["label"] for i in json.loads(r.indicators)[:3]], "explanation": r.explanation, "simulated": t.is_simulated,
         "assessment_id": r.id} for t, r in rows]}


@router.get("/transactions/{txn_ref}")
def transaction_detail(txn_ref: str, user=Depends(require_permission("txn:read")), db: Session = Depends(get_db)):
    t = db.query(Transaction).filter_by(txn_ref=txn_ref).first()
    r = db.query(RiskAssessment).filter_by(subject_type="transaction", subject_ref=txn_ref).first()
    if not t or not r:
        raise HTTPException(404, "Transaction not found.")
    audit.log(db, "access:transaction_detail", f"txn={txn_ref}", user_id=user.id)
    return {"txn_ref": t.txn_ref, "customer_ref": t.customer_ref, "account_ref": t.account_ref, "beneficiary": t.beneficiary_account_ref, "amount": t.amount,
            "channel": t.channel, "ts": t.ts, "device_hash_tail": (t.device_hash or "")[-6:], "score": r.score, "band": r.band,
            "indicators": json.loads(r.indicators), "components": json.loads(r.components), "explanation": r.explanation,
            "recommended_action": r.recommended_action, "model_version": r.model_version, "latency_ms": r.latency_ms,
            "status": r.investigation_status, "simulated": t.is_simulated}


@router.get("/alerts")
def alerts(status: Optional[str] = None, kind: Optional[str] = None, severity: Optional[str] = None, limit: int = Query(100, le=300),
           user=Depends(require_permission("alert:read")), db: Session = Depends(get_db)):
    qs = db.query(FraudAlert)
    for col, v in ((FraudAlert.status, status), (FraudAlert.kind, kind), (FraudAlert.severity, severity)):
        if v:
            qs = qs.filter(col == v)
    return [{"id": a.id, "customer_ref": a.customer_ref, "kind": a.kind, "severity": a.severity, "title": a.title, "detail": a.internal_detail,
             "status": a.status, "customer_response": a.customer_response, "case_id": a.case_id, "created_at": a.created_at, "simulated": a.is_simulated}
            for a in qs.order_by(FraudAlert.created_at.desc()).limit(limit).all()]


@router.get("/customers/{customer_ref}/risk")
def customer_risk(customer_ref: str, user=Depends(require_permission("overview:read")), db: Session = Depends(get_db)):
    audit.log(db, "access:customer_risk", f"customer={customer_ref}", user_id=user.id)
    r = service.unified_customer_risk(db, customer_ref)
    r["recent_logins"] = [{"ts": l.ts, "type": l.event_type, "success": l.success, "band": l.risk_band, "score": l.risk_score} for l in
                          db.query(LoginEvent).filter_by(customer_ref=customer_ref).order_by(LoginEvent.ts.desc()).limit(10).all()]
    r["devices"] = [{"hash_tail": d.device_hash[-6:], "trusted": d.trusted, "revoked": d.revoked, "first_seen": d.first_seen, "customers_on_device": service.device_customer_count(db, d.device_hash)}
                    for d in db.query(Device).filter_by(customer_ref=customer_ref).all()]
    return r


# ----------------------------------------------------------------- mule network
@router.get("/mules/clusters")
def mule_clusters(min_score: float = 35, user=Depends(require_permission("network:read")), db: Session = Depends(get_db)):
    snap = service.network_snapshot(db)
    accounts = sorted(({"account": a, **s} for a, s in snap["scores"].items() if s["score"] >= min_score), key=lambda x: -x["score"])[:100]
    return {"clusters": snap["clusters"], "accounts": accounts,
            "caveat": "Scores are investigation leads based on transaction patterns. High fan-in/fan-out also occurs for merchants, landlords and charities; never treat as proof."}


@router.get("/mules/graph")
def mule_graph(account: Optional[str] = None, cluster: Optional[str] = None, min_score: float = 0, user=Depends(require_permission("network:read")), db: Session = Depends(get_db)):
    snap = service.network_snapshot(db)
    focus = None
    if account:
        focus = {account}
    elif cluster:
        cl = next((c for c in snap["clusters"] if c["id"] == cluster), None)
        if not cl:
            raise HTTPException(404, "Cluster not found.")
        focus = set(cl["suspicious_accounts"])
    else:
        focus = {a for a, s in snap["scores"].items() if s["score"] >= max(35, min_score)}
    g = mules.graph_payload(snap, focus)
    audit.log(db, "access:mule_graph", f"account={account} cluster={cluster}", user_id=user.id)
    return {**g, "details": {n["id"]: snap["scores"].get(n["id"]) for n in g["nodes"] if snap["scores"].get(n["id"], {}).get("score", 0) >= 20}}


# ----------------------------------------------------------------- KYC investigation
def _kyc_row(v: models.Verification, u: models.User, mask: bool) -> dict:
    doc = v.ocr_doc_number
    return {"id": v.id, "customer_name": u.full_name, "email": crypto.mask_id(u.email.split("@")[0], 2) + "@" + u.email.split("@")[-1] if mask else u.email,
            "document_type": v.document_type, "document_number": crypto.mask_id(doc) if mask else doc,
            "ocr_confidence": v.ocr_confidence, "format_valid": v.document_format_valid, "authenticity_score": v.document_authenticity_score,
            "forgery_score": v.forgery_score, "forgery_indicators": [x for x in (v.forgery_indicators or "").split(",") if x],
            "face_match_score": v.face_match_score, "liveness_score": v.liveness_score, "challenge_passed": v.challenge_passed,
            "pad_score": v.pad_score, "pad_indicators": [x for x in (v.pad_indicators or "").split(",") if x],
            "synthetic_identity_score": v.synthetic_identity_score, "synthetic_indicators": [x for x in (v.synthetic_identity_indicators or "").split(",") if x],
            "duplicate_identity": v.duplicate_identity_flag, "fraud_network": v.fraud_network_flag, "aadhaar_qr_present": v.aadhaar_qr_present,
            "aadhaar_qr_signature_valid": v.aadhaar_qr_signature_valid, "aadhaar_qr_using_test_cert": v.aadhaar_qr_using_test_cert,
            "trust_score": v.trust_score, "risk_band": v.risk_band, "status": v.status.value, "step_up": v.step_up_action,
            "trust_breakdown": json.loads(v.trust_breakdown or "[]"), "created_at": v.created_at, "has_document": bool(v.document_path), "has_selfie": bool(v.selfie_path)}


@router.get("/kyc")
def kyc_list(status: Optional[str] = None, band: Optional[str] = None, q: Optional[str] = None, user=Depends(require_permission("kyc:read_masked")), db: Session = Depends(get_db)):
    qs = db.query(models.Verification, models.User).join(models.User, models.User.id == models.Verification.user_id)
    if status:
        qs = qs.filter(models.Verification.status == status)
    if band:
        qs = qs.filter(models.Verification.risk_band == band)
    if q:
        qs = qs.filter(models.User.full_name.ilike(f"%{q}%") | models.User.email.ilike(f"%{q}%"))
    return [_kyc_row(v, u, True) for v, u in qs.order_by(models.Verification.created_at.desc()).limit(100).all()]


@router.get("/kyc/{verification_id}")
def kyc_detail(verification_id: str, unmask: bool = False, reason: str = Query("", max_length=200),
               user=Depends(require_permission("kyc:read_masked")), db: Session = Depends(get_db)):
    row = db.query(models.Verification, models.User).join(models.User, models.User.id == models.Verification.user_id).filter(models.Verification.id == verification_id).first()
    if not row:
        raise HTTPException(404, "Verification not found.")
    v, u = row
    if unmask:
        if not has_permission(user.role.value, "pii:unmask"):
            raise HTTPException(403, "Missing permission: pii:unmask")
        if len(reason.strip()) < 10:
            raise HTTPException(422, "A reason (10+ characters) is required to view unmasked identity data.")
        audit.log(db, "access:pii_unmasked", f"verification={v.id} reason={reason.strip()}", user_id=user.id, verification_id=v.id)
    else:
        audit.log(db, "access:kyc_detail", f"verification={v.id}", user_id=user.id, verification_id=v.id)
    d = _kyc_row(v, u, not unmask)
    d["fraud_notes"] = v.fraud_notes
    return d


@router.get("/kyc/{verification_id}/image/{kind}")
def kyc_image(verification_id: str, kind: str, user=Depends(require_permission("kyc:read")), db: Session = Depends(get_db)):
    v = db.query(models.Verification).filter_by(id=verification_id).first()
    path = {"document": v.document_path, "selfie": v.selfie_path}.get(kind) if v else None
    if not v or not path or not os.path.exists(path):
        raise HTTPException(404, "Image not available.")
    audit.log(db, "access:kyc_image", f"verification={v.id} kind={kind}", user_id=user.id, verification_id=v.id)
    return Response(crypto.read_secure_file(path), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
