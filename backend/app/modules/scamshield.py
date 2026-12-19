"""ScamShield: social-engineering protection for payments, evaluated BEFORE money moves.

It only sees what SECURIX already holds plus what the customer voluntarily tells it
(three yes/no questions, a pasted message). It does not and cannot monitor calls, SMS
or chats. Every output is a recommendation:

    allow  -> carry on          warn -> explain and ask the customer to confirm
    hold   -> temporary hold for bank review (never a silent or permanent block)

A hold needs corroboration (engine high risk, a flagged recipient, or something the
customer told us); a statistical oddity alone only ever warns.
Scores are transparent additive heuristics, not fraud probabilities.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from statistics import median

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..fraud_models import Device, LoginEvent, RiskAssessment, ScamCheck, Transaction
from . import risk_engine as engine
from . import service

# code -> (points, plain-language label, pattern)
MESSAGE_RULES = [
    ("credential_request", 45, "Asks for an OTP, PIN, password or CVV", r"\b(otp|one[- ]time password|upi pin|mpin|atm pin|pin number|cvv|password)\b"),
    ("remote_access", 40, "Asks you to install or share your screen", r"\b(any ?desk|team ?viewer|quick ?support|screen[- ]?shar\w*|remote (access|app)|install (this|the) app|\.apk)\b"),
    ("threat", 30, "Threatens arrest, blocking or a penalty", r"\b(arrest\w*|police case|legal action|fir\b|warrant|blocked|suspend\w*|deactivat\w*|frozen|penalty|digital arrest)\b"),
    ("impersonation", 25, "Claims to be a bank, police or government body", r"\b(rbi|reserve bank|cbi|police|customs|income tax|narcotics|bank (officer|manager|executive)|customer care|kyc team|courier)\b"),
    ("urgency", 20, "Pushes you to act immediately", r"\b(urgent\w*|immediately|right now|within \d+ ?(min\w*|hour\w*)|today only|last chance|hurry|asap|expires?)\b"),
    ("payment_request", 15, "Asks you to send money", r"(\b(send|transfer|pay|deposit)\b.{0,40}(₹|rs\.?|inr|rupees|amount|money|fee|\d{3,}))|(\b(processing|registration|release|verification) fee\b)|safe account"),
    ("reward_lure", 20, "Promises a prize, refund, job or easy returns", r"\b(lottery|prize|you (have )?won|cashback|refund|reward|guaranteed returns?|double your|work from home|part[- ]time job)\b"),
    ("secrecy", 25, "Tells you to keep it secret or stay on the line", r"\b(do ?n[o']t tell|keep (this )?(secret|confidential)|do not disconnect|stay on the (call|line))\b"),
    ("link", 15, "Contains a link", r"(https?://|www\.|bit\.ly|tinyurl)"),
    ("kyc_lure", 20, "Uses a KYC or account-update pretext", r"\b(update|verify|complete) (your )?(kyc|pan|aadhaar|account)\b"),
]
DECLARED = {
    "asked_by_stranger": (25, "Someone you don't personally know, or a caller claiming to be an official, asked you to pay"),
    "feeling_rushed": (15, "You are being rushed or pressured"),
    "on_call": (15, "Someone is on a call with you while you pay"),
}
SAFETY_TIPS = [
    "Stop and verify: call the person or company on a number you already have, not one they just gave you.",
    "Banks, police and government bodies never ask you to move money to a \"safe account\".",
    "Never share an OTP, PIN, password or CVV - not even with someone claiming to be your bank.",
    "Do not install screen-sharing apps because a caller asks you to.",
    "Urgency is a warning sign. A genuine request can wait ten minutes.",
]
_ORDER = {"low": 0, "medium": 1, "high": 2}


def level_for(score: float) -> str:
    return "critical" if score >= 80 else "high" if score >= 60 else "medium" if score >= 30 else "low"


def strictest(engine_band: str, action: str) -> str:
    """Combine the transaction engine's band with ScamShield's recommendation."""
    scam_band = {"allow": "low", "warn": "medium", "hold": "high"}[action]
    return max(engine_band, scam_band, key=_ORDER.get)


def analyse_message(text: str) -> dict:
    t = (text or "").lower()
    flags = [{"code": code, "points": pts, "label": label} for code, pts, label, rx in MESSAGE_RULES if re.search(rx, t)]
    score = min(100, sum(f["points"] for f in flags))
    level = level_for(score)
    summary = ("This message shows signs of a scam. Do not reply, click links or send money." if level in ("high", "critical")
               else "Some warning signs. Verify the sender independently before doing anything." if level == "medium"
               else "No common scam wording found. That does not prove the message is genuine - verify anyway.")
    return {"score": score, "level": level, "flags": flags, "summary": summary, "tips": SAFETY_TIPS,
            "privacy_note": "The message was analysed and not stored."}


def recipient_flags(db: Session, payee_account_no: str) -> dict:
    """What the bank already knows about the receiving account."""
    snap = service.network_snapshot(db)
    mule = float(snap["scores"].get(payee_account_no, {}).get("score", 0.0))
    checks = db.query(ScamCheck).filter(ScamCheck.payee_account_no == payee_account_no).all()
    reporters = {c.customer_ref for c in checks if c.customer_action == "reported"}
    confirmed = sum(1 for c in checks if c.review_status == "confirmed_scam")
    confirmed += db.query(func.count(RiskAssessment.id)).join(Transaction, Transaction.txn_ref == RiskAssessment.subject_ref).filter(
        Transaction.beneficiary_account_ref == payee_account_no, RiskAssessment.investigation_status == "confirmed_fraud").scalar() or 0
    return {"mule_score": mule, "reporters": len(reporters), "confirmed": confirmed,
            "flagged": bool(confirmed or len(reporters) >= 2 or mule >= 60)}


def preview_engine(db: Session, t: engine.TxnInput) -> dict:
    """Run the transaction risk engine without storing anything."""
    return engine.assess(t, service.load_txn_context(db, t))


def evaluate(db: Session, t: engine.TxnInput, engine_result: dict, *, declared: dict | None = None,
             message: str | None = None, remark: str = "") -> dict:
    inds: list[dict] = []

    def add(code, points, label, evidence=""):
        inds.append({"code": code, "points": points, "label": label, "evidence": evidence, "category": "scamshield"})

    hist = db.query(Transaction.ts, Transaction.amount, Transaction.beneficiary_account_ref).filter(
        Transaction.customer_ref == t.customer_ref, Transaction.ts >= t.ts - timedelta(days=90), Transaction.ts <= t.ts,
        Transaction.txn_ref != t.txn_ref).all()
    to_payee = [h for h in hist if h[2] == t.beneficiary_account_ref]
    usual = median([h[1] for h in hist]) if hist else None
    first_time = not to_payee
    if first_time:
        add("first_time_recipient", 15, "You have never paid this recipient before")
    if t.amount >= 10000 and (usual is None or t.amount > 3 * usual):
        add("unusual_amount", 20, "Much larger than your usual payments",
            f"usual is about ₹{usual:,.0f}" if usual else "no payment history yet")
    if t.amount >= 50000 and first_time:
        add("large_to_new", 10, "A large sum to someone new")
    day = [h for h in hist if h[0] >= t.ts - timedelta(hours=24)]
    paid_before = {h[2] for h in hist if h[0] < t.ts - timedelta(hours=24)}
    new_today = {h[2] for h in day} - paid_before
    if len(new_today) >= 3:
        add("many_new_recipients", 12, "Several new recipients in one day", f"{len(new_today)} in 24 h")
    recent_same = [h for h in to_payee if h[0] >= t.ts - timedelta(hours=24)]
    if len(recent_same) >= 2 and min(h[0] for h in to_payee) >= t.ts - timedelta(hours=48):
        add("repeated_to_new", 15, "Repeated transfers to a new recipient", f"{len(recent_same) + 1} in 24 h")

    r = recipient_flags(db, t.beneficiary_account_ref)
    if r["confirmed"]:
        add("recipient_confirmed", 50, "This recipient was previously confirmed as fraud by the bank")
    if r["mule_score"] >= 60:
        add("recipient_network", 40, "The recipient's account is linked to a suspicious money-mule pattern", f"network score {r['mule_score']:.0f}/100")
    elif r["mule_score"] >= 35:
        add("recipient_network_weak", 15, "The recipient's account shows some unusual receiving patterns")
    if r["reporters"]:
        add("recipient_reported", 40 if r["reporters"] >= 2 else 25, "Other customers reported this recipient", f"{r['reporters']} report(s)")

    changed = db.query(func.count(LoginEvent.id)).filter(
        LoginEvent.customer_ref == t.customer_ref, LoginEvent.ts >= t.ts - timedelta(hours=48),
        LoginEvent.event_type.in_(["password_reset", "sim_change", "mobile_change"])).scalar()
    if changed:
        add("account_changed", 15, "Your password, SIM or mobile number changed recently")
    if t.device_hash:
        d = db.query(Device).filter_by(customer_ref=t.customer_ref, device_hash=t.device_hash).first()
        if d is None or (not d.trusted and t.ts - d.first_seen < timedelta(hours=24)):
            add("new_device", 10, "Payment is being made from a new device")

    declared_hit = False
    for key, (pts, label) in DECLARED.items():
        if (declared or {}).get(key):
            declared_hit = True
            add("declared_" + key, pts, label)
    if remark and re.search(r"urgent|officer|police|refund|lottery|otp|kyc|penalty|customs|immediately", remark, re.I):
        add("pressure_in_remark", 10, "The payment remark mentions urgency or an official request")
    msg = analyse_message(message) if message else None
    if msg and msg["flags"]:
        add("message_indicators", min(40, msg["score"]), "The message you shared has scam warning signs",
            ", ".join(f["label"] for f in msg["flags"][:3]))

    scam_points = min(100.0, float(sum(i["points"] for i in inds)))
    base = float(engine_result.get("score", 0.0))
    # the two views reinforce each other only when ScamShield has real evidence of its own (not just "new payee")
    boost = 0.2 * min(scam_points, base) if scam_points >= 30 else 0.0
    score = round(min(100.0, max(scam_points, base) + boost), 1)
    level = level_for(score)
    corroborated = (engine_result.get("band") == "high" or r["flagged"] or declared_hit or bool(msg and msg["score"] >= 30))
    action = "hold" if level in ("high", "critical") and corroborated else "allow" if level == "low" else "warn"
    inds.sort(key=lambda i: -i["points"])
    reasons = "; ".join(i["label"] for i in inds[:3]) or "nothing unusual found"
    summary = {"allow": "No scam warning signs found.",
               "warn": f"Check before you pay: {reasons}. Verify the recipient independently.",
               "hold": f"This looks like it could be a scam: {reasons}. The payment should wait for bank review."}[action]
    return {"score": score, "level": level, "action": action, "indicators": inds, "summary": summary,
            "review_points": ["Is the recipient's name and account number exactly what you expected?",
                              "Did you verify them on a number you already had?",
                              "Would you still pay if nobody was rushing you?"],
            "tips": SAFETY_TIPS if action != "allow" else SAFETY_TIPS[:2],
            "policy_note": "SECURIX recommends; the bank's policy and staff make the final decision."}


def record(db: Session, customer_ref: str, result: dict, *, source: str, payment_ref: str | None = None,
           payee_account_no: str | None = None, payee_name: str = "", amount: float | None = None,
           case_ref: str | None = None, simulated: bool = False) -> ScamCheck:
    c = ScamCheck(customer_ref=customer_ref, source=source, payment_ref=payment_ref, payee_account_no=payee_account_no,
                  payee_name=payee_name, amount=amount, score=result["score"], level=result["level"], action=result["action"],
                  indicators=json.dumps(result["indicators"]), case_ref=case_ref, is_simulated=simulated)
    db.add(c)
    db.flush()
    return c


def customer_acted(db: Session, payment_ref: str, action: str):
    for c in db.query(ScamCheck).filter(ScamCheck.payment_ref == payment_ref).all():
        c.customer_action = action


def check_dict(c: ScamCheck, *, staff: bool = False) -> dict:
    d = {"id": c.id, "source": c.source, "payment_ref": c.payment_ref, "payee_name": c.payee_name,
         "payee_account": "XXXXXX" + c.payee_account_no[-4:] if c.payee_account_no else None, "amount": c.amount,
         "level": c.level, "score": c.score, "action": c.action, "indicators": json.loads(c.indicators or "[]"),
         "customer_action": c.customer_action, "review_status": c.review_status, "case_ref": c.case_ref,
         "report_ref": c.report_ref, "created_at": c.created_at}
    if staff:
        d.update({"customer_ref": c.customer_ref, "payee_account_full": c.payee_account_no, "review_note": c.review_note,
                  "reviewed_at": c.reviewed_at, "simulated": c.is_simulated})
    return d


def now_ts() -> datetime:
    return datetime.utcnow()
