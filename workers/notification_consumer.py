"""Notification Consumer Worker (Feature F12).
Consumes business events (order.confirmed, order.failed, waitlist.promoted, event.cancelled),
deduplicates via processed_events, and persists simulated Notification records in Postgres.
"""

import json
import logging
import signal
import sys
import uuid
from typing import Any

from app.config import get_settings
from app.db.models import Notification, ProcessedEvent
from app.db.session import get_db_session
from app.kafka.consumer import ConfluentKafkaConsumer, MessageConsumer

logger = logging.getLogger(__name__)

SUBSCRIBED_TOPICS = [
    "order.confirmed",
    "order.failed",
    "waitlist.promoted",
    "event.cancelled",
]


class NotificationConsumer:
    CONSUMER_NAME = "notification_consumer"

    def __init__(
        self,
        db_session_factory: Any = None,
        consumer: MessageConsumer | None = None,
    ) -> None:
        self.settings = get_settings()
        self.session_factory = db_session_factory or get_db_session
        self.consumer = consumer

    def process_message(self, message: dict[str, Any]) -> bool:
        """Create exactly one Notification row per unique event_id."""
        raw_val = message.get("value", {})
        if isinstance(raw_val, str):
            raw_val = json.loads(raw_val)

        event_id = raw_val.get("event_id")
        event_type = raw_val.get("event_type")
        payload = raw_val.get("payload", {})

        if event_type not in SUBSCRIBED_TOPICS:
            return True

        user_id_str = payload.get("user_id")
        if not user_id_str:
            return True

        with self.session_factory() as session:
            existing = session.get(ProcessedEvent, (event_id, self.CONSUMER_NAME))
            if existing:
                logger.info(f"[NotificationConsumer] Duplicate event {event_id} ignored.")
                return True

            notification = Notification(
                user_id=uuid.UUID(user_id_str),
                type=event_type,
                payload=payload,
            )
            session.add(notification)
            session.add(ProcessedEvent(event_id=event_id, consumer_name=self.CONSUMER_NAME))
            session.commit()

            logger.info(
                f"[NotificationConsumer] Simulated notification '{event_type}' "
                f"for user={user_id_str}"
            )
            return True

    def run(self, max_iterations: int | None = None) -> None:
        if self.consumer is None:
            group_id = f"{self.settings.KAFKA_CONSUMER_GROUP_PREFIX}-notify"
            self.consumer = ConfluentKafkaConsumer(
                topics=SUBSCRIBED_TOPICS,
                group_id=group_id,
            )
        logger.info("[NotificationConsumer] Starting notification consumer loop...")
        self.consumer.run(self.process_message, max_iterations=max_iterations)

    def stop(self) -> None:
        if self.consumer:
            self.consumer.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    )
    worker = NotificationConsumer()

    def handle_signal(sig: int, frame: Any) -> None:
        worker.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)
    worker.run()


if __name__ == "__main__":
    main()
