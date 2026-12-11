"""Order Finalizer Worker.
Consumes 'payment.succeeded' and 'payment.failed' events.
- On payment.succeeded: marks Order CONFIRMED, executes confirm_hold.lua.
- On payment.failed: marks Order FAILED, executes release_hold.lua to return stock.
- Strictly idempotent: uses processed_events table to ignore duplicate redeliveries.
"""

import json
import logging
import signal
import sys
import uuid
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.db.models import Order, OrderStatus, ProcessedEvent
from app.db.session import get_db_session
from app.kafka.consumer import ConfluentKafkaConsumer, MessageConsumer
from app.kafka.producer import MessageProducer, get_producer
from app.redis.client import get_redis
from app.redis.scripts.loader import run_script
from app.schemas.kafka_events import KafkaEventEnvelope

logger = logging.getLogger(__name__)


class OrderFinalizer:
    CONSUMER_NAME = "order_finalizer"

    def __init__(
        self,
        db_session_factory: Any = None,
        redis_client: Any = None,
        consumer: MessageConsumer | None = None,
        producer: MessageProducer | None = None,
    ) -> None:
        self.settings = get_settings()
        self.session_factory = db_session_factory or get_db_session
        self.redis = redis_client or get_redis()
        self.consumer = consumer
        self.producer = producer or get_producer()

    def process_message(self, message: dict[str, Any]) -> bool:
        """
        Process payment outcome event and finalize order + Redis hold atomically.
        """
        raw_val = message.get("value", {})
        if isinstance(raw_val, str):
            raw_val = json.loads(raw_val)

        event_id = raw_val.get("event_id")
        event_type = raw_val.get("event_type")
        payload = raw_val.get("payload", {})

        if event_type not in ("payment.succeeded", "payment.failed"):
            logger.debug(f"[OrderFinalizer] Ignoring irrelevant event type: {event_type}")
            return True

        order_id_str = payload.get("order_id")
        hold_id_str = payload.get("hold_id")
        tier_id_str = payload.get("tier_id")
        user_id_str = payload.get("user_id")
        is_success = event_type == "payment.succeeded"
        failure_reason = payload.get("failure_reason")

        with self.session_factory() as session:
            # 1. Deduplication check via processed_events table
            existing = session.get(ProcessedEvent, (event_id, self.CONSUMER_NAME))
            if existing:
                logger.info(
                    f"[OrderFinalizer] Event {event_id} already processed. Skipping duplicate."
                )
                return True

            order_uuid = uuid.UUID(order_id_str)
            order = session.execute(
                select(Order).where(Order.id == order_uuid)
            ).scalar_one_or_none()

            if not order:
                logger.error(f"[OrderFinalizer] Order {order_id_str} not found in database!")
                # Commit offset to prevent poisonous infinite redelivery on bad ID
                return True

            # If order is already terminal, ignore redundant processing
            if order.status in (OrderStatus.CONFIRMED, OrderStatus.FAILED, OrderStatus.CANCELLED):
                logger.info(
                    f"[OrderFinalizer] Order {order_id_str} in terminal state {order.status}"
                )
                session.add(ProcessedEvent(event_id=event_id, consumer_name=self.CONSUMER_NAME))
                session.commit()
                return True

            # 2. Finalize based on payment outcome
            if is_success:
                order.status = OrderStatus.CONFIRMED
                logger.info(f"[OrderFinalizer] Confirming order {order_id_str}")

                # Call confirm_hold.lua
                # KEYS: 1: hold:{hold_id}, 2: holds_expiry, 3: user_active_hold:{tier_id}:{user_id}
                keys = [
                    f"hold:{hold_id_str}",
                    "holds_expiry",
                    f"user_active_hold:{tier_id_str}:{user_id_str}",
                ]
                args = [hold_id_str]
                res = run_script(self.redis, "confirm_hold", keys, args)
                logger.debug(f"[OrderFinalizer] confirm_hold.lua result: {res}")
            else:
                order.status = OrderStatus.FAILED
                order.failure_reason = failure_reason or "Payment failed"
                logger.info(
                    f"[OrderFinalizer] Failing order {order_id_str}: {order.failure_reason}"
                )

                # Call release_hold.lua to restore inventory to available stock
                # KEYS:
                #   1: hold:{hold_id}
                #   2: stock:{tier_id}
                #   3: holds_expiry
                #   4: user_qty:{event_id}:{user_id}
                #   5: user_active_hold:{tier_id}:{user_id}
                # ARGV:
                #   1: hold_id
                #   2: caller_scope ("order_saga")
                event_id_str = str(order.event_id)
                keys = [
                    f"hold:{hold_id_str}",
                    f"stock:{tier_id_str}",
                    "holds_expiry",
                    f"user_qty:{event_id_str}:{user_id_str}",
                    f"user_active_hold:{tier_id_str}:{user_id_str}",
                ]
                args = [hold_id_str, "order_saga"]
                res = run_script(self.redis, "release_hold", keys, args)
                logger.debug(f"[OrderFinalizer] release_hold.lua result: {res}")

            # 3. Record processed event in deduplication table
            session.add(
                ProcessedEvent(
                    event_id=event_id,
                    consumer_name=self.CONSUMER_NAME,
                )
            )
            session.commit()

            # 4. Emit downstream events (order.confirmed / order.failed + inventory.released)
            if self.producer is not None:
                if is_success:
                    self._emit(
                        "order.confirmed",
                        order_id_str,
                        {
                            "order_id": order_id_str,
                            "user_id": user_id_str,
                            "event_id": str(order.event_id),
                            "tier_id": tier_id_str,
                            "quantity": order.quantity,
                            "total_cents": order.total_cents,
                        },
                    )
                else:
                    self._emit(
                        "order.failed",
                        order_id_str,
                        {
                            "order_id": order_id_str,
                            "user_id": user_id_str,
                            "event_id": str(order.event_id),
                            "tier_id": tier_id_str,
                            "quantity": order.quantity,
                            "failure_reason": order.failure_reason,
                        },
                    )
                    self._emit(
                        "inventory.released",
                        tier_id_str or order_id_str,
                        {
                            "event_id": str(order.event_id),
                            "tier_id": tier_id_str,
                            "quantity": order.quantity,
                        },
                    )
            return True

    def _emit(self, topic: str, key: str, payload: dict[str, Any]) -> None:
        try:
            envelope = KafkaEventEnvelope(event_type=topic, correlation_id=key, payload=payload)
            self.producer.produce(
                topic=topic,
                key=key,
                value=envelope.model_dump(),
                headers={"event_type": topic},
            )
            self.producer.flush(timeout=2.0)
        except Exception as exc:
            logger.warning(f"[OrderFinalizer] Failed to emit {topic}: {exc}")

    def run(self, max_iterations: int | None = None) -> None:
        if self.consumer is None:
            group_id = f"{self.settings.KAFKA_CONSUMER_GROUP_PREFIX}-finalizer"
            self.consumer = ConfluentKafkaConsumer(
                topics=["payment.succeeded", "payment.failed"],
                group_id=group_id,
            )
        logger.info("[OrderFinalizer] Starting order finalizer loop...")
        self.consumer.run(self.process_message, max_iterations=max_iterations)

    def stop(self) -> None:
        if self.consumer:
            self.consumer.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    )
    finalizer = OrderFinalizer()

    def handle_signal(sig: int, frame: Any) -> None:
        logger.info("Shutdown signal received, stopping order finalizer...")
        finalizer.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    finalizer.run()


if __name__ == "__main__":
    main()
