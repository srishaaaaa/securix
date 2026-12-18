"""Central configuration. All secrets come from the environment - nothing
sensitive has a usable default in production.

SECURIX_ENV=production  -> missing secrets abort startup.
SECURIX_ENV=development -> (default) missing secrets are replaced by
                           ephemeral per-process values and a warning is
                           logged, so local development works without setup
                           but no known/default secret ever exists.
"""
import logging
import os
import secrets

log = logging.getLogger("securix.config")

ENV = os.getenv("SECURIX_ENV", "development").lower()
IS_PROD = ENV == "production"


_DEV_KEYS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".securix_dev_keys.json")


def _secret(name: str, nbytes: int = 48) -> str:
    val = os.getenv(name)
    if val:
        return val
    if IS_PROD:
        raise RuntimeError(f"{name} must be set when SECURIX_ENV=production")
    # Development only: a random per-machine key kept in a git-ignored file so the
    # local SQLite database (with encrypted columns) stays readable across restarts.
    import json
    try:
        keys = json.load(open(_DEV_KEYS)) if os.path.exists(_DEV_KEYS) else {}
    except (OSError, ValueError):
        keys = {}
    if name not in keys:
        keys[name] = secrets.token_urlsafe(nbytes)
        try:
            json.dump(keys, open(_DEV_KEYS, "w"))
        except OSError:
            log.warning("%s not set and dev key file not writable - using an ephemeral value", name)
    log.warning("%s not set - using a generated development key (%s). Set it explicitly outside development.", name, os.path.basename(_DEV_KEYS))
    return keys[name]


SECRET_KEY = _secret("SECURIX_SECRET_KEY")
# Key material for field/file encryption at rest (any long random string;
# HKDF-derived internally). In production this should come from a KMS/HSM.
DATA_KEY = _secret("SECURIX_DATA_KEY")
# Shared secret for HMAC-signed requests from the bank gateway. If unset the
# gateway endpoints answer 503 (they are never open).
BANK_GATEWAY_SECRET = os.getenv("SECURIX_BANK_GATEWAY_SECRET")
BANK_GATEWAY_KEY_ID = os.getenv("SECURIX_BANK_GATEWAY_KEY_ID", "bank-gw-1")

ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("SECURIX_TOKEN_MINUTES", "60"))
CORS_ORIGINS = [o.strip() for o in os.getenv(
    "SECURIX_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]

# Bootstrap admin: created only if BOTH are provided. No default account.
BOOTSTRAP_ADMIN_EMAIL = os.getenv("SECURIX_BOOTSTRAP_ADMIN_EMAIL")
BOOTSTRAP_ADMIN_PASSWORD = os.getenv("SECURIX_BOOTSTRAP_ADMIN_PASSWORD")

# Dev OTP echo is OFF unless explicitly enabled AND not production.
EXPOSE_DEV_OTP = (os.getenv("SECURIX_EXPOSE_DEV_OTP", "0") == "1") and not IS_PROD

AUTO_CREATE_TABLES = os.getenv("SECURIX_AUTO_CREATE_TABLES", "0" if IS_PROD else "1") == "1"
# Synthetic-data simulator (never enable against a production bank link)
ENABLE_SIMULATOR = os.getenv("SECURIX_ENABLE_SIMULATOR", "0" if IS_PROD else "1") == "1"

LOGIN_MAX_FAILURES = int(os.getenv("SECURIX_LOGIN_MAX_FAILURES", "5"))
LOGIN_LOCK_MINUTES = int(os.getenv("SECURIX_LOGIN_LOCK_MINUTES", "15"))
REDIS_URL = os.getenv("REDIS_URL")
