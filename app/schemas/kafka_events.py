"""Kafka event envelopes and schema definitions."""

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class KafkaEventEnvelope(BaseModel):
    """
    Standard event envelope for all Kafka topics.
    Provides uniform tracing, event typing, and at-least-once deduplication IDs.
    """

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: str  # e.g., "order.created", "payment.succeeded", "payment.failed"
    timestamp: str = Field(default_factory=utc_now_iso)
    correlation_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    payload: dict[str, Any]


class OrderCreatedPayload(BaseModel):
    order_id: str
    user_id: str
    event_id: str
    tier_id: str
    hold_id: str
    quantity: int
    unit_price_cents: int
    total_cents: int
    idempotency_key: str | None = None


class PaymentProcessedPayload(BaseModel):
    order_id: str
    hold_id: str
    tier_id: str
    user_id: str
    quantity: int
    total_cents: int
    success: bool
    failure_reason: str | None = None
