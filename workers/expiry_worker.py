"""
Expiry Worker (Feature F9): Reclaims unpaid holds after their TTL expires.
Polls the 'holds_expiry' sorted set and releases active holds back to inventory.
"""

import logging
import time
import uuid
from typing import Any

from app.kafka.producer import MessageProducer, get_producer
from app.redis.client import get_redis_client
from app.redis.scripts.loader import run_script
from app.schemas.kafka_events import KafkaEventEnvelope

logger = logging.getLogger("expiry_worker")


def process_expired_holds(
    redis_client: Any,
    now_ms: int | None = None,
    producer: MessageProducer | None = None,
) -> list[str]:
    """
    Query sorted set 'holds_expiry' for members with score <= now_ms.
    Atomically release inventory via release_hold.lua for each expired hold
    and emit 'inventory.released' when stock is returned.
    """
    if redis_client is None:
        return []

    if now_ms is None:
        now_ms = int(time.time() * 1000)

    expired_hold_ids = redis_client.zrangebyscore("holds_expiry", "-inf", now_ms)
    released_ids: list[str] = []

    for hold_id_str in expired_hold_ids:
        try:
            hold_data = redis_client.hgetall(f"hold:{hold_id_str}")
            if not hold_data:
                # Stale member in sorted set
                redis_client.zrem("holds_expiry", hold_id_str)
                continue

            tier_id = hold_data.get("tier_id")
            event_id = hold_data.get("event_id")
            held_user_id = hold_data.get("user_id")

            # Validate UUID format
            uuid.UUID(hold_id_str)

            keys = [
                f"hold:{hold_id_str}",
                f"stock:{tier_id}",
                "holds_expiry",
                f"user_qty:{event_id}:{held_user_id}",
                f"user_active_hold:{tier_id}:{held_user_id}",
            ]
            res = run_script(redis_client, "release_hold", keys, [hold_id_str, "expiry"])
            if res and res[0] == "OK":
                released_qty = int(res[2]) if len(res) > 2 else 0
                released_ids.append(hold_id_str)
                logger.info(f"Released expired hold: {hold_id_str} (qty={released_qty})")

                if released_qty > 0 and tier_id:
                    _emit_inventory_released(
                        producer or get_producer(),
                        event_id=event_id,
                        tier_id=tier_id,
                        quantity=released_qty,
                    )
        except Exception as e:
            logger.error(f"Failed to release hold {hold_id_str}: {e}")

    return released_ids


def _emit_inventory_released(
    producer: MessageProducer | None,
    event_id: str | None,
    tier_id: str,
    quantity: int,
) -> None:
    if producer is None:
        return
    try:
        envelope = KafkaEventEnvelope(
            event_type="inventory.released",
            payload={
                "event_id": event_id,
                "tier_id": tier_id,
                "quantity": quantity,
            },
        )
        producer.produce(
            topic="inventory.released",
            key=tier_id,
            value=envelope.model_dump(),
            headers={"event_type": "inventory.released"},
        )
        producer.flush(timeout=2.0)
    except Exception as exc:
        logger.warning(f"Could not emit inventory.released for tier {tier_id}: {exc}")


def run_worker_loop(poll_interval: float = 1.0):
    """Continuous worker loop polling every poll_interval seconds."""
    client = get_redis_client()
    producer = get_producer()
    logger.info("Starting hold expiry worker loop...")
    while True:
        try:
            process_expired_holds(client, producer=producer)
        except Exception as e:
            logger.error(f"Error in expiry worker loop: {e}")
        time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_worker_loop()
