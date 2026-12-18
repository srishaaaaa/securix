"""Audit & compliance views + staff management (admin)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from .. import auth as auth_utils, models
from ..core import audit
from ..core.rbac import require_permission
from ..database import get_db
from ..fraud_models import FraudCase, CaseStatus
from .auth import validate_password_strength

router = APIRouter(prefix="/api/compliance", tags=["compliance"])
admin_router = APIRouter(prefix="/api/admin/staff", tags=["staff"])


@router.get("/audit")
def audit_log(action: Optional[str] = None, prefix: Optional[str] = None, user_id: Optional[str] = None, page: int = Query(1, ge=1), page_size: int = Query(50, le=200),
              user=Depends(require_permission("audit:read")), db: Session = Depends(get_db)):
    qs = db.query(models.AuditLog)
    if action:
        qs = qs.filter(models.AuditLog.action == action)
    if prefix:
        qs = qs.filter(models.AuditLog.action.like(prefix + "%"))
    if user_id:
        qs = qs.filter(models.AuditLog.user_id == user_id)
    total = qs.count()
    rows = qs.order_by(models.AuditLog.created_at.desc(), models.AuditLog.seq.desc()).offset((page - 1) * page_size).limit(page_size).all()
    names = {u.id: f"{u.full_name} ({u.role.value})" for u in db.query(models.User).filter(models.User.id.in_([r.user_id for r in rows if r.user_id])).all()} if rows else {}
    return {"total": total, "items": [{"seq": r.seq, "at": r.created_at, "actor": names.get(r.user_id, r.user_id or "system"), "action": r.action,
                                      "detail": r.detail, "verification_id": r.verification_id, "entry_hash": (r.entry_hash or "")[:16]} for r in rows]}


@router.get("/audit/verify")
def verify(user=Depends(require_permission("audit:read")), db: Session = Depends(get_db)):
    res = audit.verify_chain(db)
    audit.log(db, "access:audit_chain_verified", f"valid={res['valid']}", user_id=user.id)
    return res


@router.get("/decisions")
def decisions(user=Depends(require_permission("audit:read")), db: Session = Depends(get_db)):
    rows = db.query(FraudCase).filter(FraudCase.decision.isnot(None)).order_by(FraudCase.closed_at.desc()).limit(200).all()
    names = {u.id: u.full_name for u in db.query(models.User).filter(models.User.id.in_([r.decision_by_id for r in rows if r.decision_by_id])).all()} if rows else {}
    return [{"case_ref": c.case_ref, "customer_ref": c.customer_ref, "decision": c.decision, "rationale": c.decision_rationale,
             "decided_by": names.get(c.decision_by_id), "closed_at": c.closed_at} for c in rows]


class StaffIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=100)
    role: str = Field(pattern="^(investigator|reviewer|compliance|admin)$")
    password: str = Field(min_length=10, max_length=72)


@admin_router.post("")
def create_staff(body: StaffIn, admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    validate_password_strength(body.password, body.email)
    if db.query(models.User).filter_by(email=body.email).first():
        raise HTTPException(400, "Email already exists.")
    u = models.User(full_name=body.full_name, email=body.email, mobile="0000000000", password_hash=auth_utils.hash_password(body.password), role=models.UserRole(body.role))
    db.add(u); db.commit()
    audit.log(db, "admin:staff_created", f"{body.email} role={body.role}", user_id=admin.id)
    return {"id": u.id, "email": u.email, "role": u.role.value}


@admin_router.get("")
def list_staff(admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    return [{"id": u.id, "name": u.full_name, "email": u.email, "role": u.role.value, "locked": bool(u.locked_until)}
            for u in db.query(models.User).filter(models.User.role != models.UserRole.customer).all()]


class RoleIn(BaseModel):
    role: str = Field(pattern="^(customer|investigator|reviewer|compliance|admin)$")


@admin_router.patch("/{user_id}/role")
def set_role(user_id: str, body: RoleIn, admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    u = db.query(models.User).filter_by(id=user_id).first()
    if not u:
        raise HTTPException(404, "User not found.")
    if u.id == admin.id:
        raise HTTPException(409, "You cannot change your own role.")
    old = u.role.value
    u.role = models.UserRole(body.role)
    audit.log(db, "admin:role_changed", f"{u.email}: {old} -> {body.role}", user_id=admin.id)
    return {"id": u.id, "role": u.role.value}
