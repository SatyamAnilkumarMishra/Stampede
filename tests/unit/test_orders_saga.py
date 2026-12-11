"""Unit tests for Stage S4: Checkout, Outbox, and Consumers."""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundException
from app.db.models import Order, OrderStatus, OutboxEvent, ProcessedEvent
from app.kafka.producer import InMemoryMessageBus
from app.services.order_service import OrderService
from workers.order_finalizer import OrderFinalizer
from workers.outbox_publisher import OutboxPublisher


def create_mock_hold(
    redis_client: Any,
    user_id: uuid.UUID,
    event_id: uuid.UUID,
    tier_id: uuid.UUID,
    hold_id: uuid.UUID,
    quantity: int = 2,
    price: int = 5000,
) -> None:
    hold_key = f"hold:{hold_id}"
    redis_client.hset(hold_key, "event_id", str(event_id))
    redis_client.hset(hold_key, "tier_id", str(tier_id))
    redis_client.hset(hold_key, "user_id", str(user_id))
    redis_client.hset(hold_key, "quantity", str(quantity))
    redis_client.hset(hold_key, "locked_price_cents", str(price))
    redis_client.hset(hold_key, "status", "active")
    redis_client.hset(hold_key, "state", "active")
    redis_client.zadd("holds_expiry", {str(hold_id): 9999999999})
    redis_client.set(f"user_active_hold:{tier_id}:{user_id}", str(hold_id))


def test_checkout_creates_order_and_outbox_atomically(db: Session, mock_redis: Any) -> None:
    user_id = uuid.uuid4()
    event_id = uuid.uuid4()
    tier_id = uuid.uuid4()
    hold_id = uuid.uuid4()

    create_mock_hold(mock_redis, user_id, event_id, tier_id, hold_id, quantity=2, price=7500)

    service = OrderService(db=db, redis_client=mock_redis)
    order = service.start_checkout(
        hold_id=hold_id,
        user_id=user_id,
        idempotency_key="idem-key-101",
    )

    assert order.status == OrderStatus.PENDING_PAYMENT
    assert order.quantity == 2
    assert order.unit_price_cents == 7500
    assert order.total_cents == 15000

    # Verify hold status in Redis transitioned to 'checkout_started'
    hold_status = mock_redis.hget(f"hold:{hold_id}", "status")
    if isinstance(hold_status, bytes):
        hold_status = hold_status.decode()
    assert hold_status == "checkout_started"

    # Verify OutboxEvent inserted in DB
    outbox = db.execute(
        select(OutboxEvent).where(OutboxEvent.message_key == str(order.id))
    ).scalar_one_or_none()
    assert outbox is not None
    assert outbox.topic == "order.created"
    assert outbox.published_at is None
    assert outbox.payload["payload"]["order_id"] == str(order.id)


def test_checkout_idempotency_cached_order(db: Session, mock_redis: Any) -> None:
    user_id = uuid.uuid4()
    event_id = uuid.uuid4()
    tier_id = uuid.uuid4()
    hold_id = uuid.uuid4()

    create_mock_hold(mock_redis, user_id, event_id, tier_id, hold_id)

    service = OrderService(db=db, redis_client=mock_redis)
    order1 = service.start_checkout(hold_id=hold_id, user_id=user_id, idempotency_key="same-key")
    order2 = service.start_checkout(hold_id=hold_id, user_id=user_id, idempotency_key="same-key")

    assert order1.id == order2.id

    # Verify outbox has only one entry
    outbox_entries = (
        db.execute(select(OutboxEvent).where(OutboxEvent.message_key == str(order1.id)))
        .scalars()
        .all()
    )
    assert len(outbox_entries) == 1


def test_checkout_fails_on_missing_or_stale_hold(db: Session, mock_redis: Any) -> None:
    service = OrderService(db=db, redis_client=mock_redis)
    with pytest.raises(NotFoundException):
        service.start_checkout(
            hold_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            idempotency_key="nonexistent-hold",
        )


