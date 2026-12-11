"""Unit tests for Stage S5: Waitlist auto-promotion and simulated notifications."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.models import (
    Event,
    EventStatus,
    Notification,
    TicketTier,
    User,
    UserRole,
    WaitlistEntry,
    WaitlistStatus,
)
from app.kafka.producer import InMemoryMessageBus
from workers.notification_consumer import NotificationConsumer
from workers.waitlist_promoter import WaitlistPromoter


def _setup_event_and_users(db: Session, redis_client: Any):
    org = User(
        id=uuid.uuid4(),
        email=f"org_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.ORGANIZER,
    )
    u1 = User(
        id=uuid.uuid4(),
        email=f"u1_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.CUSTOMER,
    )
    u2 = User(
        id=uuid.uuid4(),
        email=f"u2_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.CUSTOMER,
    )
    db.add_all([org, u1, u2])
    db.flush()

    now = datetime.now(UTC)
    ev = Event(
        id=uuid.uuid4(),
        organizer_id=org.id,
        name="Sold Out Show",
        venue="Main Hall",
        starts_at=now + timedelta(days=10),
        sale_starts_at=now - timedelta(hours=1),
        sale_ends_at=now + timedelta(days=5),
        status=EventStatus.ON_SALE,
        per_user_ticket_limit=4,
    )
    db.add(ev)
    db.flush()

    tier = TicketTier(
        id=uuid.uuid4(),
        event_id=ev.id,
        name="Floor",
        total_quantity=10,
        base_price_cents=5000,
    )
    db.add(tier)
    db.commit()

    redis_client.set(f"stock:{tier.id}", 0)
    return ev, tier, u1, u2


def test_join_and_leave_waitlist_api(client: TestClient, db_session: Session, redis_client: Any):
    ev, tier, u1, u2 = _setup_event_and_users(db_session, redis_client)
    t1 = create_access_token(str(u1.id), "customer")
    t2 = create_access_token(str(u2.id), "customer")

    r1 = client.post(
        f"/events/{ev.id}/waitlist",
        headers={"Authorization": f"Bearer {t1}"},
        json={"tier_id": str(tier.id), "quantity": 2},
    )
    assert r1.status_code == 201
    assert r1.json()["position"] == 1

    r2 = client.post(
        f"/events/{ev.id}/waitlist",
        headers={"Authorization": f"Bearer {t2}"},
        json={"tier_id": str(tier.id), "quantity": 1},
    )
    assert r2.status_code == 201
    assert r2.json()["position"] == 2

    # Leave waitlist
    d1 = client.delete(
        f"/events/{ev.id}/waitlist",
        headers={"Authorization": f"Bearer {t1}"},
    )
    assert d1.status_code == 204

    entry1 = db_session.get(WaitlistEntry, uuid.UUID(r1.json()["entry_id"]))
    assert entry1.status == WaitlistStatus.CANCELLED


def test_waitlist_promoter_skips_oversized_and_promotes_fitting(
    db_session: Session, redis_client: Any
):
    ev, tier, u1, u2 = _setup_event_and_users(db_session, redis_client)
    bus = InMemoryMessageBus()

    # u1 wants 3 tickets, u2 wants 1 ticket
    e1 = WaitlistEntry(
        user_id=u1.id, event_id=ev.id, tier_id=tier.id, quantity=3, status=WaitlistStatus.WAITING
    )
    e2 = WaitlistEntry(
        user_id=u2.id, event_id=ev.id, tier_id=tier.id, quantity=1, status=WaitlistStatus.WAITING
    )
    db_session.add_all([e1, e2])
    db_session.commit()
    e1_id, e2_id = e1.id, e2.id

    # Only 2 tickets released -> u1 (qty 3) is skipped, u2 (qty 1) is promoted
    tier_id = tier.id
    redis_client.set(f"stock:{tier_id}", 2)
    promoter = WaitlistPromoter(
        db_session_factory=lambda: db_session,
        redis_client=redis_client,
        producer=bus,
    )
    msg = {
        "value": {
            "event_id": "rel-evt-1",
            "event_type": "inventory.released",
            "payload": {"event_id": str(ev.id), "tier_id": str(tier_id), "quantity": 2},
        }
    }
    assert promoter.process_message(msg) is True

    refreshed_e1 = db_session.get(WaitlistEntry, e1_id)
    refreshed_e2 = db_session.get(WaitlistEntry, e2_id)
    assert refreshed_e1.status == WaitlistStatus.WAITING
    assert refreshed_e2.status == WaitlistStatus.PROMOTED
    assert int(redis_client.get(f"stock:{tier_id}")) == 1
    assert len(bus.topics["waitlist.promoted"]) == 1


def test_notification_consumer_deduplication_and_api(
    client: TestClient, db_session: Session, redis_client: Any
):
    _, _, u1, _ = _setup_event_and_users(db_session, redis_client)
    u1_id = u1.id
    t1 = create_access_token(str(u1_id), "customer")

    consumer = NotificationConsumer(db_session_factory=lambda: db_session)
    msg = {
        "value": {
            "event_id": "notif-evt-1",
            "event_type": "order.confirmed",
            "payload": {"user_id": str(u1_id), "order_id": str(uuid.uuid4())},
        }
    }

    # Deliver twice; processed_events must deduplicate
    assert consumer.process_message(msg) is True
    assert consumer.process_message(msg) is True

    rows = (
        db_session.execute(select(Notification).where(Notification.user_id == u1_id))
        .scalars()
        .all()
    )
    assert len(rows) == 1

    resp = client.get("/notifications", headers={"Authorization": f"Bearer {t1}"})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["type"] == "order.confirmed"
