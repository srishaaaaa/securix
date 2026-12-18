"""Orchestration between the pure engines and the database: builds contexts from
stored history, persists assessments, raises customer/analyst alerts. This is
the only place (besides routers) that touches both."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import models
from ..fraud_models import (Beneficiary, Device, FraudAlert, LoginEvent, RiskAssessment, Transaction)
from . import devices as dev_engine
from . import mules as mule_engine
from . import risk_engine as engine

# ------------------------------------------------------------------ network snapshot (cached)
_NET_CACHE: dict = {"key": None, "val": None}


NET_TTL_SECONDS = 20  # scoring tolerates slightly stale network data; keeps per-transaction latency low


def invalidate_network_cache():
    _NET_CACHE.update(key=None, val=None, at=0)


def network_snapshot(db: Session, days: int = 30, include_simulated: bool = True):
    import time
    now = time.monotonic()
    if _NET_CACHE["key"] is not None and _NET_CACHE.get("days") == days and now - _NET_CACHE.get("at", 0) < NET_TTL_SECONDS:
        return _NET_CACHE["val"]
    cnt, mx = db.query(func.count(Transaction.id), func.max(Transaction.ts)).one()
    dcnt = db.query(func.count(Device.id)).scalar()
    key = (cnt, mx, dcnt, days, include_simulated)
    if _NET_CACHE["key"] == key:
        _NET_CACHE["at"] = now
        return _NET_CACHE["val"]
    since = (mx or datetime.utcnow()) - timedelta(days=days)
    qs = db.query(Transaction).filter(Transaction.ts >= since)
    if not include_simulated:
        qs = qs.filter(Transaction.is_simulated == False)  # noqa: E712
    rows = qs.all()
    txns = [{"sender": r.account_ref, "receiver": r.beneficiary_account_ref, "amount": r.amount, "ts": r.ts} for r in rows]
    cust_acc = {r.customer_ref: r.account_ref for r in rows}
    acc_dev: dict[str, set] = defaultdict(set)
    for d in db.query(Device).all():
        acc = cust_acc.get(d.customer_ref)
        if acc:
            acc_dev[acc].add(d.device_hash)
    val = mule_engine.analyse(txns, acc_dev)
    val["cust_acc"] = cust_acc
    _NET_CACHE.update(key=key, val=val, at=now, days=days)
    return val


def mule_score_for(db: Session, account_ref: str) -> float:
    snap = network_snapshot(db)
    return float(snap["scores"].get(account_ref, {}).get("score", 0.0))


# ------------------------------------------------------------------ devices
def upsert_device(db: Session, customer_ref: str, device_hash: str | None, ts: datetime, simulated=False,
                  os_: str = "", model: str = "", label: str = "", trusted: bool | None = None) -> Device | None:
    if not device_hash:
        return None
    d = db.query(Device).filter_by(customer_ref=customer_ref, device_hash=device_hash).first()
    if d:
        d.last_seen = max(ts, d.last_seen or ts)
        if trusted is not None:
            d.trusted = trusted
    else:
        d = Device(customer_ref=customer_ref, device_hash=device_hash, first_seen=ts, last_seen=ts, os=os_, model=model,
                   label=label or (model or "Unrecognised device"), trusted=bool(trusted), is_simulated=simulated)
        db.add(d)
        db.flush()
    return d


def device_customer_count(db: Session, device_hash: str | None) -> int:
    if not device_hash:
        return 1
    return max(1, db.query(func.count(func.distinct(Device.customer_ref))).filter(Device.device_hash == device_hash).scalar() or 1)


# ------------------------------------------------------------------ transactions
def load_txn_context(db: Session, t: engine.TxnInput) -> engine.Context:
    since = t.ts - timedelta(days=90)
    hist = db.query(Transaction.ts, Transaction.amount, Transaction.beneficiary_account_ref).filter(
        Transaction.customer_ref == t.customer_ref, Transaction.ts >= since, Transaction.ts < t.ts,
        Transaction.txn_ref != t.txn_ref).all()
    devs = db.query(Device).filter(Device.customer_ref == t.customer_ref, Device.revoked == False).all()  # noqa: E712
    bens = db.query(Beneficiary).filter(Beneficiary.customer_ref == t.customer_ref).all()
    logins = db.query(LoginEvent).filter(LoginEvent.customer_ref == t.customer_ref, LoginEvent.ts >= t.ts - timedelta(hours=48),
                                         LoginEvent.ts <= t.ts).all()
    fan_in = db.query(func.count(func.distinct(Transaction.account_ref))).filter(
        Transaction.beneficiary_account_ref == t.beneficiary_account_ref, Transaction.ts >= t.ts - timedelta(hours=24),
        Transaction.ts < t.ts, Transaction.txn_ref != t.txn_ref).scalar() or 0
    return engine.Context(
        history=[(h[0], h[1], h[2]) for h in hist],
        known_devices={d.device_hash: d.first_seen for d in devs},
        trusted_devices={d.device_hash for d in devs if d.trusted},
        beneficiary_added_at={b.beneficiary_account_ref: b.added_at for b in bens},
        recent_logins=[{"ts": l.ts, "success": l.success, "event_type": l.event_type, "device_hash": l.device_hash,
                        "lat": l.geo_lat, "lon": l.geo_lon, "risk_score": l.risk_score} for l in logins],
        beneficiary_fan_in_24h=int(fan_in),
        beneficiary_mule_score=mule_score_for(db, t.beneficiary_account_ref),
        device_customer_count=device_customer_count(db, t.device_hash),
    )


def _fmt_acct(a: str) -> str:
    return "account ending " + a[-4:]


def raise_alert(db: Session, *, customer_ref, kind, severity, title, customer_message, internal_detail="", subject_ref=None, simulated=False):
    # one open alert per (customer, kind, subject) - re-assessments don't spam
    existing = db.query(FraudAlert).filter_by(customer_ref=customer_ref, kind=kind, subject_ref=subject_ref).first() if subject_ref else None
    if existing:
        return existing
    a = FraudAlert(customer_ref=customer_ref, kind=kind, severity=severity, title=title, customer_message=customer_message,
                   internal_detail=internal_detail, subject_ref=subject_ref, is_simulated=simulated)
    db.add(a)
    db.flush()
    return a


def assess_transaction(db: Session, t: engine.TxnInput, *, ip: str | None = None, simulated: bool = False,
                       label: str | None = None, store: bool = True) -> dict:
    existing = db.query(RiskAssessment).filter_by(subject_type="transaction", subject_ref=t.txn_ref).first()
    if existing:
        return assessment_to_dict(existing)
    ctx = load_txn_context(db, t)
    res = engine.assess(t, ctx)
    upsert_device(db, t.customer_ref, t.device_hash, t.ts, simulated)
    if store:
        db.add(Transaction(txn_ref=t.txn_ref, customer_ref=t.customer_ref, account_ref=t.account_ref,
                           beneficiary_account_ref=t.beneficiary_account_ref, amount=t.amount, channel=t.channel,
                           device_hash=t.device_hash, ip_address=ip, geo_lat=t.lat, geo_lon=t.lon, ts=t.ts,
                           is_simulated=simulated, label=label))
        ra = RiskAssessment(subject_type="transaction", subject_ref=t.txn_ref, customer_ref=t.customer_ref, score=res["score"],
                            band=res["band"], indicators=json.dumps(res["indicators"]), components=json.dumps(res["components"]),
                            explanation=res["explanation"], recommended_action=res["recommended_action"],
                            model_version=res["model_version"], latency_ms=res["latency_ms"],
                            investigation_status="open" if res["band"] == "high" else "none", is_simulated=simulated)
        db.add(ra)
        db.flush()
        res["assessment_id"] = ra.id
        if res["band"] in ("medium", "high"):
            reasons = "; ".join(i["label"] for i in res["indicators"][:3])
            a = raise_alert(
                db, customer_ref=t.customer_ref, kind="transaction", severity=res["band"], subject_ref=t.txn_ref, simulated=simulated,
                title=f"Payment of ₹{t.amount:,.0f} needs a closer look",
                customer_message=(f"We noticed something unusual about a ₹{t.amount:,.0f} payment to {_fmt_acct(t.beneficiary_account_ref)}: {reasons}. "
                                  "If you did not make this payment, or someone asked you to make it (for example a caller claiming to be from the bank), "
                                  "choose \"This wasn't me\". Banks never ask for your PIN, OTP or to install screen-sharing apps."),
                internal_detail=res["explanation"])
            res["alert_id"] = a.id
    db.commit()
    return res


def assessment_to_dict(r: RiskAssessment) -> dict:
    return {"assessment_id": r.id, "score": r.score, "band": r.band, "recommended_action": r.recommended_action,
            "indicators": json.loads(r.indicators or "[]"), "explanation": r.explanation,
            "components": json.loads(r.components or "{}"), "model_version": r.model_version, "latency_ms": r.latency_ms,
            "policy_note": engine.POLICY_NOTE, "idempotent_replay": True}


# ------------------------------------------------------------------ login / ATO
def assess_login_event(db: Session, e: dev_engine.LoginInput, *, ip=None, city=None, country=None, auth_method=None, simulated=False) -> dict:
    devs = {d.device_hash: {"first_seen": d.first_seen, "trusted": d.trusted, "revoked": d.revoked}
            for d in db.query(Device).filter(Device.customer_ref == e.customer_ref).all()}
    prior = db.query(LoginEvent).filter(LoginEvent.customer_ref == e.customer_ref, LoginEvent.ts >= e.ts - timedelta(days=3),
                                        LoginEvent.ts <= e.ts).all()
    ctx = dev_engine.LoginContext(
        devices=devs,
        recent_events=[{"ts": p.ts, "event_type": p.event_type, "success": p.success, "device_hash": p.device_hash,
                        "lat": p.geo_lat, "lon": p.geo_lon} for p in prior],
        device_customer_count=device_customer_count(db, e.device_hash))
    res = dev_engine.assess_login(e, ctx)
    ev = LoginEvent(customer_ref=e.customer_ref, event_type=e.event_type, success=e.success, device_hash=e.device_hash, ip_address=ip,
                    geo_city=city, geo_country=country, geo_lat=e.lat, geo_lon=e.lon, auth_method=auth_method, risk_score=res["score"],
                    risk_band=res["band"], indicators=json.dumps(res["indicators"]), ts=e.ts, is_simulated=simulated)
    db.add(ev)
    db.flush()
    if e.success and e.device_hash:
        upsert_device(db, e.customer_ref, e.device_hash, e.ts, simulated)
    res["event_id"] = ev.id
    if res["band"] != "low":
        a = raise_alert(
            db, customer_ref=e.customer_ref, kind="account_takeover", severity=res["band"], subject_ref=ev.id, simulated=simulated,
            title="Unusual sign-in to your account" if e.success else "Unusual sign-in attempt",
            customer_message=("We noticed an unusual sign-in: " + "; ".join(i["label"] for i in res["indicators"][:3]) +
                              ". If this wasn't you, tell us now and we will help secure your account. Never share your OTP/MPIN with anyone."),
            internal_detail=res["explanation"])
        res["alert_id"] = a.id
    db.commit()
    return res


# ------------------------------------------------------------------ beneficiary
def assess_beneficiary(db: Session, customer_ref: str, beneficiary_account_ref: str, *, device_hash=None, ts=None, simulated=False, record=True) -> dict:
    ts = ts or datetime.utcnow()
    inds = []
    score = 0.0
    snap = network_snapshot(db)
    m = snap["scores"].get(beneficiary_account_ref)
    if m and m["score"] >= 60:
        inds.append({"code": "mule_pattern", "points": 45, "label": "This account shows patterns linked to money-mule activity", "evidence": f"score {m['score']:.0f}/100"})
    elif m and m["score"] >= 35:
        inds.append({"code": "mule_pattern_weak", "points": 20, "label": "This account shows some unusual receiving patterns", "evidence": f"score {m['score']:.0f}/100"})
    senders = db.query(func.count(func.distinct(Transaction.account_ref))).filter(
        Transaction.beneficiary_account_ref == beneficiary_account_ref, Transaction.ts >= ts - timedelta(days=7)).scalar() or 0
    if senders >= 5:
        inds.append({"code": "many_payers", "points": 15, "label": "Many different people recently paid this account", "evidence": f"{senders} payers in 7 days"})
    confirmed = db.query(func.count(RiskAssessment.id)).join(
        Transaction, Transaction.txn_ref == RiskAssessment.subject_ref).filter(
        Transaction.beneficiary_account_ref == beneficiary_account_ref, RiskAssessment.investigation_status == "confirmed_fraud").scalar() or 0
    if confirmed:
        inds.append({"code": "prior_confirmed_fraud", "points": 50, "label": "Money sent to this account was previously confirmed as fraud", "evidence": f"{confirmed} case(s)"})
    d = db.query(Device).filter_by(customer_ref=customer_ref, device_hash=device_hash).first() if device_hash else None
    if device_hash and (d is None or (ts - d.first_seen) < timedelta(hours=24) and not d.trusted):
        inds.append({"code": "added_from_new_device", "points": 15, "label": "Added from a new device", "evidence": ""})
    recent_reset = db.query(LoginEvent).filter(LoginEvent.customer_ref == customer_ref, LoginEvent.ts >= ts - timedelta(hours=48),
                                               LoginEvent.event_type.in_(["password_reset", "sim_change", "mobile_change"])).count()
    if recent_reset:
        inds.append({"code": "added_after_credential_change", "points": 20, "label": "Added shortly after a password/SIM change", "evidence": ""})
    score = min(100.0, float(sum(i["points"] for i in inds)))
    band = "high" if score >= 60 else "medium" if score >= 30 else "low"
    if record:
        if not db.query(Beneficiary).filter_by(customer_ref=customer_ref, beneficiary_account_ref=beneficiary_account_ref).first():
            db.add(Beneficiary(customer_ref=customer_ref, beneficiary_account_ref=beneficiary_account_ref, added_at=ts,
                               added_from_device=device_hash, is_simulated=simulated))
        if band != "low":
            raise_alert(db, customer_ref=customer_ref, kind="beneficiary", severity=band, subject_ref=f"ben:{beneficiary_account_ref}", simulated=simulated,
                        title=f"Check the new payee ending {beneficiary_account_ref[-4:]}",
                        customer_message="Be careful with this new payee: " + "; ".join(i["label"] for i in inds[:3]) +
                                         ". Only pay people you know and trust; confirm the account details by calling them on a number you already have.",
                        internal_detail=json.dumps(inds))
        db.commit()
    action = {"low": "allow", "medium": "show_warning_and_confirm", "high": "show_warning_and_step_up"}[band]
    return {"beneficiary_account_ref": beneficiary_account_ref, "score": score, "band": band, "indicators": inds,
            "recommended_action": action, "policy_note": engine.POLICY_NOTE}


# ------------------------------------------------------------------ unified risk
def unified_customer_risk(db: Session, customer_ref: str) -> dict:
    """Combines transaction, login/ATO, device, beneficiary/network and identity
    components. Heuristic combiner (documented): overall = 0.7*max + 0.3*mean of the
    other non-zero components - so one strong signal matters, but corroboration raises it."""
    now = db.query(func.max(Transaction.ts)).scalar() or datetime.utcnow()
    since = max(now, datetime.utcnow()) - timedelta(days=3650)
    ra = db.query(RiskAssessment).filter(RiskAssessment.customer_ref == customer_ref, RiskAssessment.subject_type == "transaction") \
        .order_by(RiskAssessment.created_at.desc()).limit(20).all()
    txn_comp = max([r.score for r in ra[:10]], default=0.0)
    lg = db.query(LoginEvent).filter(LoginEvent.customer_ref == customer_ref).order_by(LoginEvent.ts.desc()).limit(20).all()
    login_comp = max([l.risk_score or 0 for l in lg[:10]], default=0.0)
    devs = db.query(Device).filter(Device.customer_ref == customer_ref, Device.revoked == False).all()  # noqa: E712
    unknown_recent = [d for d in devs if not d.trusted]
    dev_comp = min(100.0, 18.0 * len(unknown_recent) + (25.0 if any(device_customer_count(db, d.device_hash) >= 3 for d in devs) else 0.0))
    acct = db.query(Transaction.account_ref).filter(Transaction.customer_ref == customer_ref).first()
    net_comp = mule_score_for(db, acct[0]) if acct else 0.0
    user = db.query(models.User).filter(models.User.customer_ref == customer_ref).first()
    ident_comp = 0.0
    if user:
        v = db.query(models.Verification).filter(models.Verification.user_id == user.id).order_by(models.Verification.created_at.desc()).first()
        if v and v.trust_score is not None and v.status is not None:
            ident_comp = max(0.0, 100.0 - (v.trust_score or 0)) if (v.trust_score or 0) > 0 else 0.0
    comps = {"transaction": txn_comp, "login_ato": login_comp, "device": dev_comp, "network": net_comp, "identity": ident_comp}
    vals = sorted(comps.values(), reverse=True)
    others = [v for v in vals[1:] if v > 0]
    overall = 0.7 * vals[0] + 0.3 * (sum(others) / len(others) if others else 0.0)
    band = "high" if overall >= 60 else "medium" if overall >= 30 else "low"
    drivers = [k for k, v in sorted(comps.items(), key=lambda kv: -kv[1]) if v >= 30]
    return {"customer_ref": customer_ref, "score": round(overall, 1), "band": band, "components": {k: round(v, 1) for k, v in comps.items()},
            "drivers": drivers,
            "explanation": (f"{band.capitalize()} overall risk ({overall:.0f}/100)" + (f"; driven by {', '.join(drivers)}." if drivers else ".")),
            "note": "Heuristic combination of component scores; not a fraud probability. Recommendations require human/bank-policy confirmation."}
