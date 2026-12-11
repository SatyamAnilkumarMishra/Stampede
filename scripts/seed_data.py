"""Seed sample users, an on-sale event, and Redis stock/pricing keys for local demos."""

import uuid
from datetime import UTC, datetime, timedelta

from app.core.security import hash_password
from app.db.models import Event, EventStatus, TicketTier, User, UserRole
from app.db.session import get_session_local
from app.redis.client import get_redis_client


def seed() -> None:
    session_factory = get_session_local()
    redis_client = get_redis_client()

    with session_factory() as db:
        admin = db.query(User).filter(User.email == "admin@stampede.local").first()
        if not admin:
            admin = User(
                id=uuid.uuid4(),
                email="admin@stampede.local",
                password_hash=hash_password("AdminPass123!"),
                role=UserRole.ADMIN,
            )
            db.add(admin)

        organizer = db.query(User).filter(User.email == "organizer@stampede.local").first()
        if not organizer:
            organizer = User(
                id=uuid.uuid4(),
                email="organizer@stampede.local",
                password_hash=hash_password("OrgPass123!"),
                role=UserRole.ORGANIZER,
            )
            db.add(organizer)

        customer = db.query(User).filter(User.email == "customer@stampede.local").first()
        if not customer:
            customer = User(
                id=uuid.uuid4(),
                email="customer@stampede.local",
                password_hash=hash_password("CustPass123!"),
                role=UserRole.CUSTOMER,
            )
            db.add(customer)

        db.flush()

        existing_event = db.query(Event).filter(Event.name == "Stampede Launch Drop").first()
        if not existing_event:
            now = datetime.now(UTC)
            ev = Event(
                id=uuid.uuid4(),
                organizer_id=organizer.id,
                name="Stampede Launch Drop",
                description="20-ticket flash drop for concurrency & simulator demos.",
                venue="Metropolis Arena",
                starts_at=now + timedelta(days=14),
                sale_starts_at=now - timedelta(minutes=5),
                sale_ends_at=now + timedelta(days=7),
                status=EventStatus.ON_SALE,
                waiting_room_enabled=True,
                waiting_room_admit_per_second=15,
                per_user_ticket_limit=4,
                hold_ttl_seconds=300,
            )
            db.add(ev)
            db.flush()

            tier = TicketTier(
                id=uuid.uuid4(),
                event_id=ev.id,
                name="Floor VIP",
                total_quantity=20,
                base_price_cents=10000,
                min_multiplier=1.0,
                max_multiplier=2.5,
                pricing_enabled=True,
            )
            db.add(tier)
            db.commit()

            if redis_client is not None:
                redis_client.set(f"stock:{tier.id}", tier.total_quantity)
                redis_client.hset(
                    f"pricing:{tier.id}",
                    mapping={
                        "multiplier": "1.0",
                        "price_cents": str(tier.base_price_cents),
                        "computed_at": str(int(now.timestamp())),
                    },
                )
            print(f"Seeded event={ev.id} tier={tier.id} (20 tickets)")
        else:
            db.commit()
            print("Seed data already exists.")


if __name__ == "__main__":
    seed()
