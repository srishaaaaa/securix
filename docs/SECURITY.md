# Security, privacy & regulatory notes

> Implemented controls are **not** a claim of RBI / UIDAI / PMLA / CERT-In / DPDP compliance. Compliance is an
> organisational outcome (policies, DPIA, audits, independent testing) that code alone cannot provide.

## Implemented controls
| Control | Where |
|---|---|
| No default credentials; first admin via one-time env vars; secrets only from environment (production refuses to start without them) | `core/config.py`, `main.py` |
| bcrypt passwords, 10-char policy, per-account lockout (5 failures → 15 min), generic login errors, login/register rate limits, JWT with `jti` | `routers/auth.py`, `core/rate_limit.py` |
| RBAC (admin, investigator, reviewer, compliance, customer); permission table is the single source of truth; four-eyes on case decisions; admins cannot change their own role | `core/rbac.py`, `routers/cases.py` |
| Field encryption at rest (Fernet; AES-SIV for lookup fields), encrypted KYC images, masked staff views, audited unmask (reason required, `pii:unmask`) | `core/crypto.py`, `fraud_intel.py` |
| Tamper-evident audit: SHA-256 hash chain on every audit row, verification endpoint, access logs for every sensitive view | `core/audit.py` |
| Input validation (Pydantic: ranges, enums, reference regex), parameterised SQL (SQLAlchemy), generic 500s, security headers, strict CORS, `Cache-Control: no-store` | `routers/*`, `main.py` |
| Bank gateway: HMAC over method+path+query+body, 5-min replay window, idempotency, per-key rate limit, 503 when unconfigured | `integration/gateway_auth.py` |
| Customer sensitive actions need re-authentication; protection is a *request* that the bank must confirm | `security_centre.py` |
| Synthetic-only simulator, flagged rows, disabled in production | `modules/seed.py` |
| Complaint text triage runs locally (no third-party LLM/API receives complaint text) | `modules/reports.py` |

## Data protection notes (DPDP-style principles)
* Minimisation: bank customers are opaque refs; no names/PAN/Aadhaar for them in SECURIX tables. KYC data exists only
  for customers who go through SECURIX KYC, and is encrypted/masked.
* Aadhaar: only a masked reference id is kept from the QR; do **not** store full Aadhaar numbers beyond what UIDAI
  rules permit. Production use needs a real UIDAI certificate and authorised access (the bundled one is a test cert).
* Retention: **not automated.** Define schedules (e.g. KYC images, login events, closed cases) and add a purge job;
  the audit chain must be anchored externally (WORM/SIEM) before any pruning.
* Explainability: every customer-visible alert carries plain-language reasons; staff see indicators, evidence and
  component scores. Customers can contest ("This wasn't me" / "This was me") and complain.

## Known limits and risks
1. **Biometrics**: heuristics only; no FAR/FRR/APCER/BPCER or demographic-fairness measurement exists. Do not use
   as the sole basis to reject or approve. Injection attacks (virtual camera, deepfake streams) are **not** covered.
2. **Rate limiter** is in-process unless `REDIS_URL` is set — set it for multi-worker deployments.
3. **Audit chain** detects edits but a DB superuser could rewrite the entire chain; anchor `latest_hash` externally.
4. **Key management**: `SECURIX_DATA_KEY` rotation is not automated (re-encrypt job needed); use a KMS/HSM.
5. **Session management**: JWT access tokens only (no refresh/revocation list). Add short TTL + refresh or a revocation
   store before production; consider HttpOnly cookies instead of `localStorage` for the SPA.
6. **Uploads** are written to local disk (`backend/uploads`, encrypted). Use object storage with lifecycle rules in prod.
7. **ML**: the anomaly model is trained on synthetic legit data until the bank supplies its own; concept drift and
   adversarial adaptation are not monitored yet — add drift/PSI monitoring and periodic recalibration.
8. **Mule scores** are leads only; merchants/landlords/charities look similar. Never auto-label accounts.

## Pre-production checklist
- [ ] Independent penetration test + code review (OWASP ASVS L2); CERT-In incident-reporting runbook (6-hour rule)
- [ ] DPIA, data-flow map, retention schedule, consent/notice text reviewed by the bank's DPO
- [ ] KMS-backed keys, secrets manager, TLS/mTLS, WAF, network allow-list for `/bank/v1`
- [ ] Postgres + Alembic (`alembic upgrade head`), Redis, backups, audit-hash anchoring
- [ ] Calibrate thresholds on bank data; agree fail-open/closed policy and SLAs; shadow-mode run before enforcement
- [ ] Biometric evaluation per ISO/IEC 30107-3 incl. demographic breakdown; licensed UIDAI/NSDL integrations
- [ ] SIEM/alerting on `login_failed`, `access:pii_unmasked`, gateway 401/429 bursts, chain-verify failures
