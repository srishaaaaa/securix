"""SIMULATION ENVIRONMENT - synthetic data only, flagged is_simulated=True, kept apart
from production integration (/bank/v1). Enabled only when SECURIX_ENABLE_SIMULATOR=1
(default in development, OFF in production)."""
import json
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np
from sqlalchemy.orm import Session

from .. import models
from ..fraud_models import (ScamCheck, Beneficiary, Device, FraudAlert, FraudReport, LoginEvent, ProtectionRequest, RiskAssessment, Transaction)
from . import devices as dev_engine, risk_engine as engine, synthetic


def reset_simulated(db: Session) -> dict:
    out = {}
    for model in (ScamCheck, RiskAssessment, FraudAlert, FraudReport, ProtectionRequest, LoginEvent, Transaction, Beneficiary, Device):
        out[model.__tablename__] = db.query(model).filter(model.is_simulated == True).delete(synchronize_session=False)  # noqa: E712
    db.commit()
    from . import service
    service._NET_CACHE.update(key=None, val=None)
    return out


def seed(db: Session, customers: int = 60, days: int = 45, seed_: int = 11) -> dict:
    events = synthetic.generate_events(seed=seed_, n_customers=customers, days=days)
    end = max(e["ts"] for e in events)
    shift = datetime.utcnow() - end - timedelta(hours=1)
    for e in events:
        e["ts"] = e["ts"] + shift
        if "first_seen" in e:
            e["first_seen"] = e["first_seen"] + shift

    dev_state = defaultdict(dict); dev_cust = defaultdict(set); hist = defaultdict(list); seen_ben = set()
    for e in events:
        k, cr = e["kind"], e["customer_ref"]
        if k == "device":
            if e["device_hash"] in dev_state[cr]:
                continue  # already registered by an earlier login event
            db.add(Device(customer_ref=cr, device_hash=e["device_hash"], first_seen=e["first_seen"], last_seen=e["ts"], trusted=bool(e.get("trusted")),
                          label="Registered device" if e.get("trusted") else "Unrecognised device", os="Android", is_simulated=True))
            dev_state[cr][e["device_hash"]] = {"first_seen": e["first_seen"], "trusted": bool(e.get("trusted")), "revoked": False}; dev_cust[e["device_hash"]].add(cr)
        elif k == "beneficiary":
            if (cr, e["beneficiary_account_ref"]) in seen_ben:
                continue  # the same payee can be "added" twice by the generator; keep the earliest
            seen_ben.add((cr, e["beneficiary_account_ref"]))
            db.add(Beneficiary(customer_ref=cr, beneficiary_account_ref=e["beneficiary_account_ref"], added_at=e["ts"], is_simulated=True))
        elif k == "login":
            ctx = dev_engine.LoginContext(devices=dict(dev_state[cr]), recent_events=[x for x in hist[cr] if e["ts"] - x["ts"] <= timedelta(days=3)],
                                          device_customer_count=max(1, len(dev_cust[e["device_hash"]] | {cr})))
            res = dev_engine.assess_login(dev_engine.LoginInput(cr, e["ts"], e["event_type"], e["success"], e["device_hash"], e.get("lat"), e.get("lon")), ctx)
            db.add(LoginEvent(customer_ref=cr, event_type=e["event_type"], success=e["success"], device_hash=e["device_hash"], geo_city=e.get("geo_city"),
                              geo_lat=e.get("lat"), geo_lon=e.get("lon"), risk_score=res["score"], risk_band=res["band"], indicators=json.dumps(res["indicators"]),
                              ts=e["ts"], is_simulated=True))
            hist[cr].append({"ts": e["ts"], "event_type": e["event_type"], "success": e["success"], "device_hash": e["device_hash"], "lat": e.get("lat"), "lon": e.get("lon")})
            if e["device_hash"] not in dev_state[cr] and e["success"]:
                dev_state[cr][e["device_hash"]] = {"first_seen": e["ts"], "trusted": False, "revoked": False}
                dev_cust[e["device_hash"]].add(cr)
                db.add(Device(customer_ref=cr, device_hash=e["device_hash"], first_seen=e["ts"], last_seen=e["ts"], trusted=False, label="Unrecognised device", os="Android", is_simulated=True))
    db.flush()

    rows = list(synthetic.replay(events))
    model = engine.get_model()
    ml = model.score_batch(np.array([engine.features(t, c) for t, c, _, _ in rows]))
    alerts = []
    for (t, c, label, scen), m in zip(rows, ml):
        res = engine.assess(t, c, ml_score=float(m))
        db.add(Transaction(txn_ref=t.txn_ref, customer_ref=t.customer_ref, account_ref=t.account_ref, beneficiary_account_ref=t.beneficiary_account_ref,
                           amount=t.amount, channel=t.channel, device_hash=t.device_hash, geo_lat=t.lat, geo_lon=t.lon, ts=t.ts, label=label if label in ("fraud", "legit") else None,
                           is_simulated=True))
        db.add(RiskAssessment(subject_type="transaction", subject_ref=t.txn_ref, customer_ref=t.customer_ref, score=res["score"], band=res["band"],
                              indicators=json.dumps(res["indicators"]), components=json.dumps(res["components"]), explanation=res["explanation"],
                              recommended_action=res["recommended_action"], model_version=res["model_version"], latency_ms=res["latency_ms"],
                              investigation_status="open" if res["band"] == "high" else "none", created_at=t.ts, is_simulated=True))
        if res["band"] != "low":
            alerts.append((res["score"], t, res))
    alerts.sort(key=lambda x: -x[0])
    for score, t, res in alerts[:120]:
        reasons = "; ".join(i["label"] for i in res["indicators"][:3])
        db.add(FraudAlert(customer_ref=t.customer_ref, kind="transaction", severity=res["band"], subject_ref=t.txn_ref, is_simulated=True, created_at=t.ts,
                          title=f"Payment of ₹{t.amount:,.0f} needs a closer look", internal_detail=res["explanation"],
                          customer_message=(f"We noticed something unusual about a ₹{t.amount:,.0f} payment to account ending {t.beneficiary_account_ref[-4:]}: {reasons}. "
                                            "If you did not make this payment, or someone asked you to make it, choose \"This wasn't me\". "
                                            "Banks never ask for your PIN, OTP or to install screen-sharing apps.")))
    db.commit()
    from . import service
    service._NET_CACHE.update(key=None, val=None)
    return {"customers": customers, "days": days, "transactions": len(rows), "alerts": min(len(alerts), 120),
            "fraud_labelled": sum(1 for r in rows if r[2] == "fraud"), "note": "SYNTHETIC DATA - flagged is_simulated"}
