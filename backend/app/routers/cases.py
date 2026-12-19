"""Fraud case management (investigators / reviewers). Append-only timeline; every
write is also written to the tamper-evident audit log."""
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import models
from ..core import audit
from ..core.rbac import has_permission, require_permission
from ..database import get_db
from ..fraud_models import CaseEvent, CaseStatus, FraudAlert, FraudCase, FraudReport, RiskAssessment, Transaction
from ..modules import reports

router = APIRouter(prefix="/api/cases", tags=["cases"])


def _case_dict(c: FraudCase, db: Session, events=False):
    users = {u.id: u for u in db.query(models.User).filter(models.User.id.in_([x for x in (c.assigned_to_id, c.created_by_id, c.decision_by_id) if x])).all()} if (c.assigned_to_id or c.created_by_id or c.decision_by_id) else {}
    nm = lambda i: users[i].full_name if i in users else None
    d = {"id": c.id, "case_ref": c.case_ref, "title": c.title, "customer_ref": c.customer_ref, "priority": c.priority, "status": c.status.value,
         "assigned_to": {"id": c.assigned_to_id, "name": nm(c.assigned_to_id)} if c.assigned_to_id else None, "created_by": nm(c.created_by_id),
         "decision": c.decision, "decision_by": nm(c.decision_by_id), "decision_rationale": c.decision_rationale,
         "source_alert_id": c.source_alert_id, "source_report_id": c.source_report_id,
         "created_at": c.created_at, "updated_at": c.updated_at, "closed_at": c.closed_at}
    if events:
        evs = db.query(CaseEvent).filter_by(case_id=c.id).order_by(CaseEvent.created_at).all()
        names = {u.id: u.full_name for u in db.query(models.User).filter(models.User.id.in_([e.actor_id for e in evs if e.actor_id])).all()} if evs else {}
        d["timeline"] = [{"id": e.id, "type": e.event_type, "detail": e.detail, "actor": names.get(e.actor_id, "system"), "at": e.created_at,
                          "evidence": {"kind": e.evidence_kind, "ref": e.evidence_ref, "sha256": e.evidence_sha256} if e.evidence_kind else None} for e in evs]
    return d


def _touch(c: FraudCase):
    c.updated_at = datetime.utcnow()


def _get(db, case_id) -> FraudCase:
    c = db.query(FraudCase).filter((FraudCase.id == case_id) | (FraudCase.case_ref == case_id)).first()
    if not c:
        raise HTTPException(404, "Case not found.")
    return c


class CaseIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    customer_ref: Optional[str] = Field(default=None, max_length=64)
    priority: Literal["low", "medium", "high", "urgent"] = "medium"
    source_alert_id: Optional[str] = None
    source_report_id: Optional[str] = None


@router.post("")
def create(body: CaseIn, user=Depends(require_permission("case:write")), db: Session = Depends(get_db)):
    cust = body.customer_ref
    if body.source_alert_id:
        a = db.query(FraudAlert).filter_by(id=body.source_alert_id).first()
        if not a:
            raise HTTPException(404, "Source alert not found.")
        cust = cust or a.customer_ref
    c = reports.create_case(db, title=body.title, customer_ref=cust, priority=body.priority, source_alert_id=body.source_alert_id,
                            source_report_id=body.source_report_id, created_by_id=user.id, actor_label=user.full_name)
    if body.source_alert_id:
        a.case_id = c.id
    audit.log(db, "case:create", f"case={c.case_ref}", user_id=user.id, commit=False)
    db.commit()
    return _case_dict(c, db, True)


