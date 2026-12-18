"""Bank <-> SECURIX integration contract (/bank/v1). Every endpoint is HMAC-signed,
rate-limited, idempotent (POST) and audit-logged. See docs/INTEGRATION.md."""
import json
import re
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from ..core import audit
from ..database import get_db
from ..fraud_models import (Device, FraudAlert, FraudCase, FraudReport, LoginEvent, ProtectionRequest)
from ..integration.gateway_auth import gateway_auth, idempotent
from ..modules import devices as dev_engine, reports, service
from ..modules.risk_engine import TxnInput

router = APIRouter(prefix="/bank/v1", tags=["bank-gateway"])
REF = r"^[A-Za-z0-9_\-:.]{1,64}$"


def _utc_naive(ts: Optional[datetime]) -> datetime:
    if ts is None:
        return datetime.utcnow()
    return ts.astimezone(timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts


class TxnIn(BaseModel):
    txn_ref: str = Field(pattern=REF)
    customer_ref: str = Field(pattern=REF)
    account_ref: str = Field(pattern=REF)
    beneficiary_account_ref: str = Field(pattern=REF)
    amount: float = Field(gt=0, le=1e9)
    channel: Literal["upi", "imps", "neft", "rtgs"] = "upi"
    device_hash: Optional[str] = Field(default=None, pattern=REF)
    ip_address: Optional[str] = Field(default=None, max_length=45)
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)
    timestamp: Optional[datetime] = None


class LoginIn(BaseModel):
    customer_ref: str = Field(pattern=REF)
    event_type: Literal["login", "password_reset", "sim_change", "mobile_change", "remote_access_flag"] = "login"
    success: bool = True
    device_hash: Optional[str] = Field(default=None, pattern=REF)
    ip_address: Optional[str] = Field(default=None, max_length=45)
    ip_is_proxy: bool = False
    auth_method: Optional[Literal["mpin", "password", "biometric", "otp"]] = None
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)
    geo_city: Optional[str] = Field(default=None, max_length=64)
    timestamp: Optional[datetime] = None


class DeviceIn(BaseModel):
    customer_ref: str = Field(pattern=REF)
    device_hash: str = Field(pattern=REF)
    os: str = Field(default="", max_length=40)
    model: str = Field(default="", max_length=60)
    bank_bound: bool = False   # True if the bank's own device-binding has verified this device


class BenIn(BaseModel):
    customer_ref: str = Field(pattern=REF)
    beneficiary_account_ref: str = Field(pattern=REF)
    device_hash: Optional[str] = Field(default=None, pattern=REF)
    timestamp: Optional[datetime] = None


class ComplaintIn(BaseModel):
    customer_ref: str = Field(pattern=REF)
    category: Optional[str] = Field(default=None, max_length=40)
    description: str = Field(min_length=5, max_length=4000)
    amount: Optional[float] = Field(default=None, ge=0, le=1e9)
    txn_ref: Optional[str] = Field(default=None, pattern=REF)


class ConfirmIn(BaseModel):
    status: Literal["bank_confirmed", "bank_declined"]
    bank_reference: Optional[str] = Field(default=None, max_length=64)
    note: str = Field(default="", max_length=500)


def _audit(db, auth, endpoint, detail=""):
    audit.log(db, f"gateway:{endpoint}", f"key={auth['key_id']} {detail}")


