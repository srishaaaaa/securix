"""Transaction risk engine (Phase 2) - pure functions, no DB access.

Hybrid design (as required by the brief):
  1. Explainable rule layer      - each rule has a code, category, points and evidence.
  2. ML anomaly layer            - IsolationForest trained on *legitimate* behaviour only
                                   (unsupervised; no fraud labels needed in production).
  3. Behaviour profiling         - per-customer median/p95 amounts, active hours, history size.
  4. Network context             - beneficiary fan-in / mule score supplied by modules.mules.
  5. Device & login context      - supplied by modules.devices.

Guard rails (deliberately conservative):
  * A single category of evidence can never produce a HIGH band (cap at medium) -
    "do not block on one weak signal".
  * Cold-start customers (little history) get weaker amount rules, not stronger.
  * Output is a *risk score*, NOT a calibrated fraud probability. Weights and
    thresholds are provisional until calibrated on the bank's labelled data;
    `modules/evaluation.py` measures precision/recall/FPR/latency on synthetic data.
  * The engine only RECOMMENDS an action; the bank's approved policy decides.
"""
from __future__ import annotations

import math
import os
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from ..services.geo import haversine_km

MODEL_VERSION = "rules-v1+iforest-v1"
THRESH_MEDIUM = float(os.getenv("SECURIX_RISK_MEDIUM", "30"))
THRESH_HIGH = float(os.getenv("SECURIX_RISK_HIGH", "60"))
RULE_WEIGHT, ML_WEIGHT = 0.8, 0.2
POLICY_NOTE = "Recommendation only - the bank's approved transaction policy makes the final decision."


@dataclass
class TxnInput:
    txn_ref: str
    customer_ref: str
    account_ref: str
    beneficiary_account_ref: str
    amount: float
    ts: datetime
    device_hash: str | None = None
    channel: str = "upi"
    lat: float | None = None
    lon: float | None = None


@dataclass
class Context:
    history: list = field(default_factory=list)            # [(ts, amount, beneficiary_ref)] prior txns, any order
    known_devices: dict = field(default_factory=dict)      # device_hash -> first_seen (non-revoked)
    trusted_devices: set = field(default_factory=set)
    beneficiary_added_at: dict = field(default_factory=dict)  # beneficiary_ref -> datetime
    recent_logins: list = field(default_factory=list)      # dicts: ts, success, event_type, device_hash, lat, lon, risk_score
    beneficiary_fan_in_24h: int = 0                        # distinct senders paying this beneficiary (network)
    beneficiary_mule_score: float = 0.0                    # 0-100 from mule analysis
    device_customer_count: int = 1                         # distinct customers seen on this device


@dataclass
class Indicator:
    code: str
    category: str
    points: float
    label: str
    evidence: str = ""

    def to_dict(self):
        return {"code": self.code, "category": self.category, "points": round(self.points, 1),
                "label": self.label, "evidence": self.evidence}


# --------------------------------------------------------------------------- profile
def profile(history: list) -> dict:
    amts = [h[1] for h in history]
    n = len(amts)
    if n == 0:
        return {"n": 0, "median": 0.0, "p95": 0.0, "max": 0.0, "night_share": 0.0}
    srt = sorted(amts)
    p95 = srt[min(n - 1, int(0.95 * n))]
    night = sum(1 for h in history if h[0].hour < 6) / n
    return {"n": n, "median": float(statistics.median(amts)), "p95": float(p95), "max": float(srt[-1]), "night_share": night}


def _inr(x: float) -> str:
    return f"₹{x:,.0f}"


# --------------------------------------------------------------------------- features / ML
FEATURES = ["log_amount", "ratio", "hour_sin", "hour_cos", "n_15m", "n_24h", "log_ben_age_h",
            "new_ben", "new_device", "fan_in", "dev_customers", "ato_signal"]


def features(t: TxnInput, c: Context) -> list[float]:
    p = profile(c.history)
    med = max(p["median"], 500.0) if p["n"] >= 5 else 2000.0
    n15 = sum(1 for h in c.history if timedelta(0) <= t.ts - h[0] <= timedelta(minutes=15))
    n24 = sum(1 for h in c.history if timedelta(0) <= t.ts - h[0] <= timedelta(hours=24))
    ben_added = c.beneficiary_added_at.get(t.beneficiary_account_ref)
    ben_age_h = max(0.0, (t.ts - ben_added).total_seconds() / 3600) if ben_added else 0.0
    seen_ben = any(h[2] == t.beneficiary_account_ref for h in c.history)
    new_dev = 1.0 if device_is_new(t, c) else 0.0
    ato = 1.0 if _recent_ato(t, c) else 0.0
    hr = t.ts.hour + t.ts.minute / 60
    return [math.log1p(t.amount), min(t.amount / med, 50.0), math.sin(2 * math.pi * hr / 24), math.cos(2 * math.pi * hr / 24),
            float(n15), float(n24), math.log1p(ben_age_h), 0.0 if seen_ben else 1.0, new_dev,
            float(c.beneficiary_fan_in_24h), float(c.device_customer_count), ato]