@router.get("")
def list_cases(status: Optional[str] = None, assigned_to: Optional[str] = None, q: Optional[str] = None, mine: bool = False,
               user=Depends(require_permission("case:read")), db: Session = Depends(get_db)):
    qs = db.query(FraudCase)
    if status:
        qs = qs.filter(FraudCase.status == status)
    if assigned_to:
        qs = qs.filter(FraudCase.assigned_to_id == assigned_to)
    if mine:
        qs = qs.filter(FraudCase.assigned_to_id == user.id)
    if q:
        like = f"%{q}%"
        qs = qs.filter(FraudCase.title.ilike(like) | FraudCase.case_ref.ilike(like) | FraudCase.customer_ref.ilike(like))
    return [_case_dict(c, db) for c in qs.order_by(FraudCase.updated_at.desc()).limit(200).all()]


@router.get("/assignees")
def assignees(user=Depends(require_permission("case:read")), db: Session = Depends(get_db)):
    roles = [models.UserRole.investigator, models.UserRole.reviewer, models.UserRole.admin]
    return [{"id": u.id, "name": u.full_name, "role": u.role.value} for u in db.query(models.User).filter(models.User.role.in_(roles)).all()]


@router.get("/{case_id}")
def detail(case_id: str, user=Depends(require_permission("case:read")), db: Session = Depends(get_db)):
    c = _get(db, case_id)
    d = _case_dict(c, db, True)
    if c.source_alert_id:
        a = db.query(FraudAlert).filter_by(id=c.source_alert_id).first()
        if a:
            d["source_alert"] = {"title": a.title, "kind": a.kind, "severity": a.severity, "internal_detail": a.internal_detail, "subject_ref": a.subject_ref}
    if c.source_report_id:
        r = db.query(FraudReport).filter_by(id=c.source_report_id).first()
        if r:
            d["source_report"] = {"reference": r.reference, "category": r.category, "urgency": r.urgency, "description": r.description, "amount": r.amount}
    return d


class AssignIn(BaseModel):
    assignee_id: str


@router.post("/{case_id}/assign")
def assign(case_id: str, body: AssignIn, user=Depends(require_permission("case:write")), db: Session = Depends(get_db)):
    c = _get(db, case_id)
    a = db.query(models.User).filter_by(id=body.assignee_id).first()
    if not a or not has_permission(a.role.value, "case:write"):
        raise HTTPException(422, "Assignee must be a staff member who can work cases.")
    c.assigned_to_id = a.id
    if c.status == CaseStatus.open:
        c.status = CaseStatus.investigating
    _touch(c)
    db.add(CaseEvent(case_id=c.id, actor_id=user.id, event_type="assign", detail=f"Assigned to {a.full_name}"))
    audit.log(db, "case:assign", f"case={c.case_ref} to={a.id}", user_id=user.id, commit=False)
    db.commit()
    return _case_dict(c, db, True)


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.post("/{case_id}/notes")
def add_note(case_id: str, body: NoteIn, user=Depends(require_permission("case:write")), db: Session = Depends(get_db)):
    c = _get(db, case_id)
    _closed_guard(c)
    db.add(CaseEvent(case_id=c.id, actor_id=user.id, event_type="note", detail=body.text))
    _touch(c)
    audit.log(db, "case:note", f"case={c.case_ref}", user_id=user.id, commit=False)
    db.commit()
    return _case_dict(c, db, True)


class EvidenceIn(BaseModel):
    kind: Literal["transaction", "alert", "verification", "graph_snapshot", "file_note"]
    ref: str = Field(min_length=1, max_length=2000)
    description: str = Field(default="", max_length=1000)


@router.post("/{case_id}/evidence")
def add_evidence(case_id: str, body: EvidenceIn, user=Depends(require_permission("case:write")), db: Session = Depends(get_db)):
    c = _get(db, case_id)
    _closed_guard(c)
    try:
        label, snap = reports.evidence_snapshot(db, body.kind, body.ref)
    except ValueError as e:
        raise HTTPException(404, str(e))
    digest = reports.sha256(snap)
    db.add(CaseEvent(case_id=c.id, actor_id=user.id, event_type="evidence", detail=body.description or label, evidence_kind=body.kind,
                     evidence_ref=body.ref[:200], evidence_sha256=digest))
    _touch(c)
    audit.log(db, "case:evidence", f"case={c.case_ref} {label} sha256={digest[:16]}", user_id=user.id, commit=False)
    db.commit()
    return _case_dict(c, db, True)


