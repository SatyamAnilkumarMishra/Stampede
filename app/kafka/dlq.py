"""Dead-letter queue (DLQ) helper for failed Kafka messages."""

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.metrics import dlq_messages_total
from app.db.models import DeadLetter
from app.kafka.producer import MessageProducer

logger = logging.getLogger(__name__)


def send_to_dlq(
    db: Session,
    producer: MessageProducer,
    original_topic: str,
    message_key: str | None,
    payload: dict[str, Any],
    error: Exception,
    attempts: int = 1,
    headers: dict[str, Any] | None = None,
) -> DeadLetter:
    """
    Publish failed message to `dlq.<original_topic>` with error headers
    and persist a DeadLetter record in Postgres for operator inspection & replay.
    """
    failed_at = datetime.now(UTC)
    error_type = type(error).__name__
    error_message = str(error)

    dlq_headers = dict(headers or {})
    dlq_headers.update(
        {
            "original_topic": original_topic,
            "error_type": error_type,
            "error_message": error_message[:500],
            "attempts": str(attempts),
            "failed_at": failed_at.isoformat(),
        }
    )

    dlq_topic = f"dlq.{original_topic}"
    try:
        producer.produce(
            topic=dlq_topic,
            key=message_key or "",
            value=payload,
            headers={k: str(v) for k, v in dlq_headers.items()},
        )
        producer.flush(timeout=5.0)
    except Exception as pub_err:
        logger.error(f"[DLQ] Failed to publish to {dlq_topic}: {pub_err}")

    record = DeadLetter(
        original_topic=original_topic,
        message_key=message_key,
        payload=payload,
        headers=dlq_headers,
        error_type=error_type,
        error_message=error_message,
        attempts=attempts,
        failed_at=failed_at,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    dlq_messages_total.labels(original_topic=original_topic).inc()
    logger.warning(
        f"[DLQ] Recorded dead letter id={record.id} from topic={original_topic} ({error_type})"
    )
    return record