def test_outbox_publisher_publishes_to_bus(db: Session) -> None:
    bus = InMemoryMessageBus()
    outbox_entry = OutboxEvent(
        topic="order.created",
        message_key="test-key-1",
        payload={"event_id": "e1", "event_type": "order.created", "payload": {"foo": "bar"}},
    )
    db.add(outbox_entry)
    db.commit()

    publisher = OutboxPublisher(
        db_session_factory=lambda: db,
        producer=bus,
        poll_interval=0.01,
    )
    published = publisher.publish_pending_events(db)
    assert published == 1

    # Verify message received on bus
    messages = bus.topics.get("order.created", [])
    assert len(messages) == 1
    assert messages[0]["key"] == "test-key-1"

    # Verify published_at updated
    db.refresh(outbox_entry)
    assert outbox_entry.published_at is not None


def test_order_finalizer_success_and_deduplication(db: Session, mock_redis: Any) -> None:
    user_id = uuid.uuid4()
    event_id = uuid.uuid4()
    tier_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    order_id = uuid.uuid4()

    create_mock_hold(mock_redis, user_id, event_id, tier_id, hold_id)

    order = Order(
        id=order_id,
        user_id=user_id,
        event_id=event_id,
        tier_id=tier_id,
        hold_id=hold_id,
        quantity=2,
        unit_price_cents=5000,
        total_cents=10000,
        status=OrderStatus.PENDING_PAYMENT,
    )
    db.add(order)
    db.commit()

    finalizer = OrderFinalizer(
        db_session_factory=lambda: db,
        redis_client=mock_redis,
    )

    msg = {
        "value": {
            "event_id": "evt-succ-1",
            "event_type": "payment.succeeded",
            "payload": {
                "order_id": str(order_id),
                "hold_id": str(hold_id),
                "tier_id": str(tier_id),
                "user_id": str(user_id),
                "quantity": 2,
            },
        }
    }

    # First delivery
    assert finalizer.process_message(msg) is True
    confirmed_order = db.get(Order, order_id)
    assert confirmed_order.status == OrderStatus.CONFIRMED

    # Duplicate delivery with same event_id
    assert finalizer.process_message(msg) is True
    confirmed_order = db.get(Order, order_id)
    assert confirmed_order.status == OrderStatus.CONFIRMED

    # Verify processed_events recorded exactly once
    proc = db.get(ProcessedEvent, ("evt-succ-1", OrderFinalizer.CONSUMER_NAME))
    assert proc is not None


def test_order_finalizer_payment_failed_releases_hold(db: Session, mock_redis: Any) -> None:
    user_id = uuid.uuid4()
    event_id = uuid.uuid4()
    tier_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    order_id = uuid.uuid4()

    mock_redis.set(f"stock:{tier_id}", 8)
    create_mock_hold(mock_redis, user_id, event_id, tier_id, hold_id)

    order = Order(
        id=order_id,
        user_id=user_id,
        event_id=event_id,
        tier_id=tier_id,
        hold_id=hold_id,
        quantity=2,
        unit_price_cents=5000,
        total_cents=10000,
        status=OrderStatus.PENDING_PAYMENT,
    )
    db.add(order)
    db.commit()

    finalizer = OrderFinalizer(
        db_session_factory=lambda: db,
        redis_client=mock_redis,
    )

    msg = {
        "value": {
            "event_id": "evt-fail-1",
            "event_type": "payment.failed",
            "payload": {
                "order_id": str(order_id),
                "hold_id": str(hold_id),
                "tier_id": str(tier_id),
                "user_id": str(user_id),
                "quantity": 2,
                "failure_reason": "Card declined",
            },
        }
    }

    assert finalizer.process_message(msg) is True
    failed_order = db.get(Order, order_id)
    assert failed_order.status == OrderStatus.FAILED
    assert "Card declined" in failed_order.failure_reason

    # Verify stock returned in Redis: 8 + 2 = 10
    stock = int(mock_redis.get(f"stock:{tier_id}"))
    assert stock == 10
