"""
Waiting Room Admitter Worker (Feature F4):
Polls the waitroom sorted set every second and admits users at the configured rate.
Issues signed HMAC admission tokens stored in Redis with an admission TTL.
"""

import logging
import time
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Event, EventStatus
from app.db.session import get_session_local
from app.redis.client import get_redis_client
from app.services.waiting_room_service import create_admission_token

logger = logging.getLogger("admitter_worker")


def admit_users_for_event(
    redis_client: Any,
    event_id: uuid.UUID,
    admit_count: int = 10,
    admission_ttl_seconds: int = 600,
) -> list[str]:
    """
    Pop up to admit_count users from waitroom:{event_id} and record admission.
    Atomic ZPOPMIN ensures each user is admitted exactly once.
    """
    if redis_client is None:
        return []

    queue_key = f"waitroom:{event_id}"
    # ZPOPMIN returns list of (member, score)
    popped_members = redis_client.zpopmin(queue_key, count=admit_count)
    if not popped_members:
        return []

    admitted_user_ids: list[str] = []
    for member_info in popped_members:
        user_id_str = member_info[0] if isinstance(member_info, (tuple, list)) else member_info
        try:
            user_uuid = uuid.UUID(user_id_str)
            token = create_admission_token(
                user_id=user_uuid,
                event_id=event_id,
                ttl_seconds=admission_ttl_seconds,
            )
            # Store admission in Redis with TTL
            redis_client.set(f"admitted:{event_id}:{user_id_str}", token, ex=admission_ttl_seconds)
            admitted_user_ids.append(user_id_str)
        except Exception as e:
            logger.error(f"Failed to admit user {user_id_str} for event {event_id}: {e}")

    logger.info(f"Admitted {len(admitted_user_ids)} users to event {event_id}")
    return admitted_user_ids


def tick_admitter(db: Session, redis_client: Any) -> dict[str, int]:
    """Run one pass of admissions across all active events with waiting room enabled."""
    events = (
        db.query(Event)
        .filter(Event.status == EventStatus.ON_SALE, Event.waiting_room_enabled == True)  # noqa: E712
        .all()
    )

    summary: dict[str, int] = {}
    for event in events:
        admitted = admit_users_for_event(
            redis_client=redis_client,
            event_id=event.id,
            admit_count=event.waiting_room_admit_per_second,
            admission_ttl_seconds=600,
        )
        summary[str(event.id)] = len(admitted)
    return summary


def run_admitter_loop(poll_interval: float = 1.0):
    """Continuous worker loop ticking every second."""
    session_factory = get_session_local()
    redis_client = get_redis_client()
    logger.info("Starting waiting room admitter worker loop...")

    while True:
        db = session_factory()
        try:
            tick_admitter(db, redis_client)
        except Exception as e:
            logger.error(f"Error in admitter tick: {e}")
        finally:
            db.close()
        time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_admitter_loop()
