"""
Expiry Worker (Feature F9): Reclaims unpaid holds after their TTL expires.
Polls the 'holds_expiry' sorted set and releases active holds back to inventory.
"""

import logging
import time
import uuid
from typing import Any

from app.redis.client import get_redis_client
from app.services.hold_service import release_hold

logger = logging.getLogger("expiry_worker")


def process_expired_holds(redis_client: Any, now_ms: int | None = None) -> list[str]:
    """
    Query sorted set 'holds_expiry' for members with score <= now_ms.
    Atomically release inventory via release_hold.lua for each expired hold.
    """
    if redis_client is None:
        return []

    if now_ms is None:
        now_ms = int(time.time() * 1000)

    # Fetch expired hold_ids
    expired_hold_ids = redis_client.zrangebyscore("holds_expiry", "-inf", now_ms)
    released_ids: list[str] = []

    for hold_id_str in expired_hold_ids:
        try:
            hold_uuid = uuid.UUID(hold_id_str)
            released = release_hold(
                redis_client=redis_client,
                user=None,
                hold_id=hold_uuid,
                caller_scope="expiry",
            )
            if released:
                released_ids.append(hold_id_str)
                logger.info(f"Released expired hold: {hold_id_str}")
        except Exception as e:
            logger.error(f"Failed to release hold {hold_id_str}: {e}")

    return released_ids


def run_worker_loop(poll_interval: float = 1.0):
    """Continuous worker loop polling every poll_interval seconds."""
    client = get_redis_client()
    logger.info("Starting hold expiry worker loop...")
    while True:
        try:
            process_expired_holds(client)
        except Exception as e:
            logger.error(f"Error in expiry worker loop: {e}")
        time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_worker_loop()
