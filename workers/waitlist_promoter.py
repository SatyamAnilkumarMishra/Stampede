"""Waitlist Promoter Worker (Feature F10).
Consumes 'inventory.released' events and promotes eligible FIFO waitlisted users
by atomically reserving a short-TTL (120s) hold via reserve_hold.lua.
"""

import json
import logging
import signal
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.db.models import (
    Event,
    ProcessedEvent,
    TicketTier,
    WaitlistEntry,
    WaitlistStatus,
)
from app.db.session import get_db_session
from app.kafka.consumer import ConfluentKafkaConsumer, MessageConsumer
from app.kafka.producer import MessageProducer, get_producer
from app.redis.client import get_redis
from app.redis.scripts.loader import run_script
from app.schemas.kafka_events import KafkaEventEnvelope

logger = logging.getLogger(__name__)

PROMOTED_HOLD_TTL_SECONDS = 120


class WaitlistPromoter:
    CONSUMER_NAME = "waitlist_promoter"

    def __init__(
        self,
        db_session_factory: Any = None,
        redis_client: Any = None,
        producer: MessageProducer | None = None,
        consumer: MessageConsumer | None = None,
    ) -> None:
        self.settings = get_settings()
        self.session_factory = db_session_factory or get_db_session
        self.redis = redis_client or get_redis()
        self.producer = producer or get_producer()
        self.consumer = consumer

    def process_message(self, message: dict[str, Any]) -> bool:
        """Process 'inventory.released' and promote fitting FIFO waitlist entries."""
        raw_val = message.get("value", {})
        if isinstance(raw_val, str):
            raw_val = json.loads(raw_val)

        event_id = raw_val.get("event_id")
        event_type = raw_val.get("event_type")
        payload = raw_val.get("payload", {})

        if event_type != "inventory.released":
            return True

        tier_id_str = payload.get("tier_id")
        if not tier_id_str:
            return True

        with self.session_factory() as session:
            existing = session.get(ProcessedEvent, (event_id, self.CONSUMER_NAME))
            if existing:
                return True

            tier_uuid = uuid.UUID(tier_id_str)
            tier = session.get(TicketTier, tier_uuid)
            if not tier:
                session.add(ProcessedEvent(event_id=event_id, consumer_name=self.CONSUMER_NAME))
                session.commit()
                return True

            event = session.get(Event, tier.event_id)
            if not event:
                session.add(ProcessedEvent(event_id=event_id, consumer_name=self.CONSUMER_NAME))
                session.commit()
                return True

            # Fetch waiting entries in strict FIFO order
            waiting_entries = (
                session.execute(
                    select(WaitlistEntry)
                    .where(
                        WaitlistEntry.tier_id == tier_uuid,
                        WaitlistEntry.status == WaitlistStatus.WAITING,
                    )
                    .order_by(WaitlistEntry.created_at.asc())
                )
                .scalars()
                .all()
            )

            for entry in waiting_entries:
                raw_stock = self.redis.get(f"stock:{tier_uuid}")
                available = int(raw_stock) if raw_stock is not None else 0
                if available <= 0:
                    break
                if entry.quantity > available:
                    # Skip entries larger than currently available stock
                    continue

                hold_id = uuid.uuid4()
                now_ms = int(time.time() * 1000)
                keys = [
                    f"stock:{tier.id}",
                    f"hold:{hold_id}",
                    "holds_expiry",
                    f"user_qty:{event.id}:{entry.user_id}",
                    f"user_active_hold:{tier.id}:{entry.user_id}",
                    f"demand:{tier.id}",
                    f"pricing:{tier.id}",
                ]
                args = [
                    str(hold_id),
                    str(entry.user_id),
                    str(event.id),
                    str(tier.id),
                    entry.quantity,
                    now_ms,
                    PROMOTED_HOLD_TTL_SECONDS,
                    event.per_user_ticket_limit,
                    tier.base_price_cents,
                ]

                result = run_script(self.redis, "reserve_hold", keys, args)
                if not result or result[0] != "OK":
                    # User already holds a reservation or exceeded limit; skip cleanly
                    reason = result[1] if result and len(result) > 1 else "UNKNOWN"
                    logger.info(
                        f"[WaitlistPromoter] Skipped entry {entry.id} for user {entry.user_id}: "
                        f"{reason}"
                    )
                    continue

                # Mark promoted in Postgres and remove from Redis FIFO list
                entry.status = WaitlistStatus.PROMOTED
                entry.promoted_at = datetime.now(UTC)
                self.redis.lrem(f"waitlist:{tier.id}", 0, str(entry.id))

                expires_at_ms = int(result[6])
                unit_price_cents = int(result[4])
                self._emit_promoted(
                    user_id=str(entry.user_id),
                    event_id=str(event.id),
                    tier_id=str(tier.id),
                    hold_id=str(hold_id),
                    quantity=entry.quantity,
                    unit_price_cents=unit_price_cents,
                    expires_at_ms=expires_at_ms,
                )
                logger.info(
                    f"[WaitlistPromoter] Promoted user {entry.user_id} -> hold {hold_id} "
                    f"(qty={entry.quantity})"
                )

            session.add(ProcessedEvent(event_id=event_id, consumer_name=self.CONSUMER_NAME))
            session.commit()
            return True

    def _emit_promoted(
        self,
        user_id: str,
        event_id: str,
        tier_id: str,
        hold_id: str,
        quantity: int,
        unit_price_cents: int,
        expires_at_ms: int,
    ) -> None:
        if self.producer is None:
            return
        envelope = KafkaEventEnvelope(
            event_type="waitlist.promoted",
            correlation_id=hold_id,
            payload={
                "user_id": user_id,
                "event_id": event_id,
                "tier_id": tier_id,
                "hold_id": hold_id,
                "quantity": quantity,
                "unit_price_cents": unit_price_cents,
                "expires_at_ms": expires_at_ms,
            },
        )
        self.producer.produce(
            topic="waitlist.promoted",
            key=user_id,
            value=envelope.model_dump(),
            headers={"event_type": "waitlist.promoted"},
        )
        self.producer.flush(timeout=2.0)

    def run(self, max_iterations: int | None = None) -> None:
        if self.consumer is None:
            group_id = f"{self.settings.KAFKA_CONSUMER_GROUP_PREFIX}-waitlist"
            self.consumer = ConfluentKafkaConsumer(
                topics=["inventory.released"],
                group_id=group_id,
            )
        logger.info("[WaitlistPromoter] Starting waitlist promoter loop...")
        self.consumer.run(self.process_message, max_iterations=max_iterations)

    def stop(self) -> None:
        if self.consumer:
            self.consumer.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    )
    promoter = WaitlistPromoter()

    def handle_signal(sig: int, frame: Any) -> None:
        promoter.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)
    promoter.run()


if __name__ == "__main__":
    main()
