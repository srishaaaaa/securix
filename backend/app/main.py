import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import models, fraud_models  # noqa: F401  (registers tables)
from .core import audit as _audit_hooks  # noqa: F401  (registers hash-chain hook)
from .core import config
from .database import engine, SessionLocal
from .routers import auth, kyc, admin, review, fraud, integrations, partner_api, video_kyc
from .routers import gateway, security_centre, fraud_intel, cases, compliance, simulator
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
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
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


for r in (auth.router, kyc.router, admin.router, review.router, fraud.router, integrations.router, partner_api.router, video_kyc.router,
          gateway.router, security_centre.router, fraud_intel.router, cases.router, compliance.router, compliance.admin_router, simulator.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "SECURIX API", "env": config.ENV, "simulator": config.ENABLE_SIMULATOR}


DEV_ADMIN_EMAIL, DEV_ADMIN_PASSWORD = "admin@gmail.com", "admin123"


def _bootstrap_admin():
    """First administrator.

    * SECURIX_BOOTSTRAP_ADMIN_EMAIL/PASSWORD set  -> that account (password policy enforced).
    * Otherwise, ONLY when SECURIX_ENV=development -> the local convenience account
      admin@gmail.com / admin123 (deliberately weak; never created in production).
    """
    if config.BOOTSTRAP_ADMIN_EMAIL and config.BOOTSTRAP_ADMIN_PASSWORD:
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
