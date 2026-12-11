"""Kafka producer and consumer abstractions supporting Kafka and in-memory test bus."""

import json
import logging
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)


class MessageProducer(ABC):
    @abstractmethod
    def produce(
        self,
        topic: str,
        key: str,
        value: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> None:
        """Produce a message to the broker."""
        pass

    @abstractmethod
    def flush(self, timeout: float = 5.0) -> int:
        """Flush pending messages."""
        pass


class InMemoryMessageBus(MessageProducer):
    """
    In-memory message bus for deterministic, zero-infrastructure unit and chaos testing.
    Records all published messages by topic and enables synchronous consumer triggering.
    """

    def __init__(self) -> None:
        self.topics: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.subscribers: dict[str, list[Callable[[dict[str, Any]], None]]] = defaultdict(list)

    def produce(
        self,
        topic: str,
        key: str,
        value: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> None:
        msg = {
            "topic": topic,
            "key": key,
            "value": value,
            "headers": headers or {},
        }
        self.topics[topic].append(msg)
        logger.debug(f"[InMemoryBus] Produced to {topic} (key={key})")

        # Notify direct subscribers if registered
        for callback in self.subscribers.get(topic, []):
            try:
                callback(msg)
            except Exception as e:
                logger.error(f"[InMemoryBus] Subscriber error on topic {topic}: {e}")

    def flush(self, timeout: float = 5.0) -> int:
        return 0

    def subscribe(self, topic: str, callback: Callable[[dict[str, Any]], None]) -> None:
        self.subscribers[topic].append(callback)

    def clear(self) -> None:
        self.topics.clear()
        self.subscribers.clear()


class ConfluentKafkaProducer(MessageProducer):
    """Production-grade Confluent Kafka producer."""

    def __init__(self, bootstrap_servers: str) -> None:
        from confluent_kafka import Producer

        self.producer = Producer(
            {
                "bootstrap.servers": bootstrap_servers,
                "client.id": "stampede-producer",
                "acks": "all",  # Strongest durability
                "retries": 5,
                "enable.idempotence": True,
            }
        )

    def produce(
        self,
        topic: str,
        key: str,
        value: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> None:
        val_bytes = json.dumps(value).encode("utf-8")
        key_bytes = key.encode("utf-8") if key else None
        header_list = [(k, v.encode("utf-8")) for k, v in headers.items()] if headers else None

        def delivery_callback(err: Any, msg: Any) -> None:
            if err:
                logger.error(f"Message delivery failed: {err}")

        self.producer.produce(
            topic=topic,
            key=key_bytes,
            value=val_bytes,
            headers=header_list,
            on_delivery=delivery_callback,
        )
        self.producer.poll(0)

    def flush(self, timeout: float = 5.0) -> int:
        return self.producer.flush(timeout)


_global_producer: MessageProducer | None = None


def get_producer() -> MessageProducer:
    """Get or initialize the appropriate message producer based on APP_ENV."""
    global _global_producer
    if _global_producer is not None:
        return _global_producer

    settings = get_settings()
    if settings.APP_ENV == "test":
        _global_producer = InMemoryMessageBus()
    else:
        try:
            _global_producer = ConfluentKafkaProducer(settings.KAFKA_BOOTSTRAP_SERVERS)
        except Exception as e:
            logger.warning(
                f"Could not connect to Kafka broker at {settings.KAFKA_BOOTSTRAP_SERVERS}: {e}. "
                "Falling back to InMemoryMessageBus."
            )
            _global_producer = InMemoryMessageBus()

    return _global_producer


def set_producer(producer: MessageProducer) -> None:
    """Override producer instance (useful for test fixtures)."""
    global _global_producer
    _global_producer = producer
