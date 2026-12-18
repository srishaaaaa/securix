"""Sliding-window rate limiter. In-process by default; uses Redis when
REDIS_URL is set and the `redis` package is installed (needed for >1 worker).
Usage:  Depends(rate_limit("login", 10, 60))  -> 10 calls / 60 s per client+bucket."""
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request

from . import config

_mem: dict[str, deque] = defaultdict(deque)
_lock = Lock()
_redis = None
if config.REDIS_URL:
    try:  # optional dependency
        import redis  # type: ignore
        _redis = redis.Redis.from_url(config.REDIS_URL, socket_timeout=0.2)
    except Exception:  # pragma: no cover
        _redis = None


def _hit(key: str, limit: int, window: int) -> bool:
    now = time.time()
    if _redis is not None:
        try:
            k = f"rl:{key}:{int(now // window)}"
            n = _redis.incr(k)
            if n == 1:
                _redis.expire(k, window + 1)
            return n <= limit
        except Exception:
            pass  # fall back to memory rather than fail open/closed on a cache blip
    with _lock:
        q = _mem[key]
        while q and q[0] <= now - window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def reset_for_tests():
    _mem.clear()


def rate_limit(bucket: str, limit: int, window: int = 60):
    def dep(request: Request):
        client = request.client.host if request.client else "unknown"
        if not _hit(f"{bucket}:{client}", limit, window):
            raise HTTPException(status_code=429, detail="Too many requests. Please slow down.",
                                headers={"Retry-After": str(window)})
    return dep
