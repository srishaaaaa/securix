# Bank ↔ SECURIX integration contract (`/bank/v1`)

> **Status: contract + reference implementation, not a live integration.** No bank API or core-banking access was
> available. Everything below is what SECURIX *exposes*; the bank's gateway team must implement the caller. Nothing in
> this document claims an operational bank link. Use the simulator (`/api/simulation/*`, synthetic data) to exercise it.

## Trust model
* SECURIX **never** touches core banking. It receives events and returns recommendations.
* Bank customers are identified by **opaque references** (`customer_ref`, `account_ref`, hashed `device_hash`) — never
  send names, account numbers, Aadhaar/PAN, or card numbers.
* Customer authentication stays with the bank. The customer-facing Security Centre in this repo uses SECURIX JWT login +
  password re-confirmation as a **stand-in** for the bank session; in production the bank embeds/links it behind its own
  authentication and SSO.

## Request signing
Headers on every call:

| Header | Meaning |
|---|---|
| `X-Bank-Key-Id` | Key identifier (default `bank-gw-1`) |
| `X-Timestamp` | Unix seconds; rejected if >300 s from server time (replay window) |
| `X-Signature` | hex `HMAC-SHA256(secret, f"{ts}.{METHOD}.{path_with_query}.{sha256(body_hex)}")` |
| `Idempotency-Key` | **Required on POST** (≤128 chars). Same key + same body ⇒ stored response replayed (`idempotent_replay: true`); same key + different body ⇒ `422` |

The secret is `SECURIX_BANK_GATEWAY_SECRET`; if unset the gateway answers `503`. Put TLS (ideally mTLS) in front;
rate limit is 600 req/min per key (`429`). Every call is written to the hash-chained audit log.

```python
import hashlib, hmac, json, time, requests
def call(method, path, body=None, idem=None):
    raw = json.dumps(body).encode() if body is not None else b""
    ts = str(int(time.time()))
    msg = f"{ts}.{method}.{path}.{hashlib.sha256(raw).hexdigest()}"
    sig = hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()
    h = {"X-Bank-Key-Id": KEY_ID, "X-Timestamp": ts, "X-Signature": sig, "Content-Type": "application/json"}
    if idem: h["Idempotency-Key"] = idem
    return requests.request(method, BASE + path, data=raw, headers=h, timeout=3)
```

