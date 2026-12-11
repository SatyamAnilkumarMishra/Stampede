"""Order service handling idempotent checkout, outbox generation, and status lookups."""

import logging
import time
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.exceptions import (
    BadRequestException,
    ConflictException,
    NotFoundException,
)
from app.db.models import Order, OrderStatus, OutboxEvent
from app.redis.client import get_redis
from app.redis.scripts.loader import run_script
from app.schemas.kafka_events import KafkaEventEnvelope, OrderCreatedPayload

logger = logging.getLogger(__name__)


class OrderService:
    def __init__(self, db: Session, redis_client: Any = None) -> None:
        self.db = db
        self.redis = redis_client or get_redis()
        self.settings = get_settings()

    def start_checkout(
        self,
        hold_id: uuid.UUID,
        user_id: uuid.UUID,
        idempotency_key: str,
    ) -> Order:
        """
        Idempotent checkout initiation:
        1. Checks DB for existing order by (user_id, idempotency_key); returns cached if found.
        2. Executes start_checkout.lua in Redis to transition hold state to 'checkout_started'
           and add CHECKOUT_GRACE_SECONDS to the TTL in holds_expiry.
        3. Creates Order with status PENDING_PAYMENT in Postgres.
        4. In the SAME database transaction, creates an OutboxEvent row with topic 'order.created'.
        5. Commits atomically.
        """
        # 1. Check idempotency in DB
        existing_order = self.db.execute(
            select(Order).where(
                Order.user_id == user_id,
                Order.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()

        if existing_order:
            logger.info(
                f"Returning cached order {existing_order.id} for idempotency key {idempotency_key}"
            )
            return existing_order

        # Also check if hold_id already has an order
        existing_hold_order = self.db.execute(
            select(Order).where(Order.hold_id == hold_id)
        ).scalar_one_or_none()
        if existing_hold_order:
            if existing_hold_order.user_id != user_id:
                raise ConflictException("Hold belongs to another user")
            return existing_hold_order

        # 2. Redis atomic state transition via Lua
        current_time = int(time.time())
        grace_seconds = self.settings.CHECKOUT_GRACE_SECONDS

        keys = [
            f"hold:{hold_id}",
            "holds_expiry",
        ]
        args = [
            str(hold_id),
            str(grace_seconds),
            str(current_time),
        ]

        result = run_script(self.redis, "start_checkout", keys, args)
        if not result or result[0] != "OK":
            reason = result[1] if result and len(result) > 1 else "UNKNOWN"
            if reason == "HOLD_NOT_FOUND":
                raise NotFoundException(f"Active hold {hold_id} not found or expired")
            elif reason == "HOLD_INVALID_STATUS":
                raise ConflictException(f"Hold {hold_id} is in an invalid state for checkout")
            raise BadRequestException(f"Failed to start checkout: {reason}")

        event_id_str = result[1]
        tier_id_str = result[2]
        hold_user_id_str = result[3]
        qty_str = result[4]
        locked_price_cents_str = result[5]

        # Verify hold belongs to the requesting user
        if str(user_id) != hold_user_id_str:
            raise ConflictException("Hold belongs to a different user")

        quantity = int(qty_str)
        unit_price_cents = int(locked_price_cents_str)
        total_cents = quantity * unit_price_cents

        order_id = uuid.uuid4()

        # 3. Create Order
        order = Order(
            id=order_id,
            user_id=user_id,
            event_id=uuid.UUID(event_id_str),
            tier_id=uuid.UUID(tier_id_str),
            hold_id=hold_id,
            quantity=quantity,
            unit_price_cents=unit_price_cents,
            total_cents=total_cents,
            status=OrderStatus.PENDING_PAYMENT,
            idempotency_key=idempotency_key,
        )
        self.db.add(order)

        # 4. Create OutboxEvent in the SAME transaction
        envelope = KafkaEventEnvelope(
            event_type="order.created",
            correlation_id=str(order_id),
            payload=OrderCreatedPayload(
                order_id=str(order_id),
                user_id=str(user_id),
                event_id=event_id_str,
                tier_id=tier_id_str,
                hold_id=str(hold_id),
                quantity=quantity,
                unit_price_cents=unit_price_cents,
                total_cents=total_cents,
                idempotency_key=idempotency_key,
            ).model_dump(),
        )

        outbox_entry = OutboxEvent(
            topic="order.created",
            message_key=str(order_id),
            payload=envelope.model_dump(),
            headers={"event_type": "order.created", "correlation_id": str(order_id)},
        )
        self.db.add(outbox_entry)

        # 5. Commit atomically
        self.db.commit()
        self.db.refresh(order)
        logger.info(f"Created order {order.id} and outbox event {outbox_entry.id} atomically")
        return order

    def get_order(self, order_id: uuid.UUID, user_id: uuid.UUID) -> Order:
        order = self.db.execute(select(Order).where(Order.id == order_id)).scalar_one_or_none()
        if not order:
            raise NotFoundException("Order not found")
        if order.user_id != user_id:
            raise ConflictException("Forbidden: cannot view orders of another user")
        return order
