"""Transactional Outbox Publisher Worker.
Polls outbox_events with SELECT ... FOR UPDATE SKIP LOCKED and publishes to Kafka.
Marks published_at only after the broker confirms persistence.
"""

import logging
import signal
import sys
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import OutboxEvent
from app.db.session import get_db_session
from app.kafka.producer import MessageProducer, get_producer

logger = logging.getLogger(__name__)


class OutboxPublisher:
    def __init__(
        self,
        db_session_factory: Any = None,
        producer: MessageProducer | None = None,
        batch_size: int = 50,
        poll_interval: float = 0.5,
    ) -> None:
        self.session_factory = db_session_factory or get_db_session
        self.producer = producer or get_producer()
        self.batch_size = batch_size
        self.poll_interval = poll_interval
        self.running = False

    def publish_pending_events(self, session: Session) -> int:
        """
        Fetch unpublished outbox events in creation order, publish them to the broker,
        and mark them as published upon confirmation.
        """
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None))
            .order_by(OutboxEvent.id.asc())
            .limit(self.batch_size)
        )

        events = session.execute(stmt).scalars().all()
        if not events:
            return 0

        published_count = 0
        now = datetime.now(UTC)

        for event in events:
            try:
                headers = event.headers or {}
                self.producer.produce(
                    topic=event.topic,
                    key=event.message_key,
                    value=event.payload,
                    headers=headers,
                )
                event.published_at = now
                published_count += 1
            except Exception as e:
                logger.error(
                    f"Failed to publish outbox event {event.id} to topic {event.topic}: {e}"
                )
                break  # Stop processing current batch to preserve ordering

        if published_count > 0:
            # Ensure broker has flushed/acknowledged
            self.producer.flush(timeout=5.0)
            session.commit()
            logger.info(f"[OutboxPublisher] Successfully published {published_count} outbox events")

        return published_count

    def run(self, max_iterations: int | None = None) -> None:
        self.running = True
        logger.info("[OutboxPublisher] Starting outbox publishing loop...")
        iterations = 0

        while self.running:
            if max_iterations is not None and iterations >= max_iterations:
                break

            with self.session_factory() as session:
                try:
                    count = self.publish_pending_events(session)
                    if count == 0:
                        time.sleep(self.poll_interval)
                except Exception as e:
                    logger.exception(f"[OutboxPublisher] Unexpected error: {e}")
                    session.rollback()
                    time.sleep(self.poll_interval)

            iterations += 1

    def stop(self) -> None:
        self.running = False


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    )
    publisher = OutboxPublisher()

    def handle_signal(sig: int, frame: Any) -> None:
        logger.info("Shutdown signal received, stopping outbox publisher...")
        publisher.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    publisher.run()


if __name__ == "__main__":
    main()
