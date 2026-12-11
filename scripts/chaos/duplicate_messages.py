"""Chaos script: inject duplicate Kafka messages into order.created / payment.succeeded."""

import argparse
import json
import uuid

from app.db.session import get_session_local
from app.kafka.producer import get_producer
from app.redis.client import get_redis_client
from scripts.check_invariant import verify_all_invariants


def inject_duplicates(
    order_id: str, hold_id: str, tier_id: str, user_id: str, copies: int = 5
) -> None:
    producer = get_producer()
    event_id = str(uuid.uuid4())
    envelope = {
        "event_id": event_id,
        "event_type": "payment.succeeded",
        "correlation_id": order_id,
        "payload": {
            "order_id": order_id,
            "hold_id": hold_id,
            "tier_id": tier_id,
            "user_id": user_id,
            "quantity": 1,
            "total_cents": 5000,
            "success": True,
        },
    }

    for _ in range(copies):
        producer.produce(
            topic="payment.succeeded",
            key=order_id,
            value=envelope,
            headers={"event_type": "payment.succeeded"},
        )
    producer.flush(timeout=5.0)
    print(f"Injected {copies} duplicate messages with event_id={event_id}")

    with get_session_local()() as db:
        ok, results = verify_all_invariants(db, get_redis_client())
        print(json.dumps(results, indent=2))
        if not ok:
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--hold-id", required=True)
    parser.add_argument("--tier-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--copies", type=int, default=5)
    args = parser.parse_args()
    inject_duplicates(args.order_id, args.hold_id, args.tier_id, args.user_id, args.copies)