class AnomalyModel:
    def __init__(self):
        self.iforest = None
        self.p50 = 0.0
        self.p99 = 1.0
        self.n_train = 0

    def fit(self, X: np.ndarray):
        from sklearn.ensemble import IsolationForest
        self.iforest = IsolationForest(n_estimators=150, contamination="auto", random_state=7).fit(X)
        a = -self.iforest.score_samples(X)
        self.p50, self.p99 = float(np.percentile(a, 50)), float(np.percentile(a, 99))
        if self.p99 - self.p50 < 1e-6:
            self.p99 = self.p50 + 1e-6
        self.n_train = len(X)
        return self

    def score_batch(self, X: np.ndarray) -> np.ndarray:
        if self.iforest is None:
            return np.zeros(len(X))
        a = -self.iforest.score_samples(X)
        return 100 * np.clip((a - self.p50) / (self.p99 - self.p50), 0, 1)

    def score(self, x: list[float]) -> float:
        """0-100: how far beyond the *typical legitimate* anomaly level (p50) toward the extreme (p99)."""
        if self.iforest is None:
            return 0.0
        a = -float(self.iforest.score_samples(np.array([x]))[0])
        return float(100 * min(1.0, max(0.0, (a - self.p50) / (self.p99 - self.p50))))


_MODEL: AnomalyModel | None = None


def get_model() -> AnomalyModel:
    """Lazy-train on synthetic legitimate behaviour the first time it is needed.
    In a real deployment call `set_model()` with a model fitted on the bank's
    own (anonymised) legitimate traffic."""
    global _MODEL
    if _MODEL is None:
        from . import synthetic
        _MODEL = AnomalyModel().fit(synthetic.training_matrix())
    return _MODEL


def set_model(m: AnomalyModel | None):
    global _MODEL
    _MODEL = m


# --------------------------------------------------------------------------- helpers
def device_is_new(t: "TxnInput", c: "Context") -> bool:
    """Unknown device, or one registered within the last 24 h and not yet trusted."""
    if t.device_hash is None or t.device_hash in c.trusted_devices:
        return False
    first = c.known_devices.get(t.device_hash)
    return first is None or (t.ts - first) < timedelta(hours=24)


def _recent_ato(t: TxnInput, c: Context) -> bool:
    for e in c.recent_logins:
        age = t.ts - e["ts"]
        if timedelta(0) <= age <= timedelta(hours=48) and e.get("event_type") in ("password_reset", "sim_change", "mobile_change"):
            return True
        if timedelta(0) <= age <= timedelta(hours=6) and (e.get("risk_score") or 0) >= 50:
            return True
    return False


