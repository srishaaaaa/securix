"""Authentication, idempotency and rate limiting for the bank gateway (/bank/v1).

Request signing (mutual trust with the bank's API gateway):
    X-Bank-Key-Id:   identifies the shared secret
    X-Timestamp:     unix seconds (rejected if > 300 s from server time -> replay window)
    X-Signature:     hex HMAC-SHA256(secret, f"{ts}.{METHOD}.{path_with_query}.{sha256(body)}")
    Idempotency-Key: required on POST; same key + same body -> stored response replayed
This is a contract SECURIX defines for the bank to implement; it is NOT the bank's
real gateway (none was available). TLS (ideally mTLS) must terminate in front of it.
"""
import hashlib
import hmac
import json
import time

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..core import config
from ..core.rate_limit import _hit
from ..database import get_db
from ..fraud_models import IntegrationRequest

SKEW = 300


def sign(secret: str, ts: str, method: str, path: str, body: bytes) -> str:
    msg = f"{ts}.{method.upper()}.{path}.{hashlib.sha256(body).hexdigest()}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


async def gateway_auth(request: Request) -> dict:
    if not config.BANK_GATEWAY_SECRET:
        raise HTTPException(503, "Bank gateway is not configured (SECURIX_BANK_GATEWAY_SECRET unset).")
    key_id = request.headers.get("X-Bank-Key-Id", "")
    ts = request.headers.get("X-Timestamp", "")
    sig = request.headers.get("X-Signature", "")
    if not (key_id and ts and sig):
        raise HTTPException(401, "Missing signature headers.")
    try:
        if abs(time.time() - int(ts)) > SKEW:
            raise HTTPException(401, "Timestamp outside allowed window.")
    except ValueError:
        raise HTTPException(401, "Bad timestamp.")
    if not hmac.compare_digest(key_id, config.BANK_GATEWAY_KEY_ID):
        raise HTTPException(401, "Unknown key id.")
    body = await request.body()
    target = request.url.path + (("?" + request.url.query) if request.url.query else "")  # query string is signed too
    expected = sign(config.BANK_GATEWAY_SECRET, ts, request.method, target, body)
    if not hmac.compare_digest(expected, sig):
        raise HTTPException(401, "Invalid signature.")
    if not _hit(f"gw:{key_id}", 600, 60):
        raise HTTPException(429, "Gateway rate limit exceeded.", headers={"Retry-After": "60"})
    return {"key_id": key_id, "body": body, "idempotency_key": request.headers.get("Idempotency-Key")}


def idempotent(db: Session, auth: dict, endpoint: str, compute):
    """Run compute() once per (key, endpoint, Idempotency-Key). Replays return the stored response."""
    idem = auth.get("idempotency_key")
    if not idem or len(idem) > 128:
        raise HTTPException(400, "Idempotency-Key header (<=128 chars) is required.")
    h = hashlib.sha256(auth["body"]).hexdigest()
    row = db.query(IntegrationRequest).filter_by(key_id=auth["key_id"], endpoint=endpoint, idempotency_key=idem).first()
    if row:
        if row.request_sha256 != h:
            raise HTTPException(422, "Idempotency-Key was already used with a different request body.")
        out = json.loads(row.response_json)
        out["idempotent_replay"] = True
        return out
    out = compute()
    db.add(IntegrationRequest(key_id=auth["key_id"], endpoint=endpoint, idempotency_key=idem, request_sha256=h,
                              response_json=json.dumps(out, default=str)))
    db.commit()
    return out
