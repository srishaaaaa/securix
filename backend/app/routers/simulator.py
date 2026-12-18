"""Clearly-labelled simulation environment (synthetic data). Disabled in production."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import auth as auth_utils, models
from ..core import audit, config
from ..database import get_db
from ..fraud_models import FraudAlert, ProtectionRequest, Transaction, Device
from ..modules import seed as seed_mod

router = APIRouter(prefix="/api/simulation", tags=["simulation (synthetic data)"])


def _enabled():
    if not config.ENABLE_SIMULATOR:
        raise HTTPException(404, "Simulator is disabled in this environment.")


class SeedIn(BaseModel):
    customers: int = Field(60, ge=10, le=200)
    days: int = Field(45, ge=14, le=90)
    seed: int = 11
    reset: bool = True


@router.get("/status")
def status(admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    return {"enabled": config.ENABLE_SIMULATOR, "simulated_transactions": db.query(func.count(Transaction.id)).filter(Transaction.is_simulated == True).scalar(),  # noqa: E712
            "real_transactions": db.query(func.count(Transaction.id)).filter(Transaction.is_simulated == False).scalar()}  # noqa: E712


@router.post("/seed")
def seed(body: SeedIn, admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    _enabled()
    if body.reset:
        seed_mod.reset_simulated(db)
    out = seed_mod.seed(db, body.customers, body.days, body.seed)
    audit.log(db, "simulation:seed", str(out), user_id=admin.id)
    return out


@router.delete("/data")
def wipe(admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    _enabled()
    out = seed_mod.reset_simulated(db)
    audit.log(db, "simulation:reset", str(out), user_id=admin.id)
    return out


class LinkIn(BaseModel):
    email: str
    customer_ref: str | None = None


@router.post("/link-user")
def link_user(body: LinkIn, admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    """Links a registered SECURIX login to a synthetic bank customer so the Security Centre has data to show.
    If customer_ref is omitted, picks the simulated customer with the most alerts."""
    _enabled()
    u = db.query(models.User).filter_by(email=body.email).first()
    if not u:
        raise HTTPException(404, "User not found.")
    ref = body.customer_ref
    if not ref:
        row = db.query(FraudAlert.customer_ref, func.count(FraudAlert.id)).filter(FraudAlert.is_simulated == True).group_by(FraudAlert.customer_ref) \
            .order_by(func.count(FraudAlert.id).desc()).first()  # noqa: E712
        if not row:
            raise HTTPException(409, "Seed the simulation first.")
        ref = row[0]
    if not db.query(Transaction).filter_by(customer_ref=ref, is_simulated=True).first():
        raise HTTPException(404, "No simulated customer with that reference.")
    u.customer_ref = ref
    audit.log(db, "simulation:link_user", f"{u.email} -> {ref}", user_id=admin.id)
    return {"email": u.email, "customer_ref": ref}


class ConfirmIn(BaseModel):
    outcome: str = Field("bank_confirmed", pattern="^(bank_confirmed|bank_declined)$")


@router.post("/bank-confirm/{reference}")
def bank_confirm(reference: str, body: ConfirmIn, admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    """SIMULATED bank acknowledging a protection request (production uses /bank/v1/.../confirmation)."""
    _enabled()
    from datetime import datetime
    p = db.query(ProtectionRequest).filter_by(reference=reference).first()
    if not p:
        raise HTTPException(404, "Request not found.")
    p.status, p.bank_reference, p.updated_at = body.outcome, "SIM-" + reference, datetime.utcnow()
    p.status_note = "[SIMULATION] " + ("Simulated bank confirmed this protection." if body.outcome == "bank_confirmed" else "Simulated bank declined this request.")
    p.is_simulated = True
    audit.log(db, "simulation:bank_confirm", f"{reference} {body.outcome}", user_id=admin.id)
    return {"reference": reference, "status": p.status}