## Endpoints
| Method & path | Purpose | Key response fields |
|---|---|---|
| `POST /bank/v1/transactions/assess` | Score a payment **before** release | `score, band, recommended_action, indicators[], explanation, components, alert_id?` |
| `POST /bank/v1/logins/assess` | Score a sign-in / credential event (`login`, `password_reset`, `sim_change`, `mobile_change`, `remote_access_flag`) | `score, band, recommended_action, indicators[], notify_customer, new_device` |
| `POST /bank/v1/devices/assess` | Register/assess a device (`bank_bound=true` if the bank's own device binding verified it) | `new_device, trusted, customers_on_device, band` |
| `POST /bank/v1/beneficiaries/assess` | Assess a payee when it is added | `score, band, indicators[], recommended_action` |
| `POST /bank/v1/complaints` | File a fraud complaint on the customer's behalf | `reference (SXR-…), category, urgency, status` |
| `GET /bank/v1/security-events?customer_ref=` | Alerts + sign-in events for a customer | |
| `GET /bank/v1/cases/{case_ref}` | Investigation status (customer-safe subset) | |
| `GET /bank/v1/protection-requests/pending` | **Pull**: customer freeze/restriction/card-block requests the bank must action (marks them `sent_to_bank`) | |
| `POST /bank/v1/protection-requests/{ref}/confirmation` | Bank reports `bank_confirmed` / `bank_declined` | |

Example `transactions/assess` request/response:
```json
{ "txn_ref":"TX-91","customer_ref":"C-7f2a","account_ref":"A-1103","beneficiary_account_ref":"A-9981",
  "amount":95000,"channel":"upi","device_hash":"d-4c1e","timestamp":"2026-03-04T10:41:00+05:30" }
```
```json
{ "score":87.0,"band":"high","recommended_action":"escalate_to_investigator",
  "indicators":[{"code":"amount_extreme","category":"behaviour","points":35,"label":"Amount far above this customer's normal range","evidence":"₹95,000 is 63x the typical transfer (₹1,500)…"},
                {"code":"new_device","category":"device","points":18,"label":"…"}],
  "explanation":"High risk (87/100) for ₹95,000 transfer. Signals: …",
  "policy_note":"Recommendation only - the bank's approved transaction policy makes the final decision." }
```
`recommended_action` ∈ `allow` · `step_up_authentication` · `hold_for_review` · `escalate_to_investigator`
(logins: `allow` · `step_up_authentication` · `step_up_authentication_and_session_review`).
Timestamps with offsets are converted to UTC. All inputs are validated (`422`); references match `^[A-Za-z0-9_\-:.]{1,64}$`.

## What the bank must provide / decide
1. Call `transactions/assess` synchronously in the payment path with a **fail-open/closed policy** for SECURIX timeouts
   (target p95 scoring ≈ 60 ms in-process; budget your own network time). Define who owns that decision.
2. Map `recommended_action` to its approved policy (limits, cooling periods, OTP/biometric step-up, hold queue).
3. Send login/device/credential-change events (and, **only if authorised**, telecom SIM-swap signals; SECURIX does not
   infer SIM swaps by itself). Screen-sharing/remote-access flags only exist if the bank's app SDK can supply them —
   SECURIX will not claim to detect calls or remote-access apps on its own.
4. Poll `protection-requests/pending`, apply freezes/blocks in its own systems, then call `confirmation`.
5. Provide anonymised labelled history for calibration, a KMS for `SECURIX_DATA_KEY`, TLS/mTLS, and network allow-listing.

## Customer Security Centre embedding
`/security` (React) and `/api/security-centre/*`. In production, replace the SECURIX login with the bank's session
(token exchange that sets `customer_ref`), and replace password re-confirmation with the bank's step-up
(OTP/MPIN/biometric). The UI never marks protection as active until the bank confirms.

## Deploying the frontend on Vercel

1. Import the repo, set **Root Directory** to `frontend` (`frontend/vercel.json` handles the Vite build and SPA routing so `/login` survives a refresh).
2. Add the environment variable `VITE_API_URL` = the public HTTPS URL of the backend, then redeploy (Vite bakes it in at build time).
3. On the **backend** set `SECURIX_CORS_ORIGINS=https://<your-app>.vercel.app` (comma-separate several). The localhost wildcard is development-only.
4. The FastAPI backend needs a long-running host (Render, Railway, Fly, a VM, Docker) with Postgres via `DATABASE_URL`; it is not a good fit for Vercel serverless (SQLite files, OCR/OpenCV, in-memory rate limits).
5. In production (`SECURIX_ENV=production`) the development admin `admin@gmail.com / admin123` is **never created**. Create the first admin with `SECURIX_BOOTSTRAP_ADMIN_EMAIL` / `SECURIX_BOOTSTRAP_ADMIN_PASSWORD` (a strong password), start once, then remove both variables.

## Deploying the backend on Render (Docker)

Service type: Web Service, Docker, root directory `backend`. Required environment variables (the API refuses to start in production without the first three, which is the usual cause of a `503 hibernate-wake-error`):

| Variable | Value |
|---|---|
| `SECURIX_SECRET_KEY` | random, `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `SECURIX_DATA_KEY` | a different random value; **keep it stable** - changing it makes encrypted data unreadable |
| `SECURIX_CORS_ORIGINS` | your Vercel URL(s), e.g. `https://your-app.vercel.app` |
| `DATABASE_URL` | Postgres URL (`postgres://` / `postgresql://` are accepted). SQLite on Render's free disk is wiped on every deploy |
| `SECURIX_BOOTSTRAP_ADMIN_EMAIL` / `_PASSWORD` | first admin (strong password); remove both after the first start |
| `SECURIX_BANK_GATEWAY_SECRET` | only if you use the `/bank/v1` gateway |

Health check path: `/api/health`. Render's outbound IPs (for a database allow-list) are listed in the service's Connect menu. The container runs `scripts/upgrade_v1_db.py` before starting, which creates or upgrades tables safely on every deploy.
- Optional (owner opt-in, weak): SECURIX_ALLOW_WEAK_BOOTSTRAP_PASSWORD=1 lets the bootstrap admin use a password that fails the policy; change it after first login.
