"""Tests for Stage S6: EventScheduler, organizer stats, GET /orders, and CrowdSimulator."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.models import Event, EventStatus, Order, OrderStatus, TicketTier, User, UserRole
from app.kafka.producer import InMemoryMessageBus, set_producer
from scripts.check_invariant import check_inventory_invariant
from tests.conftest import TestingSessionLocal
from workers.crowd_simulator import start_simulation
from workers.scheduler import EventScheduler


def test_scheduler_conditional_transitions_idempotent(db_session: Session):
    org = User(
        id=uuid.uuid4(),
        email=f"sched_org_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.ORGANIZER,
    )
    db_session.add(org)
    db_session.flush()

    now = datetime.now(UTC)
    ev = Event(
        id=uuid.uuid4(),
        organizer_id=org.id,
        name="Scheduled Show",
        venue="Arena",
        starts_at=now + timedelta(days=2),
        sale_starts_at=now - timedelta(seconds=5),
        sale_ends_at=now + timedelta(hours=2),
        status=EventStatus.SCHEDULED,
    )
    db_session.add(ev)
    db_session.commit()
    ev_id = ev.id

    scheduler = EventScheduler(db_session_factory=lambda: db_session)
    opened, ended = scheduler.tick(db_session, now=now)
    assert opened == 1
    assert ended == 0

    # Running again immediately is a no-op
    opened2, ended2 = scheduler.tick(db_session, now=now)
    assert opened2 == 0
    assert ended2 == 0

    # Advance past sale_ends_at -> ended
    opened3, ended3 = scheduler.tick(db_session, now=now + timedelta(hours=3))
    assert opened3 == 0
    assert ended3 == 1
    db_session.expire_all()
    assert db_session.get(Event, ev_id).status == EventStatus.ENDED


def test_orders_list_and_organizer_stats_api(
    client: TestClient, db_session: Session, redis_client: Any
):
    org = User(
        id=uuid.uuid4(),
        email=f"org_stat_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.ORGANIZER,
    )
    cust = User(
        id=uuid.uuid4(),
        email=f"cust_ord_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.CUSTOMER,
    )
    db_session.add_all([org, cust])
    db_session.flush()

    now = datetime.now(UTC)
    ev = Event(
        id=uuid.uuid4(),
        organizer_id=org.id,
        name="Stats Show",
        venue="Club",
        starts_at=now + timedelta(days=3),
        sale_starts_at=now - timedelta(hours=1),
        sale_ends_at=now + timedelta(days=2),
        status=EventStatus.ON_SALE,
    )
    db_session.add(ev)
    db_session.flush()

    tier = TicketTier(
        id=uuid.uuid4(),
        event_id=ev.id,
        name="Floor",
        total_quantity=25,
        base_price_cents=4000,
    )
    db_session.add(tier)
    db_session.flush()

    order = Order(
        id=uuid.uuid4(),
        user_id=cust.id,
        event_id=ev.id,
        tier_id=tier.id,
        quantity=3,
        unit_price_cents=4000,
        total_cents=12000,
        status=OrderStatus.CONFIRMED,
    )
    db_session.add(order)
    db_session.commit()
    redis_client.set(f"stock:{tier.id}", 22)

    cust_tok = create_access_token(str(cust.id), "customer")
    org_tok = create_access_token(str(org.id), "organizer")

    orders_resp = client.get("/orders", headers={"Authorization": f"Bearer {cust_tok}"})
    assert orders_resp.status_code == 200
    assert len(orders_resp.json()["items"]) == 1

    stats_resp = client.get(
        f"/organizer/events/{ev.id}/stats",
        headers={"Authorization": f"Bearer {org_tok}"},
    )
    assert stats_resp.status_code == 200
    s = stats_resp.json()
    assert s["sold"] == 3
    assert s["available"] == 22
    assert s["revenue_cents"] == 12000


def test_crowd_simulator_50_bots_zero_oversell(db_session: Session, redis_client: Any):
    bus = InMemoryMessageBus()
    set_producer(bus)

    org = User(
        id=uuid.uuid4(),
        email=f"sim_org_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        role=UserRole.ORGANIZER,
    )
    db_session.add(org)
    db_session.flush()

    now = datetime.now(UTC)
    ev = Event(
        id=uuid.uuid4(),
        organizer_id=org.id,
        name="50 Bot Drop",
        venue="Stadium",
        starts_at=now + timedelta(days=5),
        sale_starts_at=now - timedelta(hours=1),
        sale_ends_at=now + timedelta(days=4),
        status=EventStatus.ON_SALE,
        waiting_room_enabled=True,
    )
    db_session.add(ev)
    db_session.flush()

    tier = TicketTier(
        id=uuid.uuid4(),
        event_id=ev.id,
        name="Pit",
        total_quantity=10,
        base_price_cents=8000,
    )
    db_session.add(tier)
    db_session.commit()

    tier_id = tier.id
    ev_id = ev.id
    redis_client.set(f"stock:{tier_id}", 10)
    redis_client.hset(
        f"pricing:{tier_id}",
        mapping={"multiplier": "1.0", "price_cents": "8000", "computed_at": "0"},
    )

    state = start_simulation(
        event_id=ev_id,
        bot_count=50,
        join_spread_seconds=0.0,
        payment_failure_rate_override=0.2,
        db_session_factory=TestingSessionLocal,
        redis_client=redis_client,
        background=False,
    )

    assert state.status == "completed"
    assert state.oversold == 0
    assert state.confirmed <= 10
    assert check_inventory_invariant(db_session, redis_client, tier_id) is True
