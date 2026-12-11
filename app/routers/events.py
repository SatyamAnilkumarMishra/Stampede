"""Event and tier management endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.deps import get_db, require_role
from app.core.errors import StampedeException
from app.db.models import Event, EventStatus, Order, OrderStatus, User, UserRole
from app.redis.client import get_redis_client
from app.schemas.events import EventCreate, EventResponse
from app.services.event_service import (
    create_event,
    format_event_response,
    transition_event_status,
)

router = APIRouter(prefix="/events", tags=["events"])


@router.post("", response_model=EventResponse, status_code=status.HTTP_201_CREATED)
def create_new_event(
    payload: EventCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ORGANIZER, UserRole.ADMIN)),
):
    """Create a new event in draft status (organizer/admin only)."""
    return create_event(db, current_user, payload)


@router.get("", response_model=list[EventResponse])
def list_events(
    status_filter: EventStatus | None = Query(None, alias="status"),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """List events with optional status filtering."""
    query = db.query(Event)
    if status_filter:
        query = query.filter(Event.status == status_filter)
    events = query.order_by(Event.sale_starts_at.asc()).limit(limit).all()
    return [format_event_response(db, event) for event in events]


@router.get("/{event_id}", response_model=EventResponse)
def get_event_detail(event_id: uuid.UUID, db: Session = Depends(get_db)):
    """Retrieve full details of an event including tiers and available tickets."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(
            status_code=status.HTTP_404_NOT_FOUND,
            code="EVENT_NOT_FOUND",
            message="Event does not exist.",
        )
    return format_event_response(db, event)


@router.post("/{event_id}/publish", response_model=EventResponse)
def publish_event(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(require_role(UserRole.ORGANIZER, UserRole.ADMIN)),
):
    """
    Publish a draft event to scheduled/on_sale.
    Loads initial stock into Redis and sets baseline pricing hash.
    """
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")

    # Validation: at least one tier with positive quantity
    if not event.tiers or any(t.total_quantity <= 0 for t in event.tiers):
        raise StampedeException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="INVALID_EVENT_CONFIG",
            message="Event must have at least one ticket tier with positive quantity.",
        )

    # Populate Redis stock and pricing for each tier
    if redis_client is not None:
        for tier in event.tiers:
            redis_client.set(f"stock:{tier.id}", tier.total_quantity)
            redis_client.hset(
                f"pricing:{tier.id}",
                mapping={
                    "multiplier": "1.0",
                    "price_cents": str(tier.base_price_cents),
                    "computed_at": str(int(event.created_at.timestamp())),
                },
            )

    return transition_event_status(db, event, EventStatus.ON_SALE, current_user)


@router.post("/{event_id}/pause", response_model=EventResponse)
def pause_event(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ORGANIZER, UserRole.ADMIN)),
):
    """Pause an active on_sale event."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")
    return transition_event_status(db, event, EventStatus.PAUSED, current_user)


@router.post("/{event_id}/resume", response_model=EventResponse)
def resume_event(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ORGANIZER, UserRole.ADMIN)),
):
    """Resume a paused event back to on_sale."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")
    return transition_event_status(db, event, EventStatus.ON_SALE, current_user)


@router.post("/{event_id}/cancel", response_model=EventResponse)
def cancel_event(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ORGANIZER, UserRole.ADMIN)),
):
    """Cancel an event."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")
    return transition_event_status(db, event, EventStatus.CANCELLED, current_user)


organizer_router = APIRouter(prefix="/organizer", tags=["organizer"])


@organizer_router.get("/events/{event_id}/stats")
def get_organizer_event_stats(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(require_role(UserRole.ORGANIZER, UserRole.ADMIN)),
):
    """Return live sales, hold, availability, and revenue stats for an organizer's event."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")
    if event.organizer_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise StampedeException(
            status_code=403,
            code="FORBIDDEN",
            message="You do not have access to view stats for this event.",
        )

    confirmed_stats = (
        db.query(
            func.coalesce(func.sum(Order.quantity), 0),
            func.coalesce(func.sum(Order.total_cents), 0),
        )
        .filter(Order.event_id == event.id, Order.status == OrderStatus.CONFIRMED)
        .first()
    )
    sold = int(confirmed_stats[0] or 0)
    revenue_cents = int(confirmed_stats[1] or 0)

    total_quantity = sum(t.total_quantity for t in event.tiers)
    available = 0
    if redis_client is not None:
        for t in event.tiers:
            raw = redis_client.get(f"stock:{t.id}")
            available += int(raw) if raw is not None else t.total_quantity
    else:
        available = max(0, total_quantity - sold)

    held = max(0, total_quantity - sold - available)

    return {
        "event_id": str(event.id),
        "total_quantity": total_quantity,
        "sold": sold,
        "held": held,
        "available": available,
        "revenue_cents": revenue_cents,
    }
