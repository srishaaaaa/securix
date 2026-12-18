# Architecture & repository assessment

## 1. Baseline assessment (verified in source, not from the old README)

| Status | Feature (v1 / AUTHENIX) |
|---|---|
| **Implemented & working** | Registration/login (JWT+bcrypt); document upload → Tesseract OCR + regex field parsing; ELA + edge/texture/colour/noise/copy-move/EXIF forgery heuristics; Haar+ORB face match; passive burst liveness; MediaPipe challenge-response liveness; device fingerprint + IP geo-velocity; identity-link graph (NetworkX); weighted risk score + explainable trust score; step-up (OTP / selfie / video-KYC queue); Aadhaar Secure QR signature check (test certificate); manual review queue; partner API (API keys, HMAC webhooks); notifications log; admin console. |
| **Stand-ins / weak** | "Verhoeff" Aadhaar check was only length/digits (**replaced** with the real checksum); face matching is Haar+ORB (low accuracy); ELA/forgery are heuristics; Aadhaar QR uses a test cert; SMS/e-mail are logged-only without credentials. |
| **Absent** | Everything transactional: transactions, beneficiaries, devices, sessions, ATO, mule detection, fraud cases, customer Security Centre, bank integration, RBAC beyond admin/customer, migrations, tests. |

### Security issues found in v1 and their fix
| # | Issue | Fix (v2) |
|---|---|---|
| 1 | Seeded admin `admin@securix.io / Admin@123` on every start (and shown on the login page) | Removed from production and from the UI. First admin via `SECURIX_BOOTSTRAP_ADMIN_*`; in `SECURIX_ENV=development` only, a local `admin@gmail.com` / `admin123` account is seeded for convenience (never in production). |
| 2 | Known default JWT secret | `core/config.py`: required in production; dev uses a generated per-machine key. |
| 3 | CORS `*` with credentials | Explicit origin list (`SECURIX_CORS_ORIGINS`), limited methods/headers. |
| 4 | No rate limiting / lockout / password policy | Sliding-window limiter (Redis-capable), 5-failure lockout (423), 10-char policy, generic login errors. |
| 5 | Step-up OTP echoed in the API response by default | Off unless `SECURIX_EXPOSE_DEV_OTP=1` **and** not production. |
| 6 | Only `admin`/`customer` | RBAC: admin, investigator, reviewer, compliance (`core/rbac.py`). |
| 7 | Editable audit log | Hash-chained (`core/audit.py`), verifiable at `/api/compliance/audit/verify`. |
| 8 | Plaintext identity data and uploaded images | Fernet / AES-SIV field encryption, encrypted files at rest, masked staff views, audited unmask. |
| 9 | `create_all`, no migrations | Alembic baseline `0001`, plus `scripts/upgrade_v1_db.py` for v1 databases. |
| 10 | Test private key committed (`certs/`) | Kept (documented test-only); must not ship in production images — mount the real UIDAI cert. |

## 2. Module map (modular monolith — one FastAPI app, clear seams)

```
backend/app/
  core/            config · crypto (field/file encryption, masking) · rbac · rate_limit · audit (hash chain)
  modules/
    risk_engine    pure: transaction rules + IsolationForest + behaviour profile → assessment
    devices        pure: login / account-takeover scoring
    mules          pure: NetworkX mule analysis + graph payload
    service        DB orchestration: contexts, persistence, alerts, beneficiary & unified risk
    reports        complaint triage, reports, protection requests, cases, evidence hashing
    synthetic/seed synthetic generator, replay, simulator seeding      (SYNTHETIC ONLY)
    evaluation     measured benchmark → docs/EVALUATION.md
  integration/     gateway_auth (HMAC, replay window, idempotency, rate limit)
  routers/         gateway (/bank/v1) · security_centre · fraud_intel · cases · compliance · simulator
                   + the v1 routers (auth, kyc, admin, review, fraud, integrations, partner_api, video_kyc)
  services/        v1 KYC engines (+ presentation_attack, identity_risk)
```
The pure engines have **no database or framework imports**, so they can be unit-tested, replayed against
historical data, or moved behind a queue/stream later without touching routers. The brief's list of ten services
maps onto these modules; separate microservices were deliberately not introduced.

## 3. Request flow — a payment
1. The bank app initiates a payment → bank gateway calls `POST /bank/v1/transactions/assess` (signed, idempotent).
2. `service.load_txn_context` builds the customer's context: 90-day history, known/trusted devices, payee ages,
   last 48 h of sign-in events, beneficiary fan-in, mule score (cached network snapshot ≤20 s old), device sharing.
3. `risk_engine.assess` → score 0-100, band, indicators (code / category / points / evidence), explanation,
   recommended action (`allow` · `step_up_authentication` · `hold_for_review` · `escalate_to_investigator`).
4. Persist `Transaction` + `RiskAssessment`; Medium/High raises a customer-safe `FraudAlert`.
5. The bank applies **its own policy** to the recommendation. SECURIX never moves money or blocks anything itself.

### Why the guard rails exist
* ≥2 independent evidence *categories* are required for HIGH ("do not act on one weak signal").
* Behaviour+payee evidence on a long-trusted device (typical coached-victim scam **or** a genuine big purchase) is
  capped at MEDIUM → step-up + scam warning, not a hold.
* Cold-start customers get weaker amount rules; a similar earlier payment to the same payee (rent/EMI) is "familiar".
* VPN / shared network / city change are informational only.

## 4. Data model (see `app/models.py`, `app/fraud_models.py`)
`transactions`, `beneficiaries`, `devices`, `login_events`, `risk_assessments`, `fraud_alerts`, `fraud_cases` +
`case_events` (append-only timeline with evidence SHA-256), `fraud_reports`, `protection_requests`,
`integration_requests` (idempotency). v1 tables gain: `users.failed_logins/locked_until/customer_ref`,
`audit_logs.seq/prev_hash/entry_hash`, `verifications.pad_*`, `verifications.synthetic_identity_*`.
Bank customers are **opaque references** — SECURIX stores no real account numbers or names for them.

## 5. Calibration & evaluation approach
Rule weights and band thresholds are provisional and documented in code. `python -m app.modules.evaluation`
measures precision, recall, FPR, FNR, per-scenario recall, "fraud payments before first alert", scoring latency
and mule precision/recall on labelled **synthetic** data (training seed ≠ evaluation seed). To calibrate for a
bank: export anonymised labelled history (cases closed `confirmed_fraud` / `false_positive` already write labels
back to `transactions.label`), replay it through `synthetic.replay`-style contexts, and set `SECURIX_RISK_MEDIUM` /
`SECURIX_RISK_HIGH` to the operating point the bank's fraud team accepts. Do not publish the score as a probability.

## 6. Known gaps / future work
Neo4j (optional per brief) is not wired — NetworkX is in-process and fine to ~10⁵ edges per snapshot; beyond that
move to Neo4j/GDS. No streaming/Kafka ingestion; background workers are not required at current scale. ML model is
retrained lazily on synthetic legit data until a bank-specific model is supplied via `risk_engine.set_model`.
Face embeddings (ArcFace/ONNX) and a trained PAD model are the recommended biometric upgrades — they need model
downloads and labelled bio data, so they were not faked here.
