"""Fixed-window rate limiter on the shared cache (Redis in production).

Fixed windows allow a burst of up to 2x the limit across a window edge; that
is acceptable here because the limit only stops seat-hoarding bots, it does
not protect correctness. Correctness lives in the database.
"""
import time

from django.conf import settings
from django.core.cache import cache


def client_ip(request):
    hops = settings.TRUSTED_PROXY_COUNT
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if hops and forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return request.META.get("REMOTE_ADDR", "unknown")


def check(bucket: str, identity: str, limit: int, window: int):
    """Returns (allowed, retry_after_seconds)."""
    now = int(time.time())
    window_start = now - now % window
    key = f"rl:{bucket}:{identity}:{window_start}"
    if cache.add(key, 1, timeout=window + 1):
        count = 1
    else:
        try:
            count = cache.incr(key)
        except ValueError:  # key expired between add and incr
            cache.add(key, 1, timeout=window + 1)
            count = 1
    if count > limit:
        return False, window_start + window - now
    return True, 0
