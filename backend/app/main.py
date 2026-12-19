import logging
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import models, fraud_models, bank_models  # noqa: F401  (registers tables)
from .core import audit as _audit_hooks  # noqa: F401  (registers hash-chain hook)
from .core import config
from .database import engine, SessionLocal
import importlib

from .routers import auth, bank, gateway, security_centre, fraud_intel, cases, compliance, simulator, network_intel, scamshield
from . import auth as auth_utils

log = logging.getLogger("securix")

if config.AUTO_CREATE_TABLES:
    models.Base.metadata.create_all(bind=engine)  # production uses Alembic migrations instead

app = FastAPI(
    title="SECURIX API",
    description="AI-powered banking fraud intelligence & protection layer (KYC, transaction risk, ATO, mule detection).",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    # development only: Vite moves to 5174/5175... when 5173 is busy; any
    # localhost port is fine locally. Production uses the explicit list only.
    allow_origin_regex=None if config.IS_PROD else r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Device-Id"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Cache-Control", "no-store")
    if config.IS_PROD:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return resp


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    # never leak stack traces / internals to clients
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


for r in (auth.router, gateway.router, security_centre.router, fraud_intel.router, cases.router,
          compliance.router, compliance.admin_router, simulator.router, bank.router,
          network_intel.router, scamshield.router):
    app.include_router(r)

# Image/OCR/biometric routers need heavy native libraries (OpenCV, Tesseract,
# MediaPipe ...). On a lean host (e.g. Vercel serverless, 250 MB limit, no system
# binaries) they are skipped instead of crashing the whole API; the fraud
# intelligence, Security Centre, gateway, cases and audit features still work.
SKIPPED_MODULES: dict[str, str] = {}
for _name in ("kyc", "admin", "review", "fraud", "integrations", "partner_api", "video_kyc"):
    try:
        app.include_router(importlib.import_module(f".routers.{_name}", __package__).router)
    except ImportError as exc:  # missing optional dependency only
        SKIPPED_MODULES[_name] = str(exc)
        log.warning("Router %r disabled (missing dependency: %s)", _name, exc)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "SECURIX API", "env": config.ENV, "simulator": config.ENABLE_SIMULATOR,
            "disabled_modules": sorted(SKIPPED_MODULES)}


DEV_ADMIN_EMAIL, DEV_ADMIN_PASSWORD = "admin@gmail.com", "admin123"


def _bootstrap_admin():
    """First administrator.

    * SECURIX_BOOTSTRAP_ADMIN_EMAIL/PASSWORD set  -> that account (password policy enforced).
    * Otherwise, ONLY when SECURIX_ENV=development -> the local convenience account
      admin@gmail.com / admin123 (deliberately weak; never created in production).
    """
    if config.BOOTSTRAP_ADMIN_EMAIL and config.BOOTSTRAP_ADMIN_PASSWORD:
        if os.getenv("SECURIX_ALLOW_WEAK_BOOTSTRAP_PASSWORD") == "1":
            # explicit, deliberate opt-in (owner's decision): skips the password policy
            # for this one bootstrap account only. Registration policy is unchanged.
            log.warning("Bootstrap admin password policy BYPASSED (SECURIX_ALLOW_WEAK_BOOTSTRAP_PASSWORD=1). "
                        "Change this password after first login.")
        else:
            from .routers.auth import validate_password_strength
            validate_password_strength(config.BOOTSTRAP_ADMIN_PASSWORD, config.BOOTSTRAP_ADMIN_EMAIL)
        email, password, dev = config.BOOTSTRAP_ADMIN_EMAIL, config.BOOTSTRAP_ADMIN_PASSWORD, False
    elif not config.IS_PROD:
        email, password, dev = DEV_ADMIN_EMAIL, DEV_ADMIN_PASSWORD, True
    else:
        return
    db = SessionLocal()
    try:
        if not db.query(models.User).filter(models.User.email == email).first():
            db.add(models.User(full_name="SECURIX Administrator", email=email, mobile="0000000000",
                               password_hash=auth_utils.hash_password(password), role=models.UserRole.admin))
            db.commit()
            log.warning("DEVELOPMENT admin %s created with a known password - never use this outside local development." % email if dev
                        else "Bootstrap admin created for %s - remove SECURIX_BOOTSTRAP_ADMIN_* from the environment now." % email)
    finally:
        db.close()


_bootstrap_admin()
