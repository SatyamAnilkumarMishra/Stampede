"""Redis-backed sliding window rate limiter."""

import time
from typing import Any

from app.core.errors import StampedeException
from app.redis.scripts.loader import run_script


def check_rate_limit(
    redis_client: Any,
    scope: str,
    identifier: str,
    limit: int = 10,
    window_seconds: int = 10,
) -> None:
    """
    Apply sliding window rate limit.
    Raises StampedeException(429) with retry_after seconds if limit is exceeded.
    """
    if redis_client is None:
        return  # Pass-through if redis is unavailable in mock mode

    now_ms = int(time.time() * 1000)
    window_ms = window_seconds * 1000
    key = f"ratelimit:{scope}:{identifier}"

    result = run_script(redis_client, "rate_limit", [key], [now_ms, window_ms, limit])
    if result and result[0] == "BLOCKED":
        retry_after = int(result[1])
        raise StampedeException(
            status_code=429,
            code="RATE_LIMITED",
            message=f"Rate limit exceeded. Try again in {retry_after} seconds.",
            details={"retry_after": retry_after},
        )
