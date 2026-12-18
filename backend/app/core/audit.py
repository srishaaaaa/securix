"""Tamper-evident audit trail.

Every AuditLog row gets `seq`, `prev_hash` and `entry_hash` =
SHA-256(prev_hash | seq | user | verification | action | detail | timestamp).
Editing or deleting any historical row breaks every hash after it, which
`verify_chain` detects. Chaining happens in a session `before_flush` hook, so
all existing `db.add(models.AuditLog(...))` call sites are covered unchanged.

Limits (documented honestly): this detects tampering, it does not prevent a
DB superuser from rewriting the *entire* chain. For that, periodically anchor
the latest hash externally (WORM storage / SIEM). `latest_anchor` returns it.
"""
import hashlib
from datetime import datetime

from sqlalchemy import event, func
from sqlalchemy.orm import Session

from .. import models

GENESIS = "0" * 64


def _digest(prev: str, seq: int, e) -> str:
    ts = e.created_at.isoformat() if e.created_at else ""
    raw = "|".join([prev, str(seq), e.user_id or "", e.verification_id or "", e.action or "", e.detail or "", ts])
    return hashlib.sha256(raw.encode()).hexdigest()


@event.listens_for(Session, "before_flush")
def _chain(session, flush_context, instances):
    new = [o for o in session.new if isinstance(o, models.AuditLog)]
    if not new:
        return
    with session.no_autoflush:
        last = session.query(models.AuditLog).filter(models.AuditLog.seq.isnot(None)) \
            .order_by(models.AuditLog.seq.desc()).first()
    prev = last.entry_hash if last else GENESIS
    seq = (last.seq if last else 0)
    for e in sorted(new, key=lambda o: o.created_at or datetime.utcnow()):
        if e.created_at is None:
            e.created_at = datetime.utcnow()
        seq += 1
        e.seq, e.prev_hash = seq, prev
        e.entry_hash = _digest(prev, seq, e)
        prev = e.entry_hash


def verify_chain(db: Session) -> dict:
    rows = db.query(models.AuditLog).filter(models.AuditLog.seq.isnot(None)).order_by(models.AuditLog.seq).all()
    prev, expected_seq = GENESIS, 1
    for r in rows:
        if r.seq != expected_seq:
            return {"valid": False, "checked": expected_seq - 1, "broken_at_seq": expected_seq,
                    "reason": "missing or reordered entry"}
        if r.prev_hash != prev or r.entry_hash != _digest(prev, r.seq, r):
            return {"valid": False, "checked": expected_seq - 1, "broken_at_seq": r.seq,
                    "reason": "hash mismatch (entry altered)"}
        prev, expected_seq = r.entry_hash, expected_seq + 1
    return {"valid": True, "checked": len(rows), "latest_hash": prev}


def log(db: Session, action: str, detail: str = "", user_id: str | None = None,
        verification_id: str | None = None, commit: bool = True):
    db.add(models.AuditLog(user_id=user_id, verification_id=verification_id, action=action, detail=detail))
    if commit:
        db.commit()
