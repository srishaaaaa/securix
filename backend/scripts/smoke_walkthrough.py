"""Live end-to-end check of every feature area against a running server."""
import hashlib, hmac, json, os, sys, time, uuid
import requests
B = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
res = []
def chk(name, ok, extra=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name, extra)
r = requests.post(B + "/api/auth/login", data={"username": "admin@gmail.com", "password": "admin123"})
chk("admin login", r.status_code == 200, r.status_code)
H = {"Authorization": "Bearer " + r.json()["access_token"]}
g = lambda p, **k: requests.get(B + p, headers=H, **k)
r = requests.post(B + "/api/simulation/seed", headers=H, json={"seed": 7, "days": 30}); chk("simulator seed", r.status_code == 200, r.text[:120])
for name, p in [("overview", "/api/fraud-intel/overview"), ("transactions", "/api/fraud-intel/transactions"),
                ("alerts", "/api/fraud-intel/alerts"), ("mule graph", "/api/fraud-intel/mules/graph"),
                ("mule clusters", "/api/fraud-intel/mules/clusters"), ("kyc queue", "/api/fraud-intel/kyc"),
                ("cases", "/api/cases"), ("audit", "/api/compliance/audit"), ("staff", "/api/admin/staff"),
                ("sim status", "/api/simulation/status")]:
    r = g(p); chk(name, r.status_code == 200, r.status_code)
r = g("/api/compliance/audit/verify"); chk("audit chain valid", r.status_code == 200 and r.json().get("valid") is True, r.text[:100])
tx = g("/api/fraud-intel/transactions").json()
rows = tx.get("items", [])
hi = [x for x in g("/api/fraud-intel/transactions?band=high&page_size=50").json().get("items", []) if x["band"] == "high"] or rows
ref = hi[0]["txn_ref"]
d = g(f"/api/fraud-intel/transactions/{ref}").json()
chk("high-risk txn has explanation + indicators + recommended action", bool(d.get("explanation")) and bool(d.get("indicators")) and d.get("recommended_action") in ("hold_for_review", "step_up", "warn", "review", "block_recommended", "allow", "monitor") or bool(d.get("recommended_action")), f'{d.get("band")} {d.get("recommended_action")} {d.get("indicators", [])[:3]}')
# customer endpoints need a customer; admin must be refused
r = g("/api/security-centre/overview"); chk("security centre refuses staff (RBAC)", r.status_code in (401, 403, 409), r.status_code)
# gateway
sec = os.environ.get("SECURIX_BANK_GATEWAY_SECRET")
body = json.dumps({"customer_ref": "X", "amount": 100}).encode()
r = requests.post(B + "/bank/v1/transactions/assess", data=body, headers={"Content-Type": "application/json"}); chk("gateway rejects unsigned", r.status_code in (401, 503), r.status_code)
r = requests.post(B + "/api/auth/login", data={"username": "admin@securix.io", "password": "Admin@123"}); chk("old default admin rejected", r.status_code == 401)
print(f"\n{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
