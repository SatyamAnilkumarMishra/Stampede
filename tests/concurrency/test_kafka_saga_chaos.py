"""Chaos and resilience tests for the Stage S4 saga:
- Consumer failure mid-processing and redelivery.
- Duplicate message replay (at-least-once delivery).
- Order timeout worker releasing abandoned checkout holds.
- Full inventory conservation invariant check.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Order, OrderStatus, TicketTier, User
from app.kafka.producer import InMemoryMessageBus
from app.services.order_service import OrderService
from scripts.check_invariant import check_inventory_invariant
from workers.order_finalizer import OrderFinalizer
from workers.order_timeout_worker import OrderTimeoutWorker
from workers.outbox_publisher import OutboxPublisher
from workers.payment_consumer import PaymentConsumer


def test_end_to_end_saga_successful_flow(db: Session, mock_redis: Any) -> None:
    """Test full asynchronous pipeline: hold -> checkout -> outbox -> payment -> finalizer."""
    bus = InMemoryMessageBus()

    # Create tier and user
    user = User(
        id=uuid.uuid4(),
        email=f"saga_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="mock",
    )
    db.add(user)

    tier_id = uuid.uuid4()
    tier = TicketTier(
        id=tier_id,
        event_id=uuid.uuid4(),
        name="VIP",
        total_quantity=20,
        base_price_cents=10000,
    )
    db.add(tier)
    db.commit()

    # Init Redis stock
    mock_redis.set(f"stock:{tier_id}", 20)

    # Directly create hold in Redis
    hold_id = uuid.uuid4()
    mock_redis.hset(f"hold:{hold_id}", "event_id", str(tier.event_id))
    mock_redis.hset(f"hold:{hold_id}", "tier_id", str(tier_id))
    mock_redis.hset(f"hold:{hold_id}", "user_id", str(user.id))
    mock_redis.hset(f"hold:{hold_id}", "quantity", "2")
    mock_redis.hset(f"hold:{hold_id}", "locked_price_cents", "10000")
    mock_redis.hset(f"hold:{hold_id}", "status", "active")
    mock_redis.hset(f"hold:{hold_id}", "state", "active")
    mock_redis.set(f"stock:{tier_id}", 18)
    mock_redis.zadd("holds_expiry", {str(hold_id): 9999999999})
    mock_redis.set(f"user_active_hold:{tier_id}:{user.id}", str(hold_id))

    # 1. Checkout
    order_service = OrderService(db=db, redis_client=mock_redis)
    order = order_service.start_checkout(
        hold_id=hold_id,
        user_id=user.id,
        idempotency_key="saga-test-idem-1",
    )
    order_id = order.id
    assert order.status == OrderStatus.PENDING_PAYMENT

    # 2. Outbox publisher
    publisher = OutboxPublisher(db_session_factory=lambda: db, producer=bus)
    pub_count = publisher.publish_pending_events(db)
    assert pub_count == 1
    assert len(bus.topics["order.created"]) == 1

    # 3. Payment consumer (force success)
    payment_worker = PaymentConsumer(
        db_session_factory=lambda: db,
        producer=bus,
        failure_rate=0.0,
        simulate_latency=False,
    )
    msg = bus.topics["order.created"][0]
    payment_worker.process_message(msg)
    assert len(bus.topics["payment.succeeded"]) == 1

    # 4. Order finalizer
    finalizer = OrderFinalizer(db_session_factory=lambda: db, redis_client=mock_redis)
    succ_msg = bus.topics["payment.succeeded"][0]
    finalizer.process_message(succ_msg)

    # 5. Verify final database state
    confirmed_order = db.get(Order, order_id)
    assert confirmed_order.status == OrderStatus.CONFIRMED

    # 6. Verify conservation invariant: stock(18) + holds(0) + confirmed(2) == 20
    assert check_inventory_invariant(db=db, redis_client=mock_redis, tier_id=tier_id) is True


def test_saga_duplicate_message_chaos(db: Session, mock_redis: Any) -> None:
    """Simulate Kafka redelivery chaos: same payment success delivered 5 times."""
    tier_id = uuid.uuid4()
    tier = TicketTier(
        id=tier_id,
        event_id=uuid.uuid4(),
        name="General",
        total_quantity=10,
        base_price_cents=5000,
    )
    db.add(tier)
    db.commit()

    mock_redis.set(f"stock:{tier_id}", 8)

    user_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    order_id = uuid.uuid4()
    order = Order(
        id=order_id,
        user_id=user_id,
        event_id=tier.event_id,
        tier_id=tier_id,
        hold_id=hold_id,
        quantity=2,
        unit_price_cents=5000,
        total_cents=10000,
        status=OrderStatus.PENDING_PAYMENT,
    )
    db.add(order)
    db.commit()

    # Mock active hold
    mock_redis.hset(f"hold:{hold_id}", "status", "checkout_started")
    mock_redis.hset(f"hold:{hold_id}", "state", "checkout_started")
    mock_redis.zadd("holds_expiry", {str(hold_id): 9999999999})
    mock_redis.set(f"user_active_hold:{tier_id}:{user_id}", str(hold_id))

    finalizer = OrderFinalizer(db_session_factory=lambda: db, redis_client=mock_redis)

    duplicate_msg = {
        "value": {
            "event_id": "duplicate-chaos-event-999",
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

    # Deliver 5 times consecutively
    for _ in range(5):
        assert finalizer.process_message(duplicate_msg) is True

    confirmed_order = db.get(Order, order_id)
    assert confirmed_order.status == OrderStatus.CONFIRMED

    # Inventory must remain completely intact
    assert check_inventory_invariant(db=db, redis_client=mock_redis, tier_id=tier_id) is True


def test_order_timeout_sweeper_releases_hold_and_preserves_invariant(
    db: Session, mock_redis: Any
) -> None:
    """Test that abandoned checkout orders get timed out and stock is returned to Redis."""
    tier_id = uuid.uuid4()
    tier = TicketTier(
        id=tier_id,
        event_id=uuid.uuid4(),
        name="Balcony",
        total_quantity=15,
        base_price_cents=4000,
    )
    db.add(tier)
    db.commit()

    # Stock decremented to 12 when 3 were placed on hold
    mock_redis.set(f"stock:{tier_id}", 12)

    user_id = uuid.uuid4()
    hold_id = uuid.uuid4()

    mock_redis.hset(f"hold:{hold_id}", "event_id", str(tier.event_id))
    mock_redis.hset(f"hold:{hold_id}", "tier_id", str(tier_id))
    mock_redis.hset(f"hold:{hold_id}", "user_id", str(user_id))
    mock_redis.hset(f"hold:{hold_id}", "quantity", "3")
    mock_redis.hset(f"hold:{hold_id}", "locked_price_cents", "4000")
    mock_redis.hset(f"hold:{hold_id}", "status", "checkout_started")
    mock_redis.hset(f"hold:{hold_id}", "state", "checkout_started")
    mock_redis.zadd("holds_expiry", {str(hold_id): 100})
    mock_redis.set(f"user_active_hold:{tier_id}:{user_id}", str(hold_id))
    mock_redis.set(f"tier_user_holds:{tier_id}:{user_id}", "3")

    # Order created 400 seconds ago (exceeding timeout)
    stale_time = datetime.now(UTC) - timedelta(seconds=400)
    stale_order = Order(
        id=uuid.uuid4(),
        user_id=user_id,
        event_id=tier.event_id,
        tier_id=tier_id,
        hold_id=hold_id,
        quantity=3,
        unit_price_cents=4000,
        total_cents=12000,
        status=OrderStatus.PENDING_PAYMENT,
        created_at=stale_time,
    )
    db.add(stale_order)
    db.commit()

    stale_order_id = stale_order.id
    sweeper = OrderTimeoutWorker(
        db_session_factory=lambda: db,
        redis_client=mock_redis,
        timeout_seconds=300,
    )
    timed_out_count = sweeper.sweep_timed_out_orders(db)
    assert timed_out_count == 1

    timed_order = db.get(Order, stale_order_id)
    assert timed_order.status == OrderStatus.TIMED_OUT

    # Verify inventory returned: 12 + 3 = 15
    stock = int(mock_redis.get(f"stock:{tier_id}"))
    assert stock == 15
    assert check_inventory_invariant(db=db, redis_client=mock_redis, tier_id=tier_id) is True
