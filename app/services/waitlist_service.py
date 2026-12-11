"""Waitlist service: FIFO waitlist registration and cancellation."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import StampedeException
from app.db.models import Event, EventStatus, TicketTier, User, WaitlistEntry, WaitlistStatus
from app.schemas.waitlist import WaitlistJoinResponse


def join_waitlist(
    db: Session,
    redis_client: Any,
    user: User,
    event_id: uuid.UUID,
    tier_id: uuid.UUID,
    quantity: int,
) -> WaitlistJoinResponse:
    """Add user to FIFO waitlist for a tier in Postgres and Redis."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event or event.status not in (EventStatus.ON_SALE, EventStatus.SOLD_OUT):
        raise StampedeException(
            status_code=409,
            code="EVENT_NOT_ON_SALE",
            message="Event is not open for waitlist registration.",
        )

    tier = (
        db.query(TicketTier)
        .filter(TicketTier.id == tier_id, TicketTier.event_id == event_id)
        .first()
    )
    if not tier:
        raise StampedeException(
            status_code=404,
            code="TIER_NOT_FOUND",
            message="Ticket tier not found.",
        )

    if quantity > event.per_user_ticket_limit:
        raise StampedeException(
            status_code=409,
            code="USER_LIMIT_EXCEEDED",
            message=f"Requested quantity exceeds per-user limit ({event.per_user_ticket_limit}).",
        )

    existing = db.execute(
        select(WaitlistEntry).where(
            WaitlistEntry.user_id == user.id,
            WaitlistEntry.tier_id == tier_id,
            WaitlistEntry.status == WaitlistStatus.WAITING,
        )
    ).scalar_one_or_none()

    if existing:
        pos = _get_position(db, tier_id, existing)
        return WaitlistJoinResponse(entry_id=existing.id, position=pos)

    entry = WaitlistEntry(
        user_id=user.id,
        event_id=event_id,
        tier_id=tier_id,
        quantity=quantity,
        status=WaitlistStatus.WAITING,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)

    # Push to Redis FIFO list for fast worker consumption
    redis_client.rpush(f"waitlist:{tier_id}", str(entry.id))

    position = _get_position(db, tier_id, entry)
    return WaitlistJoinResponse(entry_id=entry.id, position=position)


def leave_waitlist(
    db: Session,
    redis_client: Any,
    user: User,
    event_id: uuid.UUID,
    tier_id: uuid.UUID | None = None,
) -> int:
    """Cancel active waiting entries for a user on an event (and optional tier)."""
    stmt = select(WaitlistEntry).where(
        WaitlistEntry.user_id == user.id,
        WaitlistEntry.event_id == event_id,
        WaitlistEntry.status == WaitlistStatus.WAITING,
    )
    if tier_id is not None:
        stmt = stmt.where(WaitlistEntry.tier_id == tier_id)

    entries = db.execute(stmt).scalars().all()
    if not entries:
        return 0

    for entry in entries:
        entry.status = WaitlistStatus.CANCELLED
        redis_client.lrem(f"waitlist:{entry.tier_id}", 0, str(entry.id))

    db.commit()
    return len(entries)


def _get_position(db: Session, tier_id: uuid.UUID, entry: WaitlistEntry) -> int:
    count = (
        db.query(func.count(WaitlistEntry.id))
        .filter(
            WaitlistEntry.tier_id == tier_id,
            WaitlistEntry.status == WaitlistStatus.WAITING,
            WaitlistEntry.created_at <= entry.created_at,
        )
        .scalar()
    )
    return max(1, int(count or 1))