# --------------------------------------------------------------------------- rules
def evaluate_rules(t: TxnInput, c: Context) -> list[Indicator]:
    out: list[Indicator] = []
    p = profile(c.history)
    n = p["n"]
    cold = n < 5
    med = p["median"]

    # --- behaviour: amount vs customer's own history
    # Familiar payee mitigation: a similar-sized earlier payment to the SAME
    # beneficiary (rent, EMI, tuition) makes a big amount normal for this payee.
    familiar = any(h[2] == t.beneficiary_account_ref and h[1] >= 0.7 * t.amount for h in c.history)
    if familiar:
        pass
    elif not cold and med > 0:
        ratio = t.amount / med
        if t.amount > 1.5 * p["p95"] and ratio >= 10:
            out.append(Indicator("amount_extreme", "behaviour", 35, "Amount far above this customer's normal range",
                                 f"{_inr(t.amount)} is {ratio:.0f}x the typical transfer ({_inr(med)}); highest ever {_inr(p['max'])}"))
        elif t.amount > 1.5 * p["p95"] and ratio >= 5:
            out.append(Indicator("amount_high", "behaviour", 22, "Amount well above this customer's normal range",
                                 f"{_inr(t.amount)} is {ratio:.1f}x the typical transfer ({_inr(med)})"))
    elif cold and t.amount >= 50000:
        out.append(Indicator("cold_start_large", "behaviour", 10, "Large amount on an account with little history",
                             f"{_inr(t.amount)} with only {n} prior transfers"))

    # --- beneficiary
    added = c.beneficiary_added_at.get(t.beneficiary_account_ref)
    seen_ben = any(h[2] == t.beneficiary_account_ref for h in c.history)
    if not seen_ben:
        age_txt = ""
        if added:
            mins = (t.ts - added).total_seconds() / 60
            age_txt = f"; added {mins:.0f} min ago" if mins < 120 else f"; added {mins/60:.0f} h ago"
        out.append(Indicator("first_payment_to_beneficiary", "beneficiary", 12, "First payment to this beneficiary", f"No earlier transfers to this account{age_txt}"))
        if not cold and med > 0 and t.amount >= 3 * med:
            out.append(Indicator("large_first_payment", "beneficiary", 15, "Large first payment to a new beneficiary",
                                 f"{_inr(t.amount)} is {t.amount/med:.1f}x the typical transfer"))
    elif added and (t.ts - added) < timedelta(hours=1):
        out.append(Indicator("very_new_beneficiary", "beneficiary", 8, "Beneficiary added within the last hour", ""))

    # --- device
    if device_is_new(t, c):
        out.append(Indicator("new_device", "device", 18, "Payment initiated from a device not seen before for this customer", "Unrecognised device"))
    if c.device_customer_count >= 3:
        out.append(Indicator("device_shared", "device", 15, "Device is used by several unrelated customers",
                             f"{c.device_customer_count} customers seen on this device"))

    # --- velocity
    n15 = sum(1 for h in c.history if timedelta(0) <= t.ts - h[0] <= timedelta(minutes=15))
    if n15 >= 5:
        out.append(Indicator("rapid_succession_severe", "velocity", 25, "Burst of transfers in a few minutes", f"{n15 + 1} transfers within 15 minutes"))
    elif n15 >= 3:
        out.append(Indicator("rapid_succession", "velocity", 15, "Several transfers in quick succession", f"{n15 + 1} transfers within 15 minutes"))
    hour_sum = sum(h[1] for h in c.history if timedelta(0) <= t.ts - h[0] <= timedelta(hours=1)) + t.amount
    if not cold and med > 0 and hour_sum >= 8 * med and n15 >= 1:
        out.append(Indicator("hourly_outflow_spike", "velocity", 15, "Unusually large total outflow within an hour", f"{_inr(hour_sum)} in the last hour"))

    # --- time of day
    if t.ts.hour < 6 and n >= 10 and p["night_share"] < 0.1:
        out.append(Indicator("unusual_hour", "behaviour", 8, "Transfer at an hour this customer rarely transacts", f"{t.ts:%H:%M}; {p['night_share']*100:.0f}% of past transfers at night"))

    # --- account takeover context
    recent = [e for e in c.recent_logins if timedelta(0) <= t.ts - e["ts"] <= timedelta(hours=48)]
    kinds = sorted({e["event_type"] for e in recent if e.get("event_type") in ("password_reset", "sim_change", "mobile_change")})
    if kinds:
        out.append(Indicator("recent_credential_change", "account_takeover", 20, "Recent credential or SIM change before this payment", ", ".join(kinds).replace("_", " ")))
    elif any(timedelta(0) <= t.ts - e["ts"] <= timedelta(hours=6) and (e.get("risk_score") or 0) >= 50 for e in c.recent_logins):
        out.append(Indicator("risky_recent_login", "account_takeover", 15, "Session started after a high-risk sign-in", "Login risk >= 50 in last 6 h"))
    if any(timedelta(0) <= t.ts - e["ts"] <= timedelta(minutes=30) and e.get("event_type") == "remote_access_flag" for e in c.recent_logins):
        out.append(Indicator("remote_access_signal", "session", 15, "Bank app reported a possible screen-sharing/remote-access session",
                             "Signal supplied by the bank app (not independently detected)"))

    # --- impossible travel between last login and this payment
    if t.lat is not None and t.lon is not None:
        prev = [e for e in c.recent_logins if e.get("lat") is not None and e.get("success", True) and e["ts"] <= t.ts]
        if prev:
            last = max(prev, key=lambda e: e["ts"])
            hrs = max((t.ts - last["ts"]).total_seconds() / 3600, 1 / 60)
            km = haversine_km(last["lat"], last["lon"], t.lat, t.lon)
            if km > 300 and km / hrs > 900:
                out.append(Indicator("impossible_travel", "location", 20, "Location jumped faster than physically possible",
                                     f"{km:.0f} km in {hrs*60:.0f} min. (Note: VPNs/shared networks can cause this - treated as one signal, not proof.)"))

    # --- network
    if c.beneficiary_mule_score >= 60:
        out.append(Indicator("beneficiary_mule_risk", "network", 20, "Beneficiary account shows money-mule-like activity", f"Mule-pattern score {c.beneficiary_mule_score:.0f}/100 (needs investigator review)"))
    elif c.beneficiary_fan_in_24h >= 5:
        out.append(Indicator("beneficiary_fan_in", "network", 12, "Beneficiary receiving from many different accounts", f"{c.beneficiary_fan_in_24h} distinct senders in 24 h"))
    return out


