"""Chaos & Operations tests for Stage S5: Redis FLUSHALL recovery, DLQ replay, and AuditLog."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.models import (
    AuditLog,
    DeadLetter,
    Event,
    EventStatus,
    Order,
    OrderStatus,
    TicketTier,
    User,
    UserRole,
)
from app.kafka.dlq import send_to_dlq
from app.kafka.producer import InMemoryMessageBus, set_producer
from scripts.check_invariant import check_inventory_invariant


def _seed_admin_and_event(db: Session, redis_client: Any):
    admin = User(
        id=uuid.uuid4(),
        email=f"admin_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.ADMIN,
    )
    customer = User(
        id=uuid.uuid4(),
        email=f"cust_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.CUSTOMER,
    )
    db.add_all([admin, customer])
    db.flush()

    now = datetime.now(UTC)
    ev = Event(
        id=uuid.uuid4(),
        organizer_id=admin.id,
        name="Chaos Concert",
        venue="Stadium",
        starts_at=now + timedelta(days=10),
        sale_starts_at=now - timedelta(hours=1),
        sale_ends_at=now + timedelta(days=5),
        status=EventStatus.ON_SALE,
    )
    db.add(ev)
    db.flush()

    tier = TicketTier(
        id=uuid.uuid4(),
        event_id=ev.id,
        name="GA",
        total_quantity=20,
        base_price_cents=5000,
    )
    db.add(tier)
    db.flush()

    # 5 confirmed tickets in Postgres
    order = Order(
        id=uuid.uuid4(),
        user_id=customer.id,
        event_id=ev.id,
        tier_id=tier.id,
        quantity=5,
        unit_price_cents=5000,
        total_cents=25000,
        status=OrderStatus.CONFIRMED,
    )
    db.add(order)
    db.commit()

    redis_client.set(f"stock:{tier.id}", 15)
    return admin, ev, tier


def test_redis_flushall_recovery_via_reconciler(
    client: TestClient, db_session: Session, redis_client: Any
):
    admin, _, tier = _seed_admin_and_event(db_session, redis_client)
    admin_token = create_access_token(str(admin.id), "admin")

    # Simulate catastrophic Redis memory loss
    redis_client.flushall()
    assert redis_client.get(f"stock:{tier.id}") is None

    # Admin triggers reconciliation
    resp = client.post(
        "/admin/reconcile",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["corrections"]) == 1
    assert body["corrections"][0]["new_stock"] == 15
    assert body["invariant"][0]["status"] == "PASS"

    # Invariant passes after recovery
    assert int(redis_client.get(f"stock:{tier.id}")) == 15
    assert check_inventory_invariant(db_session, redis_client, tier.id) is True


def test_dlq_capture_and_admin_replay(client: TestClient, db_session: Session, redis_client: Any):
    admin, _, _ = _seed_admin_and_event(db_session, redis_client)
    admin_token = create_access_token(str(admin.id), "admin")
    bus = InMemoryMessageBus()
    set_producer(bus)

    record = send_to_dlq(
        db=db_session,
        producer=bus,
        original_topic="order.created",
        message_key="ord-123",
        payload={"event_id": "dead-1", "payload": {"order_id": "ord-123"}},
        error=RuntimeError("Transient DB timeout"),
        attempts=3,
    )
    assert len(bus.topics["dlq.order.created"]) == 1

    # List DLQ
    list_resp = client.get("/admin/dlq", headers={"Authorization": f"Bearer {admin_token}"})
    assert list_resp.status_code == 200
    assert len(list_resp.json()["items"]) == 1

    # Replay DLQ entry
    replay_resp = client.post(
        f"/admin/dlq/{record.id}/replay",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert replay_resp.status_code == 200
    assert replay_resp.json()["replayed_at"] is not None
    assert len(bus.topics["order.created"]) == 1

    db_session.expire_all()
    refreshed = db_session.get(DeadLetter, record.id)
    assert refreshed.replayed_at is not None


def test_admin_increase_tier_quantity_and_audit_log(
    client: TestClient, db_session: Session, redis_client: Any
):
    admin, _, tier = _seed_admin_and_event(db_session, redis_client)
    admin_token = create_access_token(str(admin.id), "admin")

    resp = client.post(
        f"/admin/tiers/{tier.id}/increase-quantity",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"additional_quantity": 10},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["old_quantity"] == 20
    assert data["new_quantity"] == 30
    assert data["redis_stock"] == 25
    db_session.expire_all()
    assert check_inventory_invariant(db_session, redis_client, tier.id) is True

    audit = db_session.execute(
        select(AuditLog).where(AuditLog.target_id == str(tier.id))
    ).scalar_one_or_none()
    assert audit is not None
    assert audit.action == "tier.increase_quantity"
