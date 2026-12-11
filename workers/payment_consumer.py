"""Payment simulator worker.
Consumes 'order.created' events, simulates payment processing latency and failure,
and emits 'payment.succeeded' or 'payment.failed' events back to Kafka.
"""

import json
import logging
import random
import signal
import sys
import time
from typing import Any

from app.config import get_settings
from app.db.models import ProcessedEvent
from app.db.session import get_db_session
from app.kafka.consumer import ConfluentKafkaConsumer, MessageConsumer
from app.kafka.producer import MessageProducer, get_producer
from app.schemas.kafka_events import KafkaEventEnvelope, PaymentProcessedPayload

logger = logging.getLogger(__name__)


class PaymentConsumer:
    CONSUMER_NAME = "payment_processor"

    def __init__(
        self,
        db_session_factory: Any = None,
        producer: MessageProducer | None = None,
        consumer: MessageConsumer | None = None,
        failure_rate: float | None = None,
        simulate_latency: bool = True,
    ) -> None:
        self.settings = get_settings()
        self.session_factory = db_session_factory or get_db_session
        self.producer = producer or get_producer()
        self.consumer = consumer
        self.failure_rate = (
            failure_rate if failure_rate is not None else self.settings.PAYMENT_FAILURE_RATE
        )
        self.simulate_latency = simulate_latency
        self.running = False

    def process_message(self, message: dict[str, Any]) -> bool:
        """
        Process single 'order.created' event.
        Returns True if processing succeeded (or duplicate ignored), allowing offset commit.
        """
        raw_val = message.get("value", {})
        if isinstance(raw_val, str):
            raw_val = json.loads(raw_val)

        event_id = raw_val.get("event_id")
        event_type = raw_val.get("event_type")
        payload = raw_val.get("payload", {})

        if event_type != "order.created":
            logger.debug(f"[PaymentConsumer] Ignoring irrelevant event type: {event_type}")
            return True

        order_id = payload.get("order_id")
        hold_id = payload.get("hold_id")
        tier_id = payload.get("tier_id")
        user_id = payload.get("user_id")
        quantity = payload.get("quantity")
        total_cents = payload.get("total_cents")

        # 1. Deduplication check via processed_events table
        with self.session_factory() as session:
            existing = session.get(ProcessedEvent, (event_id, self.CONSUMER_NAME))
            if existing:
                logger.info(
                    f"[PaymentConsumer] Event {event_id} already processed. Skipping duplicate."
                )
                return True

            # 2. Simulate payment gateway processing
            if self.simulate_latency:
                min_ms = self.settings.PAYMENT_MIN_LATENCY_MS
                max_ms = self.settings.PAYMENT_MAX_LATENCY_MS
                sleep_secs = random.uniform(min_ms, max_ms) / 1000.0
                time.sleep(sleep_secs)

            # Determine success or failure based on configured rate
            is_success = random.random() >= self.failure_rate
            failure_reason = (
                "Payment declined by issuing bank (insufficient funds)" if not is_success else None
            )

            # 3. Publish result event
            result_topic = "payment.succeeded" if is_success else "payment.failed"
            envelope = KafkaEventEnvelope(
                event_type=result_topic,
                correlation_id=order_id,
                payload=PaymentProcessedPayload(
                    order_id=order_id,
                    hold_id=hold_id,
                    tier_id=tier_id,
                    user_id=user_id,
                    quantity=quantity,
                    total_cents=total_cents,
                    success=is_success,
                    failure_reason=failure_reason,
                ).model_dump(),
            )

            self.producer.produce(
                topic=result_topic,
                key=order_id,
                value=envelope.model_dump(),
                headers={"event_type": result_topic, "correlation_id": order_id},
            )
            self.producer.flush(timeout=5.0)

            # 4. Mark event processed in consumer deduplication table
            session.add(
                ProcessedEvent(
                    event_id=event_id,
                    consumer_name=self.CONSUMER_NAME,
                )
            )
            session.commit()

            logger.info(
                f"[PaymentConsumer] Processed order {order_id}: "
                f"{'SUCCESS' if is_success else 'FAILED'} -> emitted {result_topic}"
            )
            return True

    def run(self, max_iterations: int | None = None) -> None:
        if self.consumer is None:
            group_id = f"{self.settings.KAFKA_CONSUMER_GROUP_PREFIX}-payment"
            self.consumer = ConfluentKafkaConsumer(
                topics=["order.created"],
                group_id=group_id,
            )
        logger.info("[PaymentConsumer] Starting payment consumer loop...")
        self.consumer.run(self.process_message, max_iterations=max_iterations)

    def stop(self) -> None:
        if self.consumer:
            self.consumer.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    )
    consumer = PaymentConsumer()

    def handle_signal(sig: int, frame: Any) -> None:
        logger.info("Shutdown signal received, stopping payment consumer...")
        consumer.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    consumer.run()


if __name__ == "__main__":
    main()