# --------------------------------------------------------------------------- scoring
def band_for(score: float) -> str:
    return "high" if score >= THRESH_HIGH else "medium" if score >= THRESH_MEDIUM else "low"


def assess(t: TxnInput, c: Context, model: AnomalyModel | None = None, ml_score: float | None = None) -> dict:
    t0 = time.perf_counter()
    inds = evaluate_rules(t, c)
    rules_score = min(100.0, sum(i.points for i in inds))

    if ml_score is None:
        ml_score = (model or get_model()).score(features(t, c))
    if ml_score >= 70:
        inds.append(Indicator("behaviour_anomaly", "ml", 0, "Pattern unusual compared with normal behaviour (ML anomaly model)", f"anomaly {ml_score:.0f}/100"))

    categories = {i.category for i in inds}
    score = RULE_WEIGHT * rules_score + ML_WEIGHT * ml_score
    # many independent categories of evidence compound; one category does not
    if len(categories) >= 3:
        score += 8
    score = min(100.0, score)
    capped = False
    if len(categories) < 2 and score >= THRESH_HIGH:
        score, capped = THRESH_HIGH - 1, True  # single-category evidence never reaches HIGH
    # Trusted-context cap: behaviour + beneficiary evidence on a long-known
    # device, with no device/ATO/session/location/network/velocity signal, is
    # the classic "customer is being coached by a scammer" OR "genuine large
    # purchase" case. Data alone cannot tell them apart, so we ask for step-up
    # authentication + a scam warning rather than holding the payment.
    context_cats = {"device", "account_takeover", "session", "location", "network", "velocity"}
    trusted_cap = False
    if score >= THRESH_HIGH and not (categories & context_cats):
        score, trusted_cap = THRESH_HIGH - 1, True
    band = band_for(score)

    if band == "low":
        action = "allow"
    elif band == "medium":
        action = "step_up_authentication"
    else:
        action = "escalate_to_investigator" if (score >= 80 and len(categories) >= 3) else "hold_for_review"

    inds_sorted = sorted(inds, key=lambda i: -i.points)
    explanation = explain(t, band, score, inds_sorted, capped, trusted_cap)
    return {
        "score": round(score, 1), "band": band, "recommended_action": action,
        "indicators": [i.to_dict() for i in inds_sorted], "explanation": explanation,
        "components": {"rules_score": round(rules_score, 1), "ml_anomaly_score": round(ml_score, 1),
                       "weights": {"rules": RULE_WEIGHT, "ml": ML_WEIGHT}, "evidence_categories": sorted(categories),
                       "single_category_cap_applied": capped, "trusted_context_cap_applied": trusted_cap,
                       "thresholds": {"medium": THRESH_MEDIUM, "high": THRESH_HIGH}},
        "model_version": MODEL_VERSION, "policy_note": POLICY_NOTE,
        "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


ACTION_TEXT = {
    "allow": "No extra action recommended.",
    "step_up_authentication": "Recommend additional authentication (e.g. fresh OTP/biometric) before releasing the payment.",
    "hold_for_review": "Recommend holding the payment for authorised fraud review, subject to bank policy.",
    "escalate_to_investigator": "Recommend holding the payment and escalating to a fraud investigator.",
}


def explain(t: TxnInput, band: str, score: float, inds: list[Indicator], capped: bool, trusted_cap: bool = False) -> str:
    if not inds:
        return f"Low risk ({score:.0f}/100): this payment is consistent with the customer's normal behaviour."
    top = "; ".join(f"{i.label} ({i.evidence})" if i.evidence else i.label for i in inds[:4])
    s = f"{band.capitalize()} risk ({score:.0f}/100) for {_inr(t.amount)} transfer. Signals: {top}."
    if capped:
        s += " Only one kind of evidence was found, so the band was capped below High to avoid acting on a single weak signal."
    if trusted_cap:
        s += (" Payment came from a long-trusted device with no account-takeover signals, so Medium (step-up + scam warning) "
              "is recommended instead of a hold. Confirm the customer is not being coached by a caller.")
    return s