class StatusIn(BaseModel):
    status: Literal["open", "investigating", "escalated"]
    note: str = Field(default="", max_length=1000)


@router.post("/{case_id}/status")
def set_status(case_id: str, body: StatusIn, user=Depends(require_permission("case:write")), db: Session = Depends(get_db)):
    c = _get(db, case_id)
    _closed_guard(c)
    c.status = CaseStatus(body.status)
    if body.status == "escalated":
        c.priority = "urgent" if c.priority != "urgent" else c.priority
    _touch(c)
    db.add(CaseEvent(case_id=c.id, actor_id=user.id, event_type="escalate" if body.status == "escalated" else "status",
                     detail=f"Status -> {body.status}. {body.note}".strip()))
    audit.log(db, "case:status", f"case={c.case_ref} status={body.status}", user_id=user.id, commit=False)
    db.commit()
    return _case_dict(c, db, True)


class DecisionIn(BaseModel):
    decision: Literal["confirmed_fraud", "false_positive", "inconclusive"]
    rationale: str = Field(min_length=10, max_length=2000)


@router.post("/{case_id}/decision")
def decide(case_id: str, body: DecisionIn, user=Depends(require_permission("case:decide")), db: Session = Depends(get_db)):
    c = _get(db, case_id)
    apply_decision(db, c, user, body.decision, body.rationale)
    db.commit()
    return _case_dict(c, db, True)


def apply_decision(db: Session, c: FraudCase, user: models.User, decision: str, rationale: str):
    """Four-eyes: the person who opened the case may not also close it (admins excepted). Caller commits."""
    _closed_guard(c)
    body = DecisionIn(decision=decision, rationale=rationale)
    if c.created_by_id == user.id and user.role != models.UserRole.admin:
        raise HTTPException(403, "Four-eyes rule: a different reviewer must decide a case you opened.")
    c.decision, c.decision_by_id, c.decision_rationale = body.decision, user.id, body.rationale
    c.status = {"confirmed_fraud": CaseStatus.closed_confirmed_fraud, "false_positive": CaseStatus.closed_false_positive,
                "inconclusive": CaseStatus.closed_inconclusive}[body.decision]
    c.closed_at = datetime.utcnow(); _touch(c)
    # feed the outcome back: labels for future calibration + beneficiary risk
    refs = {e.evidence_ref for e in db.query(CaseEvent).filter_by(case_id=c.id, evidence_kind="transaction").all()}
    if c.source_alert_id:
        a = db.query(FraudAlert).filter_by(id=c.source_alert_id).first()
        if a:
            a.status = "closed"
            if a.kind == "transaction" and a.subject_ref:
                refs.add(a.subject_ref)
    status = {"confirmed_fraud": "confirmed_fraud", "false_positive": "false_positive", "inconclusive": "none"}[body.decision]
    for ref in refs:
        ra = db.query(RiskAssessment).filter_by(subject_type="transaction", subject_ref=ref).first()
        if ra:
            ra.investigation_status = status
        t = db.query(Transaction).filter_by(txn_ref=ref).first()
        if t and body.decision != "inconclusive":
            t.label = "fraud" if body.decision == "confirmed_fraud" else "legit"
    from ..modules import bank as bank_service   # applies the decision to a held demo-bank payment, if any
    for ref in refs:
        bank_service.on_case_decision(db, ref, body.decision)
    db.add(CaseEvent(case_id=c.id, actor_id=user.id, event_type="decision", detail=f"{body.decision}: {body.rationale}"))
    audit.log(db, "case:decision", f"case={c.case_ref} decision={body.decision}", user_id=user.id, commit=False)


def _closed_guard(c: FraudCase):
    if c.status.value.startswith("closed"):
        raise HTTPException(409, "Case is closed. Open a new case to continue.")
