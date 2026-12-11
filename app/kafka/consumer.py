"""Kafka consumer abstractions supporting production Kafka and memory test environments."""

import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)


class MessageConsumer(ABC):
    @abstractmethod
    def run(
        self, handler: Callable[[dict[str, Any]], bool], max_iterations: int | None = None
    ) -> None:
        """Run consumer loop."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stop consumer loop."""
        pass


class ConfluentKafkaConsumer(MessageConsumer):
    def __init__(self, topics: list[str], group_id: str) -> None:
        from confluent_kafka import Consumer

        settings = get_settings()
        self.running = False
        self.topics = topics
        self.consumer = Consumer(
            {
                "bootstrap.servers": settings.KAFKA_BOOTSTRAP_SERVERS,
                "group.id": group_id,
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,  # Manual commit after handler succeeds
                "max.poll.interval.ms": 300000,
            }
        )
        self.consumer.subscribe(topics)

    def run(
        self, handler: Callable[[dict[str, Any]], bool], max_iterations: int | None = None
    ) -> None:
        self.running = True
        iterations = 0
        try:
            while self.running:
                if max_iterations is not None and iterations >= max_iterations:
                    break

                msg = self.consumer.poll(1.0)
                if msg is None:
                    continue
                if msg.error():
                    logger.error(f"Consumer error: {msg.error()}")
                    continue

                try:
                    payload = json.loads(msg.value().decode("utf-8"))
                    message_dict = {
                        "topic": msg.topic(),
                        "key": msg.key().decode("utf-8") if msg.key() else None,
                        "value": payload,
                    }
                    # Handler returns True if successful and commit should proceed
                    success = handler(message_dict)
                    if success:
                        self.consumer.commit(msg, asynchronous=False)
                except Exception as e:
                    logger.exception(f"Unhandled error in message handler: {e}")
                    # Do not commit; Kafka will redeliver according to policy

                iterations += 1
        finally:
            self.consumer.close()

    def stop(self) -> None:
        self.running = False


class InMemoryConsumer(MessageConsumer):
    """Polls or consumes from InMemoryMessageBus for fast, deterministic testing."""

    def __init__(self, bus: Any, topics: list[str]) -> None:
        self.bus = bus
        self.topics = topics
        self.running = False

    def run(
        self, handler: Callable[[dict[str, Any]], bool], max_iterations: int | None = None
    ) -> None:
        self.running = True
        iterations = 0
        while self.running:
            if max_iterations is not None and iterations >= max_iterations:
                break

            processed_any = False
            for topic in self.topics:
                messages = list(self.bus.topics.get(topic, []))
                for msg in messages:
                    if max_iterations is not None and iterations >= max_iterations:
                        break
                    try:
                        success = handler(msg)
                        if success:
                            # In-memory offset simulation: remove processed message
                            if msg in self.bus.topics[topic]:
                                self.bus.topics[topic].remove(msg)
                    except Exception as e:
                        logger.exception(f"[InMemoryConsumer] Handler failed: {e}")
                    iterations += 1
                    processed_any = True

            if not processed_any:
                time.sleep(0.05)

    def stop(self) -> None:
        self.running = False