@router.post("/transactions/assess")
def assess_txn(p: TxnIn, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    def run():
        t = TxnInput(p.txn_ref, p.customer_ref, p.account_ref, p.beneficiary_account_ref, p.amount, _utc_naive(p.timestamp),
                     p.device_hash, p.channel, p.lat, p.lon)
        res = service.assess_transaction(db, t, ip=p.ip_address)
        _audit(db, auth, "transactions/assess", f"txn={p.txn_ref} band={res['band']}")
        return res
    return idempotent(db, auth, "transactions/assess", run)


@router.post("/logins/assess")
def assess_login(p: LoginIn, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    def run():
        e = dev_engine.LoginInput(p.customer_ref, _utc_naive(p.timestamp), p.event_type, p.success, p.device_hash, p.lat, p.lon, p.ip_is_proxy, p.auth_method)
        res = service.assess_login_event(db, e, ip=p.ip_address, city=p.geo_city, auth_method=p.auth_method)
        _audit(db, auth, "logins/assess", f"customer={p.customer_ref} band={res['band']}")
        return res
    return idempotent(db, auth, "logins/assess", run)


@router.post("/devices/assess")
def assess_device(p: DeviceIn, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    def run():
        now = datetime.utcnow()
        existing = db.query(Device).filter_by(customer_ref=p.customer_ref, device_hash=p.device_hash).first()
        is_new = existing is None
        d = service.upsert_device(db, p.customer_ref, p.device_hash, now, os_=p.os, model=p.model,
                                  trusted=True if (p.bank_bound and is_new) else None)
        db.commit()
        shared = service.device_customer_count(db, p.device_hash)
        pts = (18 if (is_new and not p.bank_bound) else 0) + (25 if shared >= 3 else 0) + (20 if (existing and existing.revoked) else 0)
        band = "high" if pts >= 60 else "medium" if pts >= 30 else "low"
        _audit(db, auth, "devices/assess", f"customer={p.customer_ref} new={is_new}")
        return {"device_hash": p.device_hash, "new_device": is_new, "trusted": bool(d.trusted), "customers_on_device": shared, "score": pts, "band": band,
                "recommended_action": "allow" if band == "low" else "step_up_authentication",
                "note": "Device signals are one input to risk, never proof of fraud."}
    return idempotent(db, auth, "devices/assess", run)


@router.post("/beneficiaries/assess")
def assess_ben(p: BenIn, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    def run():
        res = service.assess_beneficiary(db, p.customer_ref, p.beneficiary_account_ref, device_hash=p.device_hash, ts=_utc_naive(p.timestamp))
        _audit(db, auth, "beneficiaries/assess", f"customer={p.customer_ref} band={res['band']}")
        return res
    return idempotent(db, auth, "beneficiaries/assess", run)


@router.post("/complaints")
def submit_complaint(p: ComplaintIn, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    def run():
        r = reports.create_report(db, customer_ref=p.customer_ref, category=p.category, description=p.description, amount=p.amount, txn_ref=p.txn_ref)
        _audit(db, auth, "complaints", f"ref={r.reference}")
        return {"reference": r.reference, "status": r.status, "category": r.category, "urgency": r.urgency}
    return idempotent(db, auth, "complaints", run)


@router.get("/security-events")
def security_events(customer_ref: str = Query(pattern=REF), limit: int = Query(50, le=200), auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    alerts = db.query(FraudAlert).filter_by(customer_ref=customer_ref).order_by(FraudAlert.created_at.desc()).limit(limit).all()
    logins = db.query(LoginEvent).filter_by(customer_ref=customer_ref).order_by(LoginEvent.ts.desc()).limit(limit).all()
    return {"customer_ref": customer_ref,
            "alerts": [{"id": a.id, "kind": a.kind, "severity": a.severity, "title": a.title, "status": a.status, "created_at": a.created_at} for a in alerts],
            "login_events": [{"id": l.id, "event_type": l.event_type, "success": l.success, "risk_band": l.risk_band, "ts": l.ts} for l in logins]}


@router.get("/cases/{case_ref}")
def case_status(case_ref: str, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    c = db.query(FraudCase).filter_by(case_ref=case_ref).first()
    if not c:
        raise HTTPException(404, "Case not found.")
    return {"case_ref": c.case_ref, "status": c.status.value, "priority": c.priority, "decision": c.decision, "updated_at": c.updated_at}


@router.get("/protection-requests/pending")
def pending_protection(auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    """Pull model: the bank polls for customer requests it must action through its own systems."""
    rows = db.query(ProtectionRequest).filter(ProtectionRequest.status == "submitted").order_by(ProtectionRequest.created_at).limit(100).all()
    for r in rows:
        r.status, r.updated_at = "sent_to_bank", datetime.utcnow()
    audit.log(db, "gateway:protection-requests/pending", f"released={len(rows)}")
    return {"requests": [{"reference": r.reference, "customer_ref": r.customer_ref, "kind": r.kind, "reason": r.reason, "created_at": r.created_at} for r in rows]}


@router.post("/protection-requests/{reference}/confirmation")
def confirm_protection(reference: str, p: ConfirmIn, auth=Depends(gateway_auth), db: Session = Depends(get_db)):
    def run():
        r = db.query(ProtectionRequest).filter_by(reference=reference).first()
        if not r:
            raise HTTPException(404, "Request not found.")
        r.status, r.bank_reference, r.updated_at = p.status, p.bank_reference, datetime.utcnow()
        r.status_note = ("Your bank confirmed this protection is now in place." if p.status == "bank_confirmed"
                         else "Your bank could not apply this request. " + (p.note or "Please contact your bank."))
        _audit(db, auth, "protection-requests/confirmation", f"ref={reference} {p.status}")
        return {"reference": reference, "status": r.status}
    return idempotent(db, auth, f"protection-requests/{reference}/confirmation", run)
