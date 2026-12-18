"""Device intelligence + account-takeover (ATO) scoring (Phase 3). Pure function.

Signals are combined; no single weak signal (VPN, travel, new phone) reaches
HIGH on its own. VPN / shared network / city change are NEVER scored as fraud
by themselves - `ip_is_proxy` is carried as an informational note only.
SIM-swap needs an authorised telecom/bank signal; we only consume the
`sim_change` event if the bank gateway supplies it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..services.geo import haversine_km

THRESH_MED, THRESH_HIGH = 30.0, 60.0


@dataclass
class LoginInput:
    customer_ref: str
    ts: datetime
    event_type: str = "login"            # login / password_reset / sim_change / mobile_change / remote_access_flag
    success: bool = True
    device_hash: str | None = None
    lat: float | None = None
    lon: float | None = None
    ip_is_proxy: bool = False             # informational only
    auth_method: str | None = None


@dataclass
class LoginContext:
    devices: dict = field(default_factory=dict)         # hash -> {"first_seen", "trusted", "revoked"}
    recent_events: list = field(default_factory=list)   # prior events (dicts: ts,event_type,success,device_hash,lat,lon)
    device_customer_count: int = 1                      # distinct customers seen on this device
    typical_login_hours: set = field(default_factory=set)


def assess_login(e: LoginInput, c: LoginContext) -> dict:
    inds: list[dict] = []

    def add(code, cat, pts, label, ev=""):
        inds.append({"code": code, "category": cat, "points": pts, "label": label, "evidence": ev})

    d = c.devices.get(e.device_hash) if e.device_hash else None
    trusted_known = bool(d and d.get("trusted") and not d.get("revoked"))
    new_device = bool(e.device_hash) and (d is None or d.get("revoked") or (e.ts - d["first_seen"] < timedelta(hours=24) and not d.get("trusted")))

    window = lambda h: [x for x in c.recent_events if timedelta(0) <= e.ts - x["ts"] <= timedelta(hours=h)]
    fails = [x for x in window(1) if not x.get("success", True) and x.get("event_type", "login") == "login"]
    resets = [x for x in window(48) if x.get("event_type") == "password_reset"]
    sims = [x for x in window(72) if x.get("event_type") in ("sim_change", "mobile_change")]

    if e.event_type in ("sim_change", "mobile_change"):
        add("sim_or_mobile_change", "account_recovery", 15, "SIM / registered-mobile change reported", "authorised signal from bank/telecom")
    if e.event_type == "password_reset":
        add("password_reset", "account_recovery", 10, "Password/credential reset")
    if e.event_type == "remote_access_flag":
        add("remote_access_signal", "session", 25, "Bank app reported a possible remote-access/screen-share session", "signal supplied by the bank app")

    if new_device and e.success:
        add("new_device_login", "device", 18, "Sign-in from a device not previously trusted", "new or recently registered device")
        if resets:
            add("reset_then_new_device", "account_recovery", 25, "New device appeared right after a password reset", f"{len(resets)} reset(s) in 48 h")
        if sims:
            add("sim_change_then_new_device", "account_recovery", 30, "New device appeared shortly after a SIM/mobile change", f"{len(sims)} change(s) in 72 h")
    if len(fails) >= 3:
        add("failed_attempts", "credential_attack", 12 if len(fails) < 6 else 22, "Multiple failed sign-ins before this event", f"{len(fails)} failures in last hour")
        if e.success and len(fails) >= 3:
            add("success_after_failures", "credential_attack", 15, "Successful sign-in right after repeated failures", "possible credential guessing/stuffing")
    if c.device_customer_count >= 3:
        add("device_many_accounts", "device", 25, "Same device seen on several unrelated customer accounts", f"{c.device_customer_count} customers")

    if e.lat is not None and e.success:
        prev = [x for x in c.recent_events if x.get("lat") is not None and x.get("success", True) and x["ts"] <= e.ts]
        if prev:
            last = max(prev, key=lambda x: x["ts"])
            hrs = max((e.ts - last["ts"]).total_seconds() / 3600, 1 / 60)
            km = haversine_km(last["lat"], last["lon"], e.lat, e.lon)
            if km > 300 and km / hrs > 900:
                add("impossible_travel", "location", 18, "Location changed faster than physically possible",
                    f"{km:.0f} km in {hrs*60:.0f} min (VPN/shared network can cause this - one signal only)")

    cats = {i["category"] for i in inds}
    raw = sum(i["points"] for i in inds)
    score = min(100.0, raw + (8 if len(cats) >= 3 else 0))
    if len(cats) < 2 and score >= THRESH_HIGH:
        score = THRESH_HIGH - 1
    if trusted_known and not inds:
        score = 0.0
    band = "high" if score >= THRESH_HIGH else "medium" if score >= THRESH_MED else "low"
    action = {"low": "allow", "medium": "step_up_authentication", "high": "step_up_authentication_and_session_review"}[band]
    notify = band != "low" and new_device
    inds.sort(key=lambda i: -i["points"])
    note = " VPN/proxy detected - informational only, not scored." if e.ip_is_proxy else ""
    explanation = (f"{band.capitalize()} account-takeover risk ({score:.0f}/100). " +
                   ("; ".join(i["label"] + (f" ({i['evidence']})" if i["evidence"] else "") for i in inds[:4]) if inds
                    else "Sign-in matches a trusted device and normal behaviour.") + note)
    return {"score": round(score, 1), "band": band, "recommended_action": action, "indicators": inds,
            "explanation": explanation, "notify_customer": notify, "new_device": new_device,
            "policy_note": "Recommendation only - step-up/session actions are executed by the bank's authentication system."}
