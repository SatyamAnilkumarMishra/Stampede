"""Redis client and connection pool management."""

from typing import Any

from app.config import get_settings

settings = get_settings()

_redis_client: Any | None = None


def get_redis_client() -> Any | None:
    """Return the shared Redis client instance (lazily initialized)."""
    global _redis_client
    if _redis_client is None:
        try:
            import redis

            _redis_client = redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
            )
        except ImportError:
            return None
    return _redis_client


get_redis = get_redis_client


def check_redis_ready() -> bool:
    """Check Redis availability by issuing a PING."""
    try:
        client = get_redis_client()
        if client is None:
            return False
        return bool(client.ping())
    except Exception:
        return False
